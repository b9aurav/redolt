"""Render engine resolution, path sandboxing, format setup, and rendering."""

from __future__ import annotations

import json
import os
import sys
from typing import Any

from ..compat import configure_image_settings_format, set_eevee_samples
from .errors import EngineBlenderError
from .primitives import ir_frame_to_blender

ENGINE_FAMILY_PREFERENCES: dict[str, tuple[str, ...]] = {
    "fast": ("WORKBENCH", "EEVEE"),
    "quality": ("CYCLES", "EEVEE"),
}



def emit_progress(phase: str, **fields: Any) -> None:
    """Writes a flushed structured progress line for Stage 1 CLI consumption."""
    payload: dict[str, Any] = {"phase": phase, **fields}
    print(f"ENGINE_PROGRESS {json.dumps(payload, sort_keys=True)}", flush=True)


def resolve_output_target(out_dir: str, rel_path: str) -> str:
    """Resolves `<out_dir>/<rel_path>` and refuses any path escaping `out_dir`."""
    if not rel_path or os.path.isabs(rel_path) or "\\" in rel_path or ".." in rel_path.split("/"):
        raise ValueError(f"Output path escapes base directory: {rel_path}")
    base_real = os.path.realpath(os.path.abspath(out_dir))
    target_real = os.path.realpath(os.path.abspath(os.path.join(base_real, rel_path)))
    if os.path.commonpath([base_real, target_real]) != base_real or target_real == base_real:
        raise ValueError(f"Output path escapes base directory: {rel_path}")
    return target_real


def resolve_render_engine(scene: Any, abstract_engine: str) -> str:
    """Maps `fast` / `quality` to an available Blender render engine at runtime."""
    enum_items = scene.render.bl_rna.properties["engine"].enum_items
    available = [(e.identifier, f"{e.identifier} {getattr(e, 'name', '')}".upper()) for e in enum_items]
    for family in ENGINE_FAMILY_PREFERENCES.get(abstract_engine, ()):
        for ident, label in available:
            if family in label:
                return ident
    if available:
        return available[0][0]
    raise EngineBlenderError("X_BUILD_FAILED", f"No render engines available for '{abstract_engine}'")


def _set_rna_enum(target: Any, attr: str, value: str) -> None:
    """Safely sets a Blender RNA enum property, ignoring builds lacking that option."""
    if not hasattr(target, attr):
        return
    bl_rna = getattr(target, "bl_rna", None)
    props = getattr(bl_rna, "properties", None)
    if props is not None and attr in props:
        enum_items = getattr(props[attr], "enum_items", None)
        if enum_items:
            identifiers = {e.identifier for e in enum_items}
            if value not in identifiers:
                return
    try:
        setattr(target, attr, value)
    except (AttributeError, TypeError, ValueError):
        pass


def configure_cycles_quality(scene: Any, profile: dict[str, Any] | None = None) -> None:
    """Configures Cycles OIDN denoising, caustic suppression, bounce depth, and adaptive sampling."""
    cycles = getattr(scene, "cycles", None)
    if cycles is None:
        return

    denoise_override = profile.get("denoise") if isinstance(profile, dict) else None
    use_denoise = True if denoise_override is None else bool(denoise_override)
    if hasattr(cycles, "use_denoising"):
        cycles.use_denoising = use_denoise

    if use_denoise:
        _set_rna_enum(cycles, "denoiser", "OPENIMAGEDENOISE")
        _set_rna_enum(cycles, "denoising_input_passes", "RGB_ALBEDO_NORMAL")

    if hasattr(cycles, "caustics_reflective"):
        cycles.caustics_reflective = False
    if hasattr(cycles, "caustics_refractive"):
        cycles.caustics_refractive = False
    if hasattr(cycles, "sample_clamp_indirect"):
        cycles.sample_clamp_indirect = 10.0
    if hasattr(cycles, "blur_glossy"):
        cycles.blur_glossy = 1.0
    if hasattr(cycles, "filter_glossy"):
        cycles.filter_glossy = 1.0

    for bounce_attr in ("transmission_bounces", "max_bounces", "transparent_max_bounces"):
        if hasattr(cycles, bounce_attr):
            try:
                cur_val = int(getattr(cycles, bounce_attr))
            except (TypeError, ValueError):
                cur_val = 0
            setattr(cycles, bounce_attr, max(8, cur_val))

    if hasattr(cycles, "use_adaptive_sampling"):
        cycles.use_adaptive_sampling = True
    if hasattr(cycles, "adaptive_threshold"):
        cycles.adaptive_threshold = 0.02


