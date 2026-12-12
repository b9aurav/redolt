"""Stage 1 action expansion: parameter binding, repeats, and running base values."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
import re
from typing import Any

from .colors import parse_color_srgb_to_linear
from .data import deg_to_rad
from .errors import SourceLocation, Stage1Diagnostic, Stage1Error
from .resolve import ResolvedConfig, parse_do_call
from .schema.config_schema import PERCENT_RE, TIME_RANGE_RE, StoryDoConfig, lookup_source_loc

_CHANNEL_PREFIXES = ("location.", "rotation_euler.", "scale.", "material.color.")


@dataclass(frozen=True)
class ExpandedPoint:
    """One expanded sample inside a single repeat of an action."""

    fraction: Fraction
    value: float
    arriving_ease: str


@dataclass(frozen=True)
class ExpandedSpan:
    """One story action's expanded channel spans across repeats."""

    story_index: int
    src: SourceLocation
    target_object: str
    channel: str
    is_rest_location_relative: bool
    start_s: Fraction
    end_s: Fraction
    repeat: int
    repeats: list[list[ExpandedPoint]]


def _resolve_scalar(val: Any, param_map: dict[str, float]) -> float:
    if isinstance(val, str) and val.startswith("$"):
        return float(param_map[val[1:]])
    return float(val)


def _resolve_vec3(val: Any, param_map: dict[str, float]) -> tuple[float, float, float]:
    if isinstance(val, tuple):
        return (
            _resolve_scalar(val[0], param_map),
            _resolve_scalar(val[1], param_map),
            _resolve_scalar(val[2], param_map),
        )
    s = _resolve_scalar(val, param_map)
    return (s, s, s)


def _extract_step_channel_updates(
    step: Any,
    param_map: dict[str, float],
    step_loc: SourceLocation,
    object_name: str,
    part_names: list[str],
) -> list[tuple[str, str, str, float]]:
    """Returns `(target_node, channel, kind, value)` tuples for one action step.

    `kind` is one of `'add'`, `'mul'`, or `'abs'`.
    """
    updates: list[tuple[str, str, str, float]] = []
    if step.up is not None:
        updates.append((object_name, "location.z", "add", _resolve_scalar(step.up, param_map)))
    if step.move is not None:
        vx, vy, vz = _resolve_vec3(step.move, param_map)
        updates.append((object_name, "location.x", "add", vx))
        updates.append((object_name, "location.y", "add", vy))
        updates.append((object_name, "location.z", "add", vz))
    if step.turn is not None:
        updates.append((object_name, "rotation_euler.z", "add", deg_to_rad(_resolve_scalar(step.turn, param_map))))
    if step.turn_x is not None:
        updates.append((object_name, "rotation_euler.x", "add", deg_to_rad(_resolve_scalar(step.turn_x, param_map))))
    if step.turn_y is not None:
        updates.append((object_name, "rotation_euler.y", "add", deg_to_rad(_resolve_scalar(step.turn_y, param_map))))
    if step.scale_by is not None:
        sx, sy, sz = _resolve_vec3(step.scale_by, param_map)
        updates.append((object_name, "scale.x", "mul", sx))
        updates.append((object_name, "scale.y", "mul", sy))
        updates.append((object_name, "scale.z", "mul", sz))
    if step.rotate_to is not None:
        rx, ry, rz = _resolve_vec3(step.rotate_to, param_map)
        updates.append((object_name, "rotation_euler.x", "abs", deg_to_rad(rx)))
        updates.append((object_name, "rotation_euler.y", "abs", deg_to_rad(ry)))
        updates.append((object_name, "rotation_euler.z", "abs", deg_to_rad(rz)))
    if step.scale_to is not None:
        sx, sy, sz = _resolve_vec3(step.scale_to, param_map)
        updates.append((object_name, "scale.x", "abs", sx))
        updates.append((object_name, "scale.y", "abs", sy))
        updates.append((object_name, "scale.z", "abs", sz))
    if step.color is not None:
        r, g, b, _ = parse_color_srgb_to_linear(step.color, step_loc)
        for pname in part_names:
            node_id = f"{object_name}.{pname}"
            updates.append((node_id, "material.color.r", "abs", r))
            updates.append((node_id, "material.color.g", "abs", g))
            updates.append((node_id, "material.color.b", "abs", b))
    return updates


def _default_base_for_channel(channel: str) -> float:
    if channel.startswith("scale."):
        return 1.0
    return 0.0


