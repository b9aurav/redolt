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
from engine_blender.build.mesh_recipe import MeshRecipeBuildError, ensure_engine_geometry_on_path
from engine_blender.build.render import configure_render_format, emit_progress, render_scene, resolve_output_target
from engine_blender.build.scene_setup import build_scene_from_ir, validate_ir_envelope
from engine_blender.compat import check_blender_version

ensure_engine_geometry_on_path()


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
    p.add_argument("--greybox", action="store_true", help="Render in neutral greybox mode (preview only)")
    p.add_argument("--resume", action="store_true", help="Skip existing frame PNGs when rendering")
    p.add_argument("--no-render", action="store_true", help="Build scene without rendering")
    return p.parse_args(argv)


def main() -> int:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else sys.argv[1:]
    args = parse_args(argv)

    # Section 11 startup order: (1) Blender >= 5.0.0 when running inside Blender
    try:
        import bpy  # type: ignore[import-not-found]
    except ImportError:
        bpy = None

    if bpy is not None:
        try:
            check_blender_version(bpy.app.version)
        except EngineBlenderError as exc:
            emit_engine_error(exc.code, exc.message, src=exc.src, hint=exc.hint)
            return 3

    if args.greybox and args.mode != "preview":
        emit_engine_error("X_BUILD_FAILED", "--greybox is allowed only with --mode preview")
        return 3

    # (2) Read and parse IR JSON
    try:
        with open(args.ir, "r", encoding="utf-8") as f:
            ir = json.load(f)
    except (OSError, json.JSONDecodeError) as exc:
        emit_engine_error("X_BUILD_FAILED", f"Failed to read IR file: {exc}")
        return 3

    # (3) ir_version major and (4) features before deleting default scene or importing assets
    try:
        validate_ir_envelope(ir)
    except EngineBlenderError as exc:
        emit_engine_error(exc.code, exc.message, src=exc.src, hint=exc.hint)
        return 3

    if bpy is None:
        emit_engine_error("X_BUILD_FAILED", "bpy module is unavailable outside Blender runtime")
        return 3

    project_root = os.path.abspath(args.root) if args.root else os.path.dirname(os.path.abspath(args.ir))
    try:
        emit_progress("build", message="Building scene in Blender...")
        built = build_scene_from_ir(ir, project_root=project_root, greybox=bool(args.greybox))
        scene = built["scene"]

        # P5: optional Cycles denoising on final profile
        final_prof = (ir.get("output") or {}).get("final") or {}
        if args.mode == "final" and final_prof.get("denoise") is not None:
            if hasattr(scene, "cycles") and hasattr(scene.cycles, "use_denoising"):
                scene.cycles.use_denoising = bool(final_prof["denoise"])

        # P5: --resume skips existing frame files
        if args.resume:
            scene.render.use_overwrite = False
            scene.render.use_placeholder = False

        if not args.no_render:
            render_scene(
                scene,
                ir,
                args.mode,
                args.out,
                frames_arg=args.frames,
                greybox=bool(args.greybox),
                resume=bool(args.resume),
            )
    except (EngineBlenderError, MeshRecipeBuildError) as exc:
        emit_engine_error(exc.code, exc.message, src=exc.src, hint=getattr(exc, "hint", None))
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
