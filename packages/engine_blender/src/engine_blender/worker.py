"""Headless Blender worker entry point (standard library + bpy only)."""

from __future__ import annotations

import argparse
import json
import os
import sys

SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from engine_blender.build.errors import EngineBlenderError
from engine_blender.build.render import configure_render_format, render_scene, resolve_output_target
from engine_blender.build.scene_setup import build_scene_from_ir, validate_ir_envelope


def emit_engine_error(code: str, message: str, src: dict | None = None, hint: str | None = None) -> None:
    payload = {"code": code, "message": message, "src": src, "hint": hint}
    print(f"ENGINE_ERROR {json.dumps(payload, sort_keys=True)}", file=sys.stderr)


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Stage 2 headless Blender executor")
    p.add_argument("--ir", required=True, help="Path to scene_ir.json")
    p.add_argument("--mode", choices=("preview", "final"), default="preview")
    p.add_argument("--out", default=".", help="Base output directory")
    p.add_argument("--root", default=None, help="Project root directory for resolving IR asset paths")
    p.add_argument("--frames", default=None, help="Optional inclusive frame slice A-B")
    p.add_argument("--no-render", action="store_true", help="Build scene without rendering")
    return p.parse_args(argv)


def main() -> int:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else sys.argv[1:]
    args = parse_args(argv)

    try:
        with open(args.ir, "r", encoding="utf-8") as f:
            ir = json.load(f)
    except OSError as exc:
        emit_engine_error("X_BUILD_FAILED", f"Failed to read IR file: {exc}")
        return 3

    try:
        validate_ir_envelope(ir)
    except EngineBlenderError as exc:
        emit_engine_error(exc.code, exc.message, src=exc.src, hint=exc.hint)
        return 3

    try:
        import bpy  # noqa: F401
    except ImportError:
        emit_engine_error("X_BUILD_FAILED", "bpy module is unavailable outside Blender runtime")
        return 3

    project_root = os.path.abspath(args.root) if args.root else os.path.dirname(os.path.abspath(args.ir))
    try:
        built = build_scene_from_ir(ir, project_root=project_root)
        if not args.no_render:
            render_scene(built["scene"], ir, args.mode, args.out, frames_arg=args.frames)
    except EngineBlenderError as exc:
        emit_engine_error(exc.code, exc.message, src=exc.src, hint=exc.hint)
        return 3
    except Exception as exc:  # pragma: no cover - defensive runtime boundary
        emit_engine_error("X_BUILD_FAILED", f"Unexpected executor failure: {exc}")
        return 3

    return 0


__all__ = [
    "configure_render_format",
    "emit_engine_error",
    "main",
    "parse_args",
    "resolve_output_target",
]


if __name__ == "__main__":
    raise SystemExit(main())
