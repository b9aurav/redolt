"""Headless Blender worker entry point (standard library + bpy only)."""

from __future__ import annotations

import argparse
import json
import os
import sys

SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from engine_blender.build.registry import SUPPORTED_CHANNELS, SUPPORTED_GEOMETRY_KINDS


def emit_engine_error(code: str, message: str, src: dict | None = None, hint: str | None = None) -> None:
    payload = {"code": code, "message": message, "src": src, "hint": hint}
    print(f"ENGINE_ERROR {json.dumps(payload, sort_keys=True)}", file=sys.stderr)


def resolve_output_target(out_dir: str, rel_path: str) -> str:
    """Resolves `<out_dir>/<rel_path>` and refuses any path escaping `out_dir`."""
    base_abs = os.path.abspath(out_dir)
    if os.path.isabs(rel_path) or "\\" in rel_path or ".." in rel_path.split("/"):
        raise ValueError(f"Output path escapes base directory: {rel_path}")
    target_abs = os.path.abspath(os.path.join(base_abs, rel_path))
    if os.path.commonpath([base_abs, target_abs]) != base_abs:
        raise ValueError(f"Output path escapes base directory: {rel_path}")
    return target_abs


def configure_render_format(scene, fmt: str) -> None:
    """Feature-guarded Blender 4.x / 5.x render output format configuration."""
    img = scene.render.image_settings
    if fmt == "mp4":
        if hasattr(img, "media_type"):
            img.media_type = "VIDEO"
        img.file_format = "FFMPEG"
        scene.render.ffmpeg.format = "MPEG4"
        scene.render.ffmpeg.codec = "H264"
    else:
        if hasattr(img, "media_type"):
            img.media_type = "IMAGE"
        img.file_format = "PNG"


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Stage 2 headless Blender executor")
    p.add_argument("--ir", required=True, help="Path to scene_ir.json")
    p.add_argument("--mode", choices=("preview", "final"), default="preview")
    p.add_argument("--out", default=".", help="Base output directory")
    p.add_argument("--frames", default=None, help="Optional inclusive frame slice A-B")
    return p.parse_args(argv)


def main() -> int:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else sys.argv[1:]
    args = parse_args(argv)
    with open(args.ir, "r", encoding="utf-8") as f:
        ir = json.load(f)

    major = int(str(ir.get("ir_version", "0.0.0")).split(".")[0])
    if major != 0:
        emit_engine_error("X_IR_VERSION", f"Unsupported IR major version: {major}")
        return 3

    for obj in ir.get("objects", []):
        kind = (obj.get("geometry") or {}).get("kind")
        if kind not in SUPPORTED_GEOMETRY_KINDS:
            emit_engine_error("X_UNKNOWN_KIND", f"Unknown geometry kind: {kind}", src=obj.get("src"))
            return 3

    for trk in ir.get("tracks", []):
        ch = (trk.get("target") or {}).get("channel")
        if ch not in SUPPORTED_CHANNELS:
            emit_engine_error("X_UNKNOWN_CHANNEL", f"Unknown channel: {ch}", src=trk.get("src"))
            return 3

    try:
        import bpy  # noqa: F401
    except ImportError:
        emit_engine_error("X_BUILD_FAILED", "bpy module is unavailable outside Blender runtime")
        return 3

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
