"""Render engine resolution, path sandboxing, format setup, and rendering."""

from __future__ import annotations

import os
from typing import Any

from .errors import EngineBlenderError
from .primitives import ir_frame_to_blender

ENGINE_FAMILY_PREFERENCES: dict[str, tuple[str, ...]] = {
    "fast": ("WORKBENCH", "EEVEE"),
    "quality": ("CYCLES", "EEVEE"),
}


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


def apply_render_samples(scene: Any, engine_id: str, samples: int) -> None:
    """Applies sample count to whichever render engine property is active."""
    if "CYCLES" in engine_id.upper() and hasattr(scene, "cycles") and hasattr(scene.cycles, "samples"):
        scene.cycles.samples = int(samples)
    elif hasattr(scene, "eevee"):
        if hasattr(scene.eevee, "taa_render_samples"):
            scene.eevee.taa_render_samples = int(samples)
        elif hasattr(scene.eevee, "samples"):
            scene.eevee.samples = int(samples)


def configure_render_format(scene: Any, fmt: str) -> None:
    """Feature-guarded Blender 4.x / 5.x render output format configuration."""
    img = scene.render.image_settings
    if fmt == "mp4":
        if hasattr(img, "media_type"):
            media_enum = [e.identifier for e in img.bl_rna.properties["media_type"].enum_items]
            if "VIDEO" not in media_enum:
                raise EngineBlenderError("X_ENCODER_UNAVAILABLE", "Blender build does not support VIDEO media_type")
            img.media_type = "VIDEO"
        format_enum = [e.identifier for e in img.bl_rna.properties["file_format"].enum_items]
        if "FFMPEG" not in format_enum:
            raise EngineBlenderError("X_ENCODER_UNAVAILABLE", "Built-in FFMPEG encoder is unavailable")
        img.file_format = "FFMPEG"
        scene.render.ffmpeg.format = "MPEG4"
        scene.render.ffmpeg.codec = "H264"
    elif fmt == "png":
        if hasattr(img, "media_type"):
            img.media_type = "IMAGE"
        img.file_format = "PNG"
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
) -> list[str]:
    """Executes preview or final render to PNG frames or MP4 and returns written paths."""
    import bpy

    out_cfg = ir["output"]
    profile = out_cfg[mode]

    engine_id = resolve_render_engine(scene, profile["engine"])
    scene.render.engine = engine_id
    scene.render.resolution_x = int(profile["width"])
    scene.render.resolution_y = int(profile["height"])
    scene.render.resolution_percentage = 100
    apply_render_samples(scene, engine_id, int(profile["samples"]))

    try:
        target_path = resolve_output_target(out_dir, out_cfg["path"])
    except ValueError as exc:
        raise EngineBlenderError("X_BUILD_FAILED", str(exc)) from exc

    ir_start, ir_end = parse_frame_slice(
        frames_arg,
        int(out_cfg["frame_start"]),
        int(out_cfg["frame_end"]),
    )

    written: list[str] = []
    if frames_arg is not None or out_cfg["format"] == "png_sequence":
        out_folder = os.path.splitext(target_path)[0] if out_cfg["format"] == "mp4" else target_path
        os.makedirs(out_folder, exist_ok=True)
        configure_render_format(scene, "png")
        for ir_f in range(ir_start, ir_end + 1):
            scene.frame_set(ir_frame_to_blender(ir_f))
            frame_path = os.path.join(out_folder, f"frame_{ir_f:06d}.png")
            scene.render.filepath = frame_path
            bpy.ops.render.render(write_still=True)
            written.append(frame_path)
    else:
        os.makedirs(os.path.dirname(target_path), exist_ok=True)
        configure_render_format(scene, "mp4")
        scene.frame_start = ir_frame_to_blender(ir_start)
        scene.frame_end = ir_frame_to_blender(ir_end)
        scene.render.filepath = target_path
        bpy.ops.render.render(animation=True)
        written.append(target_path)

    return written
