"""Generates deterministic golden IR files and P0 single-frame PNG baselines."""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import tempfile

from engine_core.compile import compile_file
from engine_core.executor import find_blender_executable, run_blender_executor

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLES_DIR = REPO_ROOT / "examples"
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures"
GOLDEN_IMAGES_DIR = REPO_ROOT / "tests" / "golden_images"
QUALITY_TARGETS_DIR = REPO_ROOT / "docs" / "quality_targets"

BENCHMARK_SCENES: tuple[str, ...] = (
    "stage_test",
    "rocket_launch",
    "glb_test",
    "pbr_showcase",
    "zen_courtyard",
)

QUALITY_TARGET_MAP: dict[str, str] = {
    "pbr_showcase": "target_1_pbr_showcase.png",
    "zen_courtyard": "target_2_zen_courtyard.png",
    "rocket_launch": "target_3_rocket_launch.png",
}


def main() -> int:
    parser = argparse.ArgumentParser(description="Compile golden IRs and render P0 single-frame golden PNGs.")
    parser.add_argument("--skip-render", action="store_true", help="Only compile *.yaml -> *.ir.json")
    parser.add_argument(
        "--force-targets",
        action="store_true",
        help="Overwrite existing reference frames in docs/quality_targets/",
    )
    args = parser.parse_args()

    yaml_files = sorted(EXAMPLES_DIR.glob("*.yaml")) + sorted(FIXTURES_DIR.glob("*.yaml"))
    if not yaml_files:
        raise SystemExit(f"No YAML files found in {EXAMPLES_DIR} or {FIXTURES_DIR}")

    compiled_by_stem: dict[str, tuple[Path, str]] = {}
    for yaml_path in yaml_files:
        out = compile_file(yaml_path, project_root=yaml_path.parent)
        ir_path = yaml_path.with_suffix(".ir.json")
        ir_path.write_text(out.ir_json, encoding="utf-8", newline="\n")
        compiled_by_stem[yaml_path.stem] = (yaml_path.parent, out.ir_json)
        warn_suffix = f" ({len(out.warnings)} warning(s))" if out.warnings else ""
        print(f"[IR] {yaml_path.name} -> {ir_path.name}{warn_suffix}")

    if args.skip_render:
        return 0

    blender_bin = find_blender_executable()
    if not blender_bin:
        print("[RENDER] Blender not found on PATH / <BRAND>_BLENDER_BIN; skipping PNG generation.")
        return 0

    GOLDEN_IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    QUALITY_TARGETS_DIR.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="p0_goldens_") as tmp:
        tmp_dir = Path(tmp)
        for scene_name in BENCHMARK_SCENES:
            entry = compiled_by_stem.get(scene_name)
            if entry is None:
                print(f"[WARN] Missing benchmark YAML for {scene_name}")
                continue
            project_root, ir_json = entry
            scene_out = tmp_dir / scene_name
            rc, err, _stdout, _stderr = run_blender_executor(
                ir_json,
                mode="preview",
                out_dir=scene_out,
                project_root=project_root,
                frames="0-0",
            )
            if rc != 0:
                raise RuntimeError(f"Failed rendering golden frame for {scene_name}: {err}")

            rendered_pngs = sorted(scene_out.rglob("frame_000000.png"))
            if len(rendered_pngs) != 1:
                raise RuntimeError(f"Expected 1 frame_000000.png for {scene_name}, found {rendered_pngs}")

            golden_png = GOLDEN_IMAGES_DIR / f"{scene_name}.png"
            shutil.copy2(rendered_pngs[0], golden_png)
            print(f"[PNG] {scene_name} -> {golden_png.relative_to(REPO_ROOT)}")

            target_fname = QUALITY_TARGET_MAP.get(scene_name)
            if target_fname is not None:
                target_dst = QUALITY_TARGETS_DIR / target_fname
                if args.force_targets or not target_dst.exists():
                    shutil.copy2(rendered_pngs[0], target_dst)
                    print(f"[TARGET] {scene_name} -> {target_dst.relative_to(REPO_ROOT)}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