def expand_story(resolved: ResolvedConfig) -> list[ExpandedSpan]:
    """Expands story actions into per-channel repeat spans with running base values."""
    model = resolved.model
    smap = resolved.source_map
    diags: list[Stage1Diagnostic] = []

    indexed_entries: list[tuple[Fraction, Fraction, int, StoryDoConfig]] = []
    for idx, entry in enumerate(model.story):
        if isinstance(entry, StoryDoConfig):
            m = TIME_RANGE_RE.match(entry.time)
            assert m is not None
            start_s = Fraction(Decimal(m.group(1)))
            end_s = Fraction(Decimal(m.group(2)))
            indexed_entries.append((start_s, end_s, idx, entry))

    indexed_entries.sort(key=lambda item: (item[0], item[1], item[2]))

    # Running base values per (node_id, channel). For location.*, this is offset from rest.
    running_base: dict[tuple[str, str], float] = {}
    spans: list[ExpandedSpan] = []

    for start_s, end_s, story_idx, entry in indexed_entries:
        story_path = f"story[{story_idx}]"
        story_loc = lookup_source_loc(smap, story_path)
        act_name, args = parse_do_call(entry.do)
        act = model.actions[act_name]
        param_map = dict(zip(act.params, args))

        # Resolve repeat count
        if isinstance(act.repeat, str):
            raw_rep = _resolve_scalar(act.repeat, param_map)
            if not raw_rep.is_integer() or int(raw_rep) < 1:
                diags.append(
                    Stage1Diagnostic(
                        "E_PARAMS",
                        f"Action '{act_name}' repeat parameter '${act.repeat[1:]}' must resolve to integer >= 1, got {raw_rep}",
                        lookup_source_loc(smap, f"{story_path}.do"),
                    )
                )
                continue
            repeat = int(raw_rep)
        else:
            repeat = int(act.repeat)

        part_names = list(model.objects[entry.object].parts.keys())

        # Group channel updates across steps preserving step order
        channel_steps: dict[tuple[str, str], list[tuple[Fraction, str, float, str]]] = {}
        for s_idx, step in enumerate(act.steps):
            pct_str = PERCENT_RE.match(step.at).group(1)  # type: ignore[union-attr]
            frac = Fraction(Decimal(pct_str)) / 100
            ease_canon = resolved.easings_canonical.get(step.ease, "linear") if step.ease else "linear"
            step_loc = lookup_source_loc(smap, f"actions.{act_name}.steps[{s_idx}]")
            for target_node, channel, kind, val in _extract_step_channel_updates(
                step, param_map, step_loc, entry.object, part_names
            ):
                channel_steps.setdefault((target_node, channel), []).append((frac, kind, val, ease_canon))

        for (target_node, channel), pts in channel_steps.items():
            # Validate continuity for repeated absolute channels
            is_absolute = any(kind == "abs" for _, kind, _, _ in pts)
            if repeat > 1 and is_absolute:
                if abs(pts[0][2] - pts[-1][2]) > 1e-6:
                    diags.append(
                        Stage1Diagnostic(
                            "E_REPEAT_DISCONTINUITY",
                            f"Absolute channel '{channel}' in repeated action '{act_name}' must have equal start and end values",
                            story_loc,
                        )
                    )
                    continue

            base = running_base.get((target_node, channel), _default_base_for_channel(channel))
            repeats_out: list[list[ExpandedPoint]] = []
            for _rep in range(repeat):
                rep_points: list[ExpandedPoint] = []
                end_val = base
                for p_idx, (frac, kind, raw_val, ease_canon) in enumerate(pts):
                    if kind == "add":
                        val = base + raw_val
                    elif kind == "mul":
                        val = base * raw_val
                    else:
                        val = raw_val
                    arr_ease = "linear" if p_idx == 0 else ease_canon
                    rep_points.append(ExpandedPoint(fraction=frac, value=val, arriving_ease=arr_ease))
                    end_val = val
                repeats_out.append(rep_points)
                base = end_val

            running_base[(target_node, channel)] = base
            spans.append(
                ExpandedSpan(
                    story_index=story_idx,
                    src=story_loc,
                    target_object=target_node,
                    channel=channel,
                    is_rest_location_relative=channel.startswith("location."),
                    start_s=start_s,
                    end_s=end_s,
                    repeat=repeat,
                    repeats=repeats_out,
                )
            )

    if diags:
        raise Stage1Error(diags)

    return spans