def configure_eevee_quality(scene: Any, ir: dict[str, Any], profile: dict[str, Any] | None = None) -> int:
    """Configures Blender 5.x EEVEE TAA samples, full-res raytracing, denoising, and soft shadows."""
    out_cfg = ir.get("output") or {}
    final_prof = out_cfg.get("final") or {}
    final_samples = int(final_prof.get("samples") or 0)
    preview_samples = int((profile or {}).get("samples") or 0)

    is_medium_or_high = preview_samples >= 16 and final_samples >= 64
    is_high = preview_samples >= 16 and final_samples >= 128

    if is_high:
        target_samples = 64
    elif is_medium_or_high:
        target_samples = 64
    elif preview_samples >= 8:
        target_samples = 16
    else:
        target_samples = max(1, preview_samples)

    set_eevee_samples(scene, target_samples)
    eevee = getattr(scene, "eevee", None)
    if eevee is None or not is_medium_or_high:
        return target_samples

    if hasattr(eevee, "shadow_ray_count"):
        eevee.shadow_ray_count = 3
    if hasattr(eevee, "shadow_step_count"):
        eevee.shadow_step_count = 8
    if hasattr(eevee, "shadow_resolution_scale"):
        eevee.shadow_resolution_scale = 1.0
    if hasattr(eevee, "use_shadow_jitter_viewport"):
        eevee.use_shadow_jitter_viewport = False

    for obj in getattr(scene, "objects", ()):
        if getattr(obj, "type", None) == "LIGHT" and getattr(obj, "data", None) is not None:
            if hasattr(obj.data, "use_shadow_jitter"):
                obj.data.use_shadow_jitter = True

    if hasattr(eevee, "use_raytracing"):
        eevee.use_raytracing = True
    rt = getattr(eevee, "ray_tracing_options", None)
    if rt is not None:
        _set_rna_enum(rt, "resolution_scale", "1")
        for flag in ("use_denoise", "denoise_spatial", "denoise_temporal", "denoise_bilateral"):
            if hasattr(rt, flag):
                setattr(rt, flag, True)
        if hasattr(rt, "screen_trace_quality"):
            rt.screen_trace_quality = 0.5
        if hasattr(rt, "screen_trace_thickness"):
            rt.screen_trace_thickness = 0.03

    return target_samples


def format_render_summary(scene: Any, engine_id: str) -> str:
    """Builds a single-line diagnostic summary of active engine, sampling, raytracing, and denoising."""
    up = engine_id.upper()
    if "CYCLES" in up and hasattr(scene, "cycles"):
        c = scene.cycles
        samples = getattr(c, "samples", "?")
        denoise = getattr(c, "use_denoising", False)
        denoiser = getattr(c, "denoiser", "?")
        tx_bounces = getattr(c, "transmission_bounces", "?")
        return f"engine={engine_id} samples={samples} denoiser={denoiser}({denoise}) transmission_bounces={tx_bounces}"

    if "EEVEE" in up and hasattr(scene, "eevee"):
        e = scene.eevee
        samples = getattr(e, "taa_render_samples", getattr(e, "samples", "?"))
        rt_on = getattr(e, "use_raytracing", False)
        rt = getattr(e, "ray_tracing_options", None)
        rt_res = getattr(rt, "resolution_scale", "?") if rt is not None else "?"
        rt_denoise = getattr(rt, "use_denoise", False) if rt is not None else False
        sh_rays = getattr(e, "shadow_ray_count", "?")
        sh_steps = getattr(e, "shadow_step_count", "?")
        return (
            f"engine={engine_id} samples={samples} raytracing={rt_on} "
            f"rt_res={rt_res} denoiser={rt_denoise} shadow_rays={sh_rays} shadow_steps={sh_steps}"
        )

    return f"engine={engine_id}"


def apply_render_samples(scene: Any, engine_id: str, samples: int) -> None:
    """Applies sample count to whichever render engine property is active."""
    if "CYCLES" in engine_id.upper() and hasattr(scene, "cycles") and hasattr(scene.cycles, "samples"):
        scene.cycles.samples = int(samples)
    else:
        set_eevee_samples(scene, int(samples))


def configure_render_format(scene: Any, fmt: str) -> None:
    """Feature-guarded Blender 5.x render output format configuration."""
    img = scene.render.image_settings
    if fmt == "mp4":
        configure_image_settings_format(img, "VIDEO", "FFMPEG")
        scene.render.ffmpeg.format = "MPEG4"
        scene.render.ffmpeg.codec = "H264"
    elif fmt == "png":
        configure_image_settings_format(img, "IMAGE", "PNG")
    else:
        raise EngineBlenderError("X_BUILD_FAILED", f"Unsupported render image format: {fmt}")


