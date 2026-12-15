"""Stage 1 action, clip, camera preset, and cut expansion: parameter binding, repeats, and pole safety."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction
import math
from typing import Any

from .colors import parse_color_srgb_to_linear
from .data import deg_to_rad, round_half_up
from .errors import SourceLocation, Stage1Diagnostic, Stage1Error
from .layout import CameraSpecResolved, LayoutResult
from .resolve import CAMERA_PRESET_ARITY, ResolvedConfig, parse_do_call
from .schema.config_schema import (
    AT_TIME_S_RE,
    PERCENT_RE,
    TIME_RANGE_RE,
    StoryCameraConfig,
    StoryCutConfig,
    StoryDoConfig,
    StoryPlayClipConfig,
    StoryStateConfig,
    lookup_source_loc,
)

MAX_CAMERA_ELEVATION_DEG = 85.0
MAX_CAMERA_ELEVATION_RAD = deg_to_rad(MAX_CAMERA_ELEVATION_DEG)
POLE_SAMPLE_COUNT = 33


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


@dataclass(frozen=True)
class ExpandedCut:
    """One camera cut event in seconds."""

    story_index: int
    src: SourceLocation
    at_s: Fraction
    camera: str


@dataclass(frozen=True)
class ExpandedClip:
    """One animation clip entry compiled into exact IR frame timing (Section 24.1)."""

    story_index: int
    src: SourceLocation
    target: str
    clip: str
    start_frame: int
    duration_frames: int
    repeat: int
    end_frame: int


@dataclass(frozen=True)
class ExpansionOutput:
    """All expanded channel spans, clip entries, and camera cut events."""

    spans: list[ExpandedSpan]
    cuts: list[ExpandedCut] = field(default_factory=list)
    clips: list[ExpandedClip] = field(default_factory=list)
    warnings: list[Stage1Diagnostic] = field(default_factory=list)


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
    target_name: str,
    part_names: list[str],
    is_camera: bool,
    diags: list[Stage1Diagnostic],
) -> list[tuple[str, str, str, float]]:
    """Returns `(target_node, channel, kind, value)` tuples for one action step."""
    updates: list[tuple[str, str, str, float]] = []
    if step.up is not None:
        updates.append((target_name, "location.z", "add", _resolve_scalar(step.up, param_map)))
    if step.move is not None:
        vx, vy, vz = _resolve_vec3(step.move, param_map)
        updates.append((target_name, "location.x", "add", vx))
        updates.append((target_name, "location.y", "add", vy))
        updates.append((target_name, "location.z", "add", vz))
    if step.lens is not None:
        if not is_camera:
            diags.append(
                Stage1Diagnostic(
                    "E_SCHEMA",
                    f"'lens' step keyword is only valid on camera actions, not object '{target_name}'",
                    step_loc,
                )
            )
        else:
            lens_val = _resolve_scalar(step.lens, param_map)
            if lens_val <= 0.0:
                diags.append(
                    Stage1Diagnostic("E_SCHEMA", f"camera lens_mm must be > 0, got {lens_val}", step_loc)
                )
            else:
                updates.append((target_name, "camera.lens_mm", "abs", lens_val))

    if is_camera:
        for bad_kw in ("turn", "turn_x", "turn_y", "scale_by", "rotate_to", "scale_to", "color"):
            if getattr(step, bad_kw) is not None:
                diags.append(
                    Stage1Diagnostic(
                        "E_SCHEMA",
                        f"Action keyword '{bad_kw}' is not supported on camera '{target_name}'",
                        step_loc,
                    )
                )
        return updates

    if step.turn is not None:
        updates.append((target_name, "rotation_euler.z", "add", deg_to_rad(_resolve_scalar(step.turn, param_map))))
    if step.turn_x is not None:
        updates.append((target_name, "rotation_euler.x", "add", deg_to_rad(_resolve_scalar(step.turn_x, param_map))))
    if step.turn_y is not None:
        updates.append((target_name, "rotation_euler.y", "add", deg_to_rad(_resolve_scalar(step.turn_y, param_map))))
    if step.scale_by is not None:
        sx, sy, sz = _resolve_vec3(step.scale_by, param_map)
        updates.append((target_name, "scale.x", "mul", sx))
        updates.append((target_name, "scale.y", "mul", sy))
        updates.append((target_name, "scale.z", "mul", sz))
    if step.rotate_to is not None:
        rx, ry, rz = _resolve_vec3(step.rotate_to, param_map)
        updates.append((target_name, "rotation_euler.x", "abs", deg_to_rad(rx)))
        updates.append((target_name, "rotation_euler.y", "abs", deg_to_rad(ry)))
        updates.append((target_name, "rotation_euler.z", "abs", deg_to_rad(rz)))
    if step.scale_to is not None:
        sx, sy, sz = _resolve_vec3(step.scale_to, param_map)
        updates.append((target_name, "scale.x", "abs", sx))
        updates.append((target_name, "scale.y", "abs", sy))
        updates.append((target_name, "scale.z", "abs", sz))
    if step.color is not None:
        r, g, b, _ = parse_color_srgb_to_linear(step.color, step_loc)
        for pname in part_names:
            node_id = f"{target_name}.{pname}"
            updates.append((node_id, "material.color.r", "abs", r))
            updates.append((node_id, "material.color.g", "abs", g))
            updates.append((node_id, "material.color.b", "abs", b))
    return updates


def _default_base_for_channel(
    channel: str,
    cam_spec: CameraSpecResolved | None = None,
    rest_scale_val: float = 1.0,
) -> float:
    if channel.startswith("scale."):
        return float(rest_scale_val)
    if channel == "camera.lens_mm" and cam_spec is not None:
        return float(cam_spec.lens_mm)
    return 0.0


def _initial_control_value(
    ctrl: Any,
    ctrl_name: str,
    obj: Any,
    obj_name: str,
    smap: dict[str, SourceLocation],
    rest_scale_val: float = 1.0,
) -> Any:
    if ctrl.type == "scale":
        return float(rest_scale_val)
    if ctrl.type == "color":
        part = obj.parts[ctrl.part]
        loc = lookup_source_loc(smap, f"objects.{obj_name}.parts.{ctrl.part}.color")
        return parse_color_srgb_to_linear(part.color, loc)[:3]
    if ctrl.type == "shape":
        part = obj.parts[ctrl.part]
        sk_name = ctrl.key or ctrl_name
        if isinstance(part.shape, dict) and sk_name in part.shape:
            return float(part.shape[sk_name])
        return 0.0
    return 0.0


def _resolve_control_value(
    raw_val: Any,
    ctrl: Any,
    loc: SourceLocation,
    rest_scale_val: float = 1.0,
) -> Any:
    if ctrl.type == "color":
        return parse_color_srgb_to_linear(raw_val, loc)[:3]
    if ctrl.type == "scale":
        return float(raw_val) * float(rest_scale_val)
    return float(raw_val)


def _expand_state_entry(
    entry: StoryStateConfig,
    story_idx: int,
    start_s: Fraction,
    end_s: Fraction,
    story_loc: SourceLocation,
    resolved: ResolvedConfig,
    layout: LayoutResult | None,
    ctrl_state: dict[str, dict[str, Any]],
) -> list[ExpandedSpan]:
    model = resolved.model
    smap = resolved.source_map
    obj = model.objects[entry.object]
    obj_ctrl_vals = ctrl_state.setdefault(
        entry.object,
        {
            cname: _initial_control_value(
                cdef,
                cname,
                obj,
                entry.object,
                smap,
                rest_scale_val=(
                    layout.node_scales.get(f"{entry.object}.{cdef.part}", (1.0, 1.0, 1.0))[0]
                    if layout is not None
                    else 1.0
                ),
            )
            for cname, cdef in obj.controls.items()
        },
    )

    from_map = obj.states[entry.from_] if entry.from_ is not None else {}
    to_map = obj.states[entry.to]
    out_spans: list[ExpandedSpan] = []

    for cname, cdef in obj.controls.items():
        part_node_id = f"{entry.object}.{cdef.part}"
        r_scale = layout.node_scales.get(part_node_id, (1.0, 1.0, 1.0)) if layout is not None else (1.0, 1.0, 1.0)

        if cname in from_map:
            from_loc = lookup_source_loc(smap, f"objects.{entry.object}.states.{entry.from_}.{cname}")
            start_val = _resolve_control_value(from_map[cname], cdef, from_loc, rest_scale_val=r_scale[0])
        else:
            start_val = obj_ctrl_vals[cname]

        if cname in to_map:
            to_loc = lookup_source_loc(smap, f"objects.{entry.object}.states.{entry.to}.{cname}")
            end_val = _resolve_control_value(to_map[cname], cdef, to_loc, rest_scale_val=r_scale[0])
        else:
            end_val = start_val

        obj_ctrl_vals[cname] = end_val
        if start_val == end_val:
            continue

        if cdef.type == "rotate":
            ch_pairs = [(f"rotation_euler.{cdef.axis}", deg_to_rad(start_val), deg_to_rad(end_val), False)]
        elif cdef.type == "move":
            ch_pairs = [(f"location.{cdef.axis}", float(start_val), float(end_val), True)]
        elif cdef.type == "scale":
            if cdef.axis is not None:
                ax_idx = {"x": 0, "y": 1, "z": 2}[cdef.axis]
                s_init = float(from_map[cname]) * r_scale[ax_idx] if cname in from_map else float(start_val)
                s_end = float(to_map[cname]) * r_scale[ax_idx] if cname in to_map else float(end_val)
                ch_pairs = [(f"scale.{cdef.axis}", s_init, s_end, False)]
            else:
                ch_pairs = [
                    (
                        f"scale.{ax}",
                        float(from_map[cname]) * r_scale[i] if cname in from_map else float(start_val),
                        float(to_map[cname]) * r_scale[i] if cname in to_map else float(end_val),
                        False,
                    )
                    for i, ax in enumerate(("x", "y", "z"))
                ]
        elif cdef.type == "bend":
            ch_pairs = [("deform.bend.angle", deg_to_rad(start_val), deg_to_rad(end_val), False)]
        elif cdef.type == "color":
            ch_pairs = [
                ("material.color.r", start_val[0], end_val[0], False),
                ("material.color.g", start_val[1], end_val[1], False),
                ("material.color.b", start_val[2], end_val[2], False),
            ]
        elif cdef.type == "shape":
            sk_name = cdef.key or cname
            ch_pairs = [(f"shape_key.{sk_name}", float(start_val), float(end_val), False)]
        else:  # pragma: no cover
            continue

        for ch_name, v0, v1, is_loc_rel in ch_pairs:
            out_spans.append(
                ExpandedSpan(
                    story_index=story_idx,
                    src=story_loc,
                    target_object=part_node_id,
                    channel=ch_name,
                    is_rest_location_relative=is_loc_rel,
                    start_s=start_s,
                    end_s=end_s,
                    repeat=1,
                    repeats=[
                        [
                            ExpandedPoint(fraction=Fraction(0), value=v0, arriving_ease="linear"),
                            ExpandedPoint(fraction=Fraction(1), value=v1, arriving_ease="linear"),
                        ]
                    ],
                )
            )

    return out_spans


def _current_world_vec(
    node_id: str,
    rest_loc: tuple[float, float, float],
    running_base: dict[tuple[str, str], float],
) -> tuple[float, float, float]:
    return (
        rest_loc[0] + running_base.get((node_id, "location.x"), 0.0),
        rest_loc[1] + running_base.get((node_id, "location.y"), 0.0),
        rest_loc[2] + running_base.get((node_id, "location.z"), 0.0),
    )


def _expand_camera_preset(
    cam_id: str,
    cam_spec: CameraSpecResolved,
    preset_name: str,
    args: list[float],
    story_idx: int,
    start_s: Fraction,
    end_s: Fraction,
    story_loc: SourceLocation,
    running_base: dict[tuple[str, str], float],
    diags: list[Stage1Diagnostic],
) -> list[ExpandedSpan]:
    """Compiles camera presets (`dolly_in`, `orbit`, `crane_up`, `rack_zoom`) to ordinary channel spans."""
    if cam_spec.is_top_view:
        diags.append(
            Stage1Diagnostic(
                "E_CAMERA_POLE",
                f"Static top-view camera '{cam_id}' cannot play preset '{preset_name}' (exceeds 85° elevation)",
                story_loc,
            )
        )
        return []

    target_id = f"{cam_id}.target"
    cur_cam = _current_world_vec(cam_id, cam_spec.location, running_base)
    cur_tgt = _current_world_vec(target_id, cam_spec.look_at, running_base)
    dx = cur_cam[0] - cur_tgt[0]
    dy = cur_cam[1] - cur_tgt[1]
    dz = cur_cam[2] - cur_tgt[2]
    dist = math.sqrt(dx * dx + dy * dy + dz * dz)
    horiz_dist = math.sqrt(dx * dx + dy * dy)

    spans_out: list[ExpandedSpan] = []

    def _emit_rel_loc_span(node: str, axis: str, v0_rel: float, v1_rel: float, ease: str = "ease_in_out") -> None:
        running_base[(node, f"location.{axis}")] = v1_rel
        spans_out.append(
            ExpandedSpan(
                story_index=story_idx,
                src=story_loc,
                target_object=node,
                channel=f"location.{axis}",
                is_rest_location_relative=True,
                start_s=start_s,
                end_s=end_s,
                repeat=1,
                repeats=[
                    [
                        ExpandedPoint(fraction=Fraction(0), value=v0_rel, arriving_ease="linear"),
                        ExpandedPoint(fraction=Fraction(1), value=v1_rel, arriving_ease=ease),
                    ]
                ],
            )
        )

    if preset_name == "dolly_in":
        amount = float(args[0])
        if dist <= 1e-6:
            diags.append(
                Stage1Diagnostic("E_CAMERA_POLE", f"Camera '{cam_id}' coincides with its target", story_loc)
            )
            return []
        min_standoff = 0.05
        max_advance = max(0.0, dist - min_standoff)
        eff_amount = min(amount, max_advance) if amount > 0 else amount
        scale_step = -eff_amount / dist
        for idx_ax, ax in enumerate(("x", "y", "z")):
            v0 = running_base.get((cam_id, f"location.{ax}"), 0.0)
            delta = scale_step * (dx, dy, dz)[idx_ax]
            _emit_rel_loc_span(cam_id, ax, v0, v0 + delta, ease="ease_in_out")
        return spans_out

    if preset_name == "crane_up":
        meters = float(args[0])
        max_z_above = horiz_dist * math.tan(MAX_CAMERA_ELEVATION_RAD)
        desired_dz = dz + meters
        clamped_dz = max(-max_z_above, min(max_z_above, desired_dz))
        eff_meters = clamped_dz - dz
        v0_z = running_base.get((cam_id, "location.z"), 0.0)
        _emit_rel_loc_span(cam_id, "z", v0_z, v0_z + eff_meters, ease="ease_in_out")
        return spans_out

    if preset_name == "orbit":
        degrees = float(args[0])
        if horiz_dist <= 1e-6:
            diags.append(
                Stage1Diagnostic(
                    "E_CAMERA_POLE",
                    f"Camera '{cam_id}' is directly on the vertical pole above target (elevation > 85°)",
                    story_loc,
                )
            )
            return []
        max_z_above = horiz_dist * math.tan(MAX_CAMERA_ELEVATION_RAD)
        clamped_dz = max(-max_z_above, min(max_z_above, dz))
        base_angle = math.atan2(dy, dx)
        sweep_rad = deg_to_rad(degrees)
        n_steps = max(8, min(64, int(math.ceil(abs(degrees) / 10.0)) * 2))

        pts_x: list[ExpandedPoint] = []
        pts_y: list[ExpandedPoint] = []
        for s_i in range(n_steps + 1):
            frac = Fraction(s_i, n_steps)
            ang = base_angle + sweep_rad * (s_i / n_steps)
            wx = cur_tgt[0] + horiz_dist * math.cos(ang)
            wy = cur_tgt[1] + horiz_dist * math.sin(ang)
            pts_x.append(ExpandedPoint(fraction=frac, value=wx - cam_spec.location[0], arriving_ease="linear"))
            pts_y.append(ExpandedPoint(fraction=frac, value=wy - cam_spec.location[1], arriving_ease="linear"))

        running_base[(cam_id, "location.x")] = pts_x[-1].value
        running_base[(cam_id, "location.y")] = pts_y[-1].value
        spans_out.append(
            ExpandedSpan(
                story_index=story_idx,
                src=story_loc,
                target_object=cam_id,
                channel="location.x",
                is_rest_location_relative=True,
                start_s=start_s,
                end_s=end_s,
                repeat=1,
                repeats=[pts_x],
            )
        )
        spans_out.append(
            ExpandedSpan(
                story_index=story_idx,
                src=story_loc,
                target_object=cam_id,
                channel="location.y",
                is_rest_location_relative=True,
                start_s=start_s,
                end_s=end_s,
                repeat=1,
                repeats=[pts_y],
            )
        )
        if abs(clamped_dz - dz) > 1e-6:
            v0_z = running_base.get((cam_id, "location.z"), 0.0)
            _emit_rel_loc_span(cam_id, "z", v0_z, v0_z + (clamped_dz - dz), ease="linear")
        return spans_out

    if preset_name == "rack_zoom":
        lens_to = float(args[0])
        if lens_to <= 0.0:
            diags.append(Stage1Diagnostic("E_SCHEMA", f"rack_zoom target lens_mm must be > 0, got {lens_to}", story_loc))
            return []
        lens_from = running_base.get((cam_id, "camera.lens_mm"), float(cam_spec.lens_mm))
        running_base[(cam_id, "camera.lens_mm")] = lens_to
        spans_out.append(
            ExpandedSpan(
                story_index=story_idx,
                src=story_loc,
                target_object=cam_id,
                channel="camera.lens_mm",
                is_rest_location_relative=False,
                start_s=start_s,
                end_s=end_s,
                repeat=1,
                repeats=[
                    [
                        ExpandedPoint(fraction=Fraction(0), value=lens_from, arriving_ease="linear"),
                        ExpandedPoint(fraction=Fraction(1), value=lens_to, arriving_ease="ease_in_out"),
                    ]
                ],
            )
        )
        return spans_out

    return spans_out  # pragma: no cover


def _eval_span_at_time(span: ExpandedSpan, t_s: Fraction, rest_val: float) -> float:
    """Evaluates piecewise-linear value of `span` at time `t_s` for pole-angle sampling."""
    if t_s <= span.start_s:
        first_pt = span.repeats[0][0]
        return rest_val + first_pt.value if span.is_rest_location_relative else first_pt.value
    if t_s >= span.end_s:
        last_pt = span.repeats[-1][-1]
        return rest_val + last_pt.value if span.is_rest_location_relative else last_pt.value

    dur = span.end_s - span.start_s
    u = (t_s - span.start_s) / dur
    rep_scaled = u * span.repeat
    rep_idx = min(span.repeat - 1, int(rep_scaled))
    local_f = rep_scaled - rep_idx
    pts = span.repeats[rep_idx]

    for i in range(1, len(pts)):
        if local_f <= pts[i].fraction:
            f0, v0 = pts[i - 1].fraction, pts[i - 1].value
            f1, v1 = pts[i].fraction, pts[i].value
            if f1 == f0:
                val = v1
            else:
                alpha = float((local_f - f0) / (f1 - f0))
                val = v0 + alpha * (v1 - v0)
            return rest_val + val if span.is_rest_location_relative else val

    last_pt = pts[-1]
    return rest_val + last_pt.value if span.is_rest_location_relative else last_pt.value


def _verify_camera_poles(
    layout: LayoutResult,
    spans: list[ExpandedSpan],
    diags: list[Stage1Diagnostic],
) -> None:
    """Samples every `track_to` camera trajectory and raises `E_CAMERA_POLE` if elevation > 85°."""
    if not layout.cameras:
        return

    spans_by_target: dict[tuple[str, str], list[ExpandedSpan]] = {}
    for sp in spans:
        spans_by_target.setdefault((sp.target_object, sp.channel), []).append(sp)

    for cam_id, cspec in layout.cameras.items():
        if cspec.is_top_view:
            for axis in ("x", "y", "z"):
                if (cam_id, f"location.{axis}") in spans_by_target:
                    bad_sp = spans_by_target[(cam_id, f"location.{axis}")][0]
                    diags.append(
                        Stage1Diagnostic(
                            "E_CAMERA_POLE",
                            f"Static top-view camera '{cam_id}' cannot carry '{bad_sp.channel}' track",
                            bad_sp.src,
                        )
                    )
            continue

        target_id = f"{cam_id}.target"
        relevant_spans: list[ExpandedSpan] = []
        for nid in (cam_id, target_id):
            for axis in ("x", "y", "z"):
                relevant_spans.extend(spans_by_target.get((nid, f"location.{axis}"), []))

        sample_times: set[Fraction] = {Fraction(0)}
        for sp in relevant_spans:
            for k_i in range(POLE_SAMPLE_COUNT):
                frac = Fraction(k_i, POLE_SAMPLE_COUNT - 1)
                sample_times.add(sp.start_s + frac * (sp.end_s - sp.start_s))

        def _eval_node_pos(nid: str, rest_pt: tuple[float, float, float], t_s: Fraction) -> tuple[float, float, float]:
            coords: list[float] = []
            for idx_ax, ax in enumerate(("x", "y", "z")):
                ch_spans = spans_by_target.get((nid, f"location.{ax}"), [])
                if not ch_spans:
                    coords.append(rest_pt[idx_ax])
                    continue
                active = ch_spans[0]
                for cand in ch_spans:
                    if cand.start_s <= t_s:
                        active = cand
                coords.append(_eval_span_at_time(active, t_s, rest_pt[idx_ax]))
            return (coords[0], coords[1], coords[2])

        for t_s in sorted(sample_times):
            c_pos = _eval_node_pos(cam_id, cspec.location, t_s)
            t_pos = _eval_node_pos(target_id, cspec.look_at, t_s)
            dx = c_pos[0] - t_pos[0]
            dy = c_pos[1] - t_pos[1]
            dz = c_pos[2] - t_pos[2]
            horiz = math.sqrt(dx * dx + dy * dy)
            elev_rad = math.atan2(abs(dz), horiz)
            if elev_rad > MAX_CAMERA_ELEVATION_RAD + 1e-6:
                err_src = relevant_spans[0].src if relevant_spans else cspec.src
                diags.append(
                    Stage1Diagnostic(
                        "E_CAMERA_POLE",
                        f"Camera '{cam_id}' elevation {math.degrees(elev_rad):.2f}° exceeds 85° pole limit",
                        err_src,
                    )
                )
                break


def _expand_play_clip_entry(
    entry: StoryPlayClipConfig,
    story_idx: int,
    start_s: Fraction,
    end_s: Fraction,
    story_loc: SourceLocation,
    resolved: ResolvedConfig,
    fps: int,
    clips_out: list[ExpandedClip],
    warnings_out: list[Stage1Diagnostic],
    diags: list[Stage1Diagnostic],
) -> None:
    """Computes exact frame timing, loop/cut/repeat, and warnings for a `play` entry (Section 24.1)."""
    obj_def = resolved.model.objects[entry.object]
    if entry.part is not None:
        chosen_key = f"{entry.object}.{entry.part}"
    else:
        asset_parts = [pname for pname, pdef in obj_def.parts.items() if pdef.asset is not None]
        chosen_key = f"{entry.object}.{asset_parts[0]}"

    if chosen_key not in resolved.asset_infos:
        return

    _, sidecar = resolved.asset_infos[chosen_key]
    clips_meta = sidecar.get("clips") or []
    clip_spec = next((c for c in clips_meta if isinstance(c, dict) and c.get("name") == entry.play), None)
    if clip_spec is None:
        return

    clip_frames = int(clip_spec["frames"])
    clip_fps = float(clip_spec.get("fps", fps) or fps)
    speed = float(entry.speed)
    single_pass_frames = max(1, round_half_up((clip_frames / clip_fps) * fps / speed))

    start_f = round_half_up(start_s * fps)
    end_f = round_half_up(end_s * fps)
    window_frames = max(1, end_f - start_f)

    if bool(clip_spec.get("root_motion", False)):
        warnings_out.append(
            Stage1Diagnostic(
                "W_ROOT_MOTION",
                f"Clip '{entry.play}' on '{chosen_key}' has root_motion=true; combining with object move/up tracks can double-move",
                story_loc,
            )
        )

    if not entry.loop:
        repeat_count = 1
        if single_pass_frames > window_frames:
            warnings_out.append(
                Stage1Diagnostic(
                    "W_CLIP_CUT",
                    f"Clip '{entry.play}' ({single_pass_frames} frames) exceeds window [{start_f}, {end_f}] ({window_frames} frames) and will be cut at frame {end_f}",
                    story_loc,
                )
            )
    else:
        repeat_count = max(1, math.ceil(window_frames / single_pass_frames))

    # Check overlapping clips on the same target node
    for prev in clips_out:
        if prev.target == chosen_key:
            latest_prev = max(prev.end_frame, prev.start_frame + prev.duration_frames * prev.repeat)
            if start_f < latest_prev:
                diags.append(
                    Stage1Diagnostic(
                        "E_CONFLICT",
                        f"Overlapping clips on '{chosen_key}' at frame {start_f}",
                        story_loc,
                    )
                )

    clips_out.append(
        ExpandedClip(
            story_index=story_idx,
            src=story_loc,
            target=chosen_key,
            clip=entry.play,
            start_frame=start_f,
            duration_frames=single_pass_frames,
            repeat=repeat_count,
            end_frame=end_f,
        )
    )


def expand_story(resolved: ResolvedConfig, layout: LayoutResult | None = None) -> ExpansionOutput:
    """Expands story actions, state transitions, clips, camera presets, and cuts into IR structures."""
    model = resolved.model
    smap = resolved.source_map
    diags: list[Stage1Diagnostic] = []
    warnings: list[Stage1Diagnostic] = []

    indexed_entries: list[tuple[Fraction, int, Any]] = []
    for idx, entry in enumerate(model.story):
        if isinstance(entry, StoryCutConfig):
            m_at = AT_TIME_S_RE.match(entry.at)
            assert m_at is not None
            t_s = Fraction(Decimal(m_at.group(1)))
            indexed_entries.append((t_s, idx, entry))
        else:
            m = TIME_RANGE_RE.match(entry.time)
            assert m is not None
            start_s = Fraction(Decimal(m.group(1)))
            indexed_entries.append((start_s, idx, entry))

    indexed_entries.sort(key=lambda item: (item[0], item[1]))

    running_base: dict[tuple[str, str], float] = {}
    ctrl_state: dict[str, dict[str, Any]] = {}
    spans: list[ExpandedSpan] = []
    cuts: list[ExpandedCut] = []
    clips: list[ExpandedClip] = []

    for start_s, story_idx, entry in indexed_entries:
        story_path = f"story[{story_idx}]"
        story_loc = lookup_source_loc(smap, story_path)

        if isinstance(entry, StoryCutConfig):
            cuts.append(
                ExpandedCut(
                    story_index=story_idx,
                    src=story_loc,
                    at_s=start_s,
                    camera=entry.cut,
                )
            )
            continue

        m = TIME_RANGE_RE.match(entry.time)
        assert m is not None
        end_s = Fraction(Decimal(m.group(2)))

        if isinstance(entry, StoryPlayClipConfig):
            _expand_play_clip_entry(
                entry,
                story_idx,
                start_s,
                end_s,
                story_loc,
                resolved,
                model.video.fps,
                clips,
                warnings,
                diags,
            )
            continue

        if isinstance(entry, StoryStateConfig):
            spans.extend(_expand_state_entry(entry, story_idx, start_s, end_s, story_loc, resolved, layout, ctrl_state))
            continue

        is_camera_entry = isinstance(entry, StoryCameraConfig)
        target_name = entry.camera if is_camera_entry else entry.object
        act_name, args = parse_do_call(entry.do)

        if is_camera_entry and act_name in CAMERA_PRESET_ARITY:
            if layout is None or target_name not in layout.cameras:
                raise RuntimeError("LayoutResult with resolved cameras is required to expand camera presets")
            spans.extend(
                _expand_camera_preset(
                    target_name,
                    layout.cameras[target_name],
                    act_name,
                    args,
                    story_idx,
                    start_s,
                    end_s,
                    story_loc,
                    running_base,
                    diags,
                )
            )
            continue

        act = model.actions[act_name]
        param_map = dict(zip(act.params, args))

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

        part_names = [] if is_camera_entry else list(model.objects[target_name].parts.keys())
        cam_spec = layout.cameras[target_name] if (is_camera_entry and layout is not None and target_name in layout.cameras) else None

        channel_steps: dict[tuple[str, str], list[tuple[Fraction, str, float, str]]] = {}
        for s_idx, step in enumerate(act.steps):
            pct_str = PERCENT_RE.match(step.at).group(1)  # type: ignore[union-attr]
            frac = Fraction(Decimal(pct_str)) / 100
            ease_canon = resolved.easings_canonical.get(step.ease, "linear") if step.ease else "linear"
            step_loc = lookup_source_loc(smap, f"actions.{act_name}.steps[{s_idx}]")
            for target_node, channel, kind, val in _extract_step_channel_updates(
                step, param_map, step_loc, target_name, part_names, is_camera_entry, diags
            ):
                channel_steps.setdefault((target_node, channel), []).append((frac, kind, val, ease_canon))

        for (target_node, channel), pts in channel_steps.items():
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

            r_scale_vec = layout.node_scales.get(target_node, (1.0, 1.0, 1.0)) if layout is not None else (1.0, 1.0, 1.0)
            ax_scale = 1.0
            if channel.startswith("scale."):
                ax_idx = {"x": 0, "y": 1, "z": 2}[channel.split(".", 1)[1]]
                ax_scale = float(r_scale_vec[ax_idx])

            base = running_base.get(
                (target_node, channel),
                _default_base_for_channel(channel, cam_spec=cam_spec, rest_scale_val=ax_scale),
            )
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
                        val = raw_val * ax_scale if channel.startswith("scale.") else raw_val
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

    if layout is not None and resolved.uses_camera_nodes:
        _verify_camera_poles(layout, spans, diags)

    if diags:
        raise Stage1Error(diags)

    clips.sort(key=lambda c: (c.start_frame, c.story_index))
    return ExpansionOutput(spans=spans, cuts=cuts, clips=clips, warnings=warnings)
