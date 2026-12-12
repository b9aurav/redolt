"""Stage 1 import resolution (M6 stub) and name/reference resolution."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

from .colors import HEX_COLOR_RE
from .data import (
    get_colors_table,
    get_constants,
    get_easings_table,
    get_light_presets,
    round_half_up,
)
from .errors import SourceLocation, Stage1Diagnostic, Stage1Error, suggest_near_match
from .parse import ParsedDocument
from .schema.config_schema import DO_CALL_RE, LENGTH_S_RE, PARAM_REF_RE, RootConfigModel, StoryStateConfig, lookup_source_loc

VALID_ANCHORS = frozenset({"top", "bottom", "left_edge", "right_edge", "front_edge", "back_edge", "center"})


@dataclass(frozen=True)
class ResolvedConfig:
    """Validated and reference-checked config paired with source metadata."""

    model: RootConfigModel
    source_map: dict[str, SourceLocation]
    entry_name: str
    sha256: str
    assets: list[dict[str, Any]]
    easings_canonical: dict[str, str]


def parse_do_call(do_str: str) -> tuple[str, list[float]]:
    """Parses `'bounce(0.8, 3)'` or `'spin'` into `(action_name, [float_args])`."""
    m = DO_CALL_RE.match(do_str.strip())
    assert m is not None
    name = m.group(1)
    raw_args = m.group(2)
    if raw_args is None or raw_args.strip() == "":
        return name, []
    return name, [float(a.strip()) for a in raw_args.split(",")]


def resolve_imports(parsed: ParsedDocument) -> tuple[ParsedDocument, list[dict[str, Any]]]:
    """Resolves `import` entries (implemented in M6; rejected at schema step until then)."""
    return parsed, []


def _check_color(val: str, loc: SourceLocation, colors: dict[str, str], diags: list[Stage1Diagnostic]) -> None:
    if val not in colors and not HEX_COLOR_RE.match(val):
        hint = suggest_near_match(val, colors.keys())
        diags.append(Stage1Diagnostic("E_COLOR", f"Unknown or invalid color '{val}'", loc, hint=hint))


def _check_param_refs_in_value(
    val: Any,
    params: set[str],
    loc: SourceLocation,
    diags: list[Stage1Diagnostic],
) -> None:
    if isinstance(val, str) and PARAM_REF_RE.match(val):
        pname = val[1:]
        if pname not in params:
            hint = suggest_near_match(pname, params)
            diags.append(Stage1Diagnostic("E_UNKNOWN_PARAM", f"Unknown parameter '${pname}'", loc, hint=hint))
    elif isinstance(val, tuple):
        for item in val:
            _check_param_refs_in_value(item, params, loc, diags)


def _detect_cycle(edges: dict[str, str | None]) -> str | None:
    for start in edges:
        seen: set[str] = set()
        cur: str | None = start
        while cur is not None:
            if cur in seen:
                return cur
            seen.add(cur)
            cur = edges.get(cur)
    return None


def resolve_names(
    model: RootConfigModel,
    parsed: ParsedDocument,
    assets: list[dict[str, Any]] | None = None,
) -> ResolvedConfig:
    """Resolves all object, part, action, parameter, anchor, preset, and color names."""
    diags: list[Stage1Diagnostic] = []
    smap = parsed.source_map

    constants = get_constants()
    colors = get_colors_table()
    easings_raw = get_easings_table()
    canonical_easings: dict[str, str] = {name: name for name in easings_raw["canonical"]}
    canonical_easings.update(easings_raw["aliases"])
    light_presets = get_light_presets()

    # Check limits: total frames and total IR object nodes
    vid_len_s = float(LENGTH_S_RE.match(model.video.length).group(1))  # type: ignore[union-attr]
    total_frames = round_half_up(vid_len_s * model.video.fps) + 1
    max_frames = int(constants["limits"]["max_total_frames"])
    if total_frames > max_frames:
        diags.append(
            Stage1Diagnostic(
                "E_LIMIT",
                f"Total frames ({total_frames}) exceeds limit ({max_frames})",
                lookup_source_loc(smap, "video"),
            )
        )

    total_nodes = len(model.objects) + sum(len(o.parts) for o in model.objects.values())
    max_objects = int(constants["limits"]["max_objects"])
    if total_nodes > max_objects:
        diags.append(
            Stage1Diagnostic(
                "E_LIMIT",
                f"Total object/part nodes ({total_nodes}) exceeds limit ({max_objects})",
                lookup_source_loc(smap, "objects"),
            )
        )

    # Objects, parts, on_top_of, attach_to, colors
    obj_names = set(model.objects.keys())
    on_top_edges: dict[str, str | None] = {}
    for obj_name, obj in model.objects.items():
        obj_loc = lookup_source_loc(smap, f"objects.{obj_name}")
        on_top_edges[obj_name] = obj.on_top_of
        if obj.on_top_of is not None and obj.on_top_of not in obj_names:
            hint = suggest_near_match(obj.on_top_of, obj_names)
            diags.append(
                Stage1Diagnostic(
                    "E_UNKNOWN_OBJECT",
                    f"Object '{obj_name}' references unknown on_top_of '{obj.on_top_of}'",
                    lookup_source_loc(smap, f"objects.{obj_name}.on_top_of"),
                    hint=hint,
                )
            )

        part_names = set(obj.parts.keys())
        attach_edges: dict[str, str | None] = {}
        for part_name, part in obj.parts.items():
            part_path = f"objects.{obj_name}.parts.{part_name}"
            if part.asset is not None:
                diags.append(
                    Stage1Diagnostic(
                        "E_NOT_IMPLEMENTED",
                        "Imported asset parts are planned for M6",
                        lookup_source_loc(smap, f"{part_path}.asset"),
                    )
                )
            _check_color(part.color, lookup_source_loc(smap, f"{part_path}.color"), colors, diags)
            if part.attach_to is not None:
                target_part, anchor = part.attach_to.split(".", 1)
                attach_edges[part_name] = target_part
                att_loc = lookup_source_loc(smap, f"{part_path}.attach_to")
                if target_part not in part_names:
                    hint = suggest_near_match(target_part, part_names)
                    diags.append(
                        Stage1Diagnostic(
                            "E_UNKNOWN_PART",
                            f"{obj_name} has no part '{target_part}'",
                            att_loc,
                            hint=hint,
                        )
                    )
                if anchor not in VALID_ANCHORS:
                    hint = suggest_near_match(anchor, VALID_ANCHORS)
                    diags.append(
                        Stage1Diagnostic(
                            "E_UNKNOWN_ANCHOR",
                            f"Unknown anchor '{anchor}'",
                            att_loc,
                            hint=hint,
                        )
                    )
            else:
                attach_edges[part_name] = None

        # Controls and states validation
        ctrl_names = set(obj.controls.keys())
        part_rotate_pivots: dict[str, str] = {}
        part_bend_axes: dict[str, str] = {}
        for ctrl_name, ctrl in obj.controls.items():
            ctrl_path = f"objects.{obj_name}.controls.{ctrl_name}"
            if ctrl.part not in part_names:
                hint = suggest_near_match(ctrl.part, part_names)
                diags.append(
                    Stage1Diagnostic(
                        "E_UNKNOWN_PART",
                        f"{obj_name} has no part '{ctrl.part}'",
                        lookup_source_loc(smap, f"{ctrl_path}.part"),
                        hint=hint,
                    )
                )
            if ctrl.type == "bend" and ctrl.axis is not None:
                prev_ax = part_bend_axes.get(ctrl.part)
                if prev_ax is not None and prev_ax != ctrl.axis:
                    diags.append(
                        Stage1Diagnostic(
                            "E_SCHEMA",
                            f"Part '{obj_name}.{ctrl.part}' has conflicting bend axes '{prev_ax}' and '{ctrl.axis}'",
                            lookup_source_loc(smap, ctrl_path),
                        )
                    )
                else:
                    part_bend_axes[ctrl.part] = ctrl.axis
            if ctrl.pivot is not None and ctrl.pivot not in VALID_ANCHORS:
                hint = suggest_near_match(ctrl.pivot, VALID_ANCHORS)
                diags.append(
                    Stage1Diagnostic(
                        "E_UNKNOWN_ANCHOR",
                        f"Unknown pivot anchor '{ctrl.pivot}'",
                        lookup_source_loc(smap, f"{ctrl_path}.pivot"),
                        hint=hint,
                    )
                )
            if ctrl.type == "rotate":
                piv_name = ctrl.pivot or "center"
                prev_piv = part_rotate_pivots.get(ctrl.part)
                if prev_piv is not None and prev_piv != piv_name:
                    diags.append(
                        Stage1Diagnostic(
                            "E_PIVOT_UNSUPPORTED",
                            f"Part '{obj_name}.{ctrl.part}' has conflicting rotate pivots '{prev_piv}' and '{piv_name}'",
                            lookup_source_loc(smap, ctrl_path),
                        )
                    )
                else:
                    part_rotate_pivots[ctrl.part] = piv_name

        for state_name, state_map in obj.states.items():
            for s_ctrl, s_val in state_map.items():
                st_loc = lookup_source_loc(smap, f"objects.{obj_name}.states.{state_name}.{s_ctrl}")
                if s_ctrl not in ctrl_names:
                    hint = suggest_near_match(s_ctrl, ctrl_names)
                    diags.append(
                        Stage1Diagnostic(
                            "E_UNKNOWN_CONTROL",
                            f"{obj_name} has no control '{s_ctrl}'",
                            st_loc,
                            hint=hint,
                        )
                    )
                    continue
                ctrl_def = obj.controls[s_ctrl]
                if ctrl_def.type == "color":
                    if not isinstance(s_val, str):
                        diags.append(
                            Stage1Diagnostic("E_COLOR", f"Color state value must be a string, got {type(s_val).__name__}", st_loc)
                        )
                    else:
                        _check_color(s_val, st_loc, colors, diags)
                else:
                    if isinstance(s_val, bool) or not isinstance(s_val, (int, float)):
                        diags.append(
                            Stage1Diagnostic(
                                "E_SCHEMA",
                                f"Control '{s_ctrl}' of type '{ctrl_def.type}' expects numeric state value",
                                st_loc,
                            )
                        )

        cyc_part = _detect_cycle(attach_edges)
        if cyc_part is not None:
            diags.append(
                Stage1Diagnostic(
                    "E_SCHEMA",
                    f"Cyclic attach_to dependency involving '{obj_name}.{cyc_part}'",
                    obj_loc,
                )
            )

    cyc_obj = _detect_cycle(on_top_edges)
    if cyc_obj is not None:
        diags.append(
            Stage1Diagnostic(
                "E_SCHEMA",
                f"Cyclic on_top_of dependency involving '{cyc_obj}'",
                lookup_source_loc(smap, f"objects.{cyc_obj}"),
            )
        )

    # Actions: params, easings, color steps
    for act_name, act in model.actions.items():
        param_set = set(act.params)
        if isinstance(act.repeat, str):
            _check_param_refs_in_value(act.repeat, param_set, lookup_source_loc(smap, f"actions.{act_name}.repeat"), diags)
        for s_idx, step in enumerate(act.steps):
            step_path = f"actions.{act_name}.steps[{s_idx}]"
            if step.ease is not None and step.ease not in canonical_easings:
                hint = suggest_near_match(step.ease, canonical_easings.keys())
                diags.append(
                    Stage1Diagnostic(
                        "E_SCHEMA",
                        f"Unknown easing '{step.ease}'",
                        lookup_source_loc(smap, f"{step_path}.ease"),
                        hint=hint,
                    )
                )
            if step.color is not None:
                _check_color(step.color, lookup_source_loc(smap, f"{step_path}.color"), colors, diags)
            for field in ("up", "move", "turn", "turn_x", "turn_y", "scale_by", "rotate_to", "scale_to"):
                fval = getattr(step, field)
                if fval is not None:
                    _check_param_refs_in_value(fval, param_set, lookup_source_loc(smap, f"{step_path}.{field}"), diags)

    # Story entries
    for idx, entry in enumerate(model.story):
        obj_loc = lookup_source_loc(smap, f"story[{idx}].object")
        obj_exists = entry.object in obj_names
        if not obj_exists:
            hint = suggest_near_match(entry.object, obj_names)
            diags.append(
                Stage1Diagnostic(
                    "E_UNKNOWN_OBJECT",
                    f"Unknown object '{entry.object}'",
                    obj_loc,
                    hint=hint,
                )
            )

        if isinstance(entry, StoryStateConfig):
            if not obj_exists:
                continue
            state_names = set(model.objects[entry.object].states.keys())
            if entry.from_ is not None and entry.from_ not in state_names:
                hint = suggest_near_match(entry.from_, state_names)
                diags.append(
                    Stage1Diagnostic(
                        "E_UNKNOWN_STATE",
                        f"{entry.object} has no state '{entry.from_}'",
                        lookup_source_loc(smap, f"story[{idx}].from"),
                        hint=hint,
                    )
                )
            if entry.to not in state_names:
                hint = suggest_near_match(entry.to, state_names)
                diags.append(
                    Stage1Diagnostic(
                        "E_UNKNOWN_STATE",
                        f"{entry.object} has no state '{entry.to}'",
                        lookup_source_loc(smap, f"story[{idx}].to"),
                        hint=hint,
                    )
                )
            continue
        act_name, args = parse_do_call(entry.do)
        do_loc = lookup_source_loc(smap, f"story[{idx}].do")
        if act_name not in model.actions:
            hint = suggest_near_match(act_name, model.actions.keys())
            diags.append(
                Stage1Diagnostic(
                    "E_UNKNOWN_ACTION",
                    f"Unknown action '{act_name}'",
                    do_loc,
                    hint=hint,
                )
            )
        else:
            act = model.actions[act_name]
            if len(args) != len(act.params):
                diags.append(
                    Stage1Diagnostic(
                        "E_PARAMS",
                        f"Action '{act_name}' expects {len(act.params)} arguments, got {len(args)}",
                        do_loc,
                    )
                )

    # Scene & Camera
    if model.scene.floor is not None:
        _check_color(model.scene.floor.color, lookup_source_loc(smap, "scene.floor.color"), colors, diags)
    _check_color(model.scene.background, lookup_source_loc(smap, "scene.background"), colors, diags)
    if model.scene.light not in light_presets:
        hint = suggest_near_match(model.scene.light, light_presets.keys())
        diags.append(
            Stage1Diagnostic(
                "E_UNKNOWN_PRESET",
                f"Unknown light preset '{model.scene.light}'",
                lookup_source_loc(smap, "scene.light"),
                hint=hint,
            )
        )
    if isinstance(model.camera.look_at, str) and model.camera.look_at not in obj_names:
        hint = suggest_near_match(model.camera.look_at, obj_names)
        diags.append(
            Stage1Diagnostic(
                "E_UNKNOWN_OBJECT",
                f"Camera look_at references unknown object '{model.camera.look_at}'",
                lookup_source_loc(smap, "camera.look_at"),
                hint=hint,
            )
        )

    if diags:
        raise Stage1Error(diags)

    return ResolvedConfig(
        model=model,
        source_map=smap,
        entry_name=parsed.entry_name,
        sha256=parsed.sha256,
        assets=assets or [],
        easings_canonical=canonical_easings,
    )