def parse_frame_slice(frames_arg: str | None, default_start: int, default_end: int) -> tuple[int, int]:
    """Parses optional `A-B` inclusive IR frame slice."""
    if frames_arg is None:
        return default_start, default_end
    parts = frames_arg.split("-")
    if len(parts) != 2:
        raise EngineBlenderError("X_BUILD_FAILED", f"Invalid --frames slice '{frames_arg}', expected A-B")
    try:
        start_f = int(parts[0])
        end_f = int(parts[1])
    except ValueError as exc:
        raise EngineBlenderError("X_BUILD_FAILED", f"Invalid --frames integers '{frames_arg}'") from exc
    if start_f < default_start or end_f < start_f or end_f > default_end:
        raise EngineBlenderError(
            "X_BUILD_FAILED",
            f"Frame slice '{frames_arg}' outside valid range [{default_start}, {default_end}]",
        )
    return start_f, end_f


def render_scene(
    scene: Any,
    ir: dict[str, Any],
    mode: str,
    out_dir: str,
    frames_arg: str | None = None,
    greybox: bool = False,
    resume: bool = False,
) -> list[str]:
    """Executes preview or final render to PNG frames or MP4 and returns written paths."""
    import bpy

    if greybox and mode != "preview":
        raise EngineBlenderError("X_BUILD_FAILED", "--greybox is allowed only with --mode preview")

    out_cfg = ir["output"]
    profile = out_cfg[mode]

    engine_id = resolve_render_engine(scene, profile["engine"])
    scene.render.engine = engine_id
    scene.render.resolution_x = int(profile["width"])
    scene.render.resolution_y = int(profile["height"])
    scene.render.resolution_percentage = 100
    if "CYCLES" in engine_id.upper():
        apply_render_samples(scene, engine_id, int(profile["samples"]))
        configure_cycles_quality(scene, profile)
    elif "EEVEE" in engine_id.upper():
        configure_eevee_quality(scene, ir, profile)
    else:
        apply_render_samples(scene, engine_id, int(profile["samples"]))

    render_summary = format_render_summary(scene, engine_id)
    print(f"RENDER_CONFIG {render_summary}", flush=True)

    try:
        target_path = resolve_output_target(out_dir, out_cfg["path"])
    except ValueError as exc:
        raise EngineBlenderError("X_BUILD_FAILED", str(exc)) from exc

    ir_start, ir_end = parse_frame_slice(
        frames_arg,
        int(out_cfg["frame_start"]),
        int(out_cfg["frame_end"]),
    )

    total_frames = max(1, (ir_end - ir_start) + 1)
    emit_progress(
        "render_start",
        mode=mode,
        engine=engine_id,
        width=int(profile["width"]),
        height=int(profile["height"]),
        total=total_frames,
        summary=render_summary,
    )

    written: list[str] = []
    if frames_arg is not None or out_cfg["format"] == "png_sequence":
        out_folder = os.path.splitext(target_path)[0] if out_cfg["format"] == "mp4" else target_path
        os.makedirs(out_folder, exist_ok=True)
        configure_render_format(scene, "png")
        for idx, ir_f in enumerate(range(ir_start, ir_end + 1), start=1):
            frame_path = os.path.join(out_folder, f"frame_{ir_f:06d}.png")
            if resume and os.path.isfile(frame_path) and os.path.getsize(frame_path) > 0:
                written.append(frame_path)
                emit_progress("render", current=idx, total=total_frames, frame=ir_f, skipped=True)
                continue
            scene.frame_set(ir_frame_to_blender(ir_f))
            scene.render.filepath = frame_path
            bpy.ops.render.render(write_still=True)
            written.append(frame_path)
            emit_progress("render", current=idx, total=total_frames, frame=ir_f, skipped=False)
    else:
        os.makedirs(os.path.dirname(target_path), exist_ok=True)
        configure_render_format(scene, "mp4")
        scene.frame_start = ir_frame_to_blender(ir_start)
        scene.frame_end = ir_frame_to_blender(ir_end)
        scene.render.filepath = target_path

        b_start = scene.frame_start
        rendered_count = [0]

        def _on_frame_done(scn: Any, _depsgraph: Any = None) -> None:
            rendered_count[0] += 1
            ir_f = max(ir_start, int(scn.frame_current) - b_start + ir_start)
            emit_progress("render", current=rendered_count[0], total=total_frames, frame=ir_f, skipped=False)

        handlers = getattr(bpy.app.handlers, "render_write", None)
        if handlers is None:
            handlers = getattr(bpy.app.handlers, "render_post", None)
        if handlers is not None:
            handlers.append(_on_frame_done)
        try:
            bpy.ops.render.render(animation=True)
        finally:
            if handlers is not None and _on_frame_done in handlers:
                handlers.remove(_on_frame_done)
        written.append(target_path)

    return written
