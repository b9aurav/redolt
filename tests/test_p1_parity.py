"""P1 exit verification tests: quality targets and EEVEE vs Cycles parity (Section 15.1 & 21)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from engine_core.compile import compile_file
from engine_core.executor import run_blender_executor
from test_m1_executor import requires_blender
from test_p0_golden_images import _decode_png_rgb

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLES_DIR = REPO_ROOT / "examples"
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures"
QUALITY_TARGETS_DIR = REPO_ROOT / "docs" / "quality_targets"


def _resolve_target_yaml(scene_name: str) -> Path:
    ex_path = EXAMPLES_DIR / f"{scene_name}.yaml"
    return ex_path if ex_path.is_file() else (FIXTURES_DIR / f"{scene_name}.yaml")

P1_QUALITY_TARGETS: dict[str, set[str]] = {
    "pbr_showcase": {
        "camera_clip",
        "camera_cuts",
        "camera_nodes",
        "color_management",
        "dof",
        "material_noise",
        "material_pbr",
        "post_glare",
        "shading_bevel",
    },
    "zen_courtyard": {
        "camera_clip",
        "color_management",
        "material_noise",
        "material_pbr",
        "post_glare",
        "shading_bevel",
        "sky_nishita",
    },
    "rocket_launch": {
        "camera_clip",
        "color_management",
        "material_noise",
        "material_pbr",
        "post_glare",
        "shading_bevel",
        "sky_nishita",
    },
}

# Provisional mean luminance parity tolerance between EEVEE (preview) and Cycles (final)
PARITY_MEAN_LUMINANCE_TOLERANCE: float = 0.22


def _mean_rec709_luminance(png_path: Path) -> tuple[int, int, float]:
    width, height, rgb = _decode_png_rgb(png_path)
    total_luma = 0.0
    for idx in range(0, len(rgb), 3):
        r = rgb[idx] / 255.0
        g = rgb[idx + 1] / 255.0
        b = rgb[idx + 2] / 255.0
        total_luma += 0.2126 * r + 0.7152 * g + 0.0722 * b
    return width, height, total_luma / (width * height)


def test_p1_quality_target_scenes_compile_with_expected_features() -> None:
    assert (QUALITY_TARGETS_DIR / "README.md").is_file()

    for scene_name, expected_features in P1_QUALITY_TARGETS.items():
        yaml_path = _resolve_target_yaml(scene_name)
        compiled = compile_file(yaml_path, project_root=yaml_path.parent)
        assert compiled.ir.ir_version == "0.2.0"
        assert set(compiled.ir.features) == expected_features
        assert compiled.ir.output.color_management is not None
        assert compiled.ir.output.color_management.view_transform == "AgX"
        assert compiled.ir.post is not None and compiled.ir.post.glare is not None


@requires_blender
@pytest.mark.parametrize("scene_name", tuple(P1_QUALITY_TARGETS.keys()))
def test_p1_eevee_vs_cycles_single_frame_parity(scene_name: str, tmp_path: Path) -> None:
    yaml_path = _resolve_target_yaml(scene_name)
    compiled = compile_file(yaml_path, project_root=yaml_path.parent)

    ir_dict = json.loads(compiled.ir_json)
    ir_dict["output"]["preview"]["width"] = 320
    ir_dict["output"]["preview"]["height"] = 180
    ir_dict["output"]["preview"]["samples"] = 8
    ir_dict["output"]["final"]["width"] = 320
    ir_dict["output"]["final"]["height"] = 180
    ir_dict["output"]["final"]["samples"] = 12
    parity_ir_json = json.dumps(ir_dict, sort_keys=True)

    eevee_dir = tmp_path / "eevee"
    cycles_dir = tmp_path / "cycles"

    rc_prev, err_prev, _, _ = run_blender_executor(
        parity_ir_json,
        mode="preview",
        out_dir=eevee_dir,
        project_root=yaml_path.parent,
        frames="0-0",
    )
    assert rc_prev == 0, f"EEVEE preview failed for {scene_name}: {err_prev}"

    rc_fin, err_fin, _, _ = run_blender_executor(
        parity_ir_json,
        mode="final",
        out_dir=cycles_dir,
        project_root=yaml_path.parent,
        frames="0-0",
    )
    assert rc_fin == 0, f"Cycles final failed for {scene_name}: {err_fin}"

    eevee_pngs = sorted(eevee_dir.rglob("frame_000000.png"))
    cycles_pngs = sorted(cycles_dir.rglob("frame_000000.png"))
    assert len(eevee_pngs) == 1 and len(cycles_pngs) == 1

    ew, eh, eluma = _mean_rec709_luminance(eevee_pngs[0])
    cw, ch, cluma = _mean_rec709_luminance(cycles_pngs[0])

    assert (ew, eh) == (cw, ch) == (320, 180)
    assert abs(eluma - cluma) <= PARITY_MEAN_LUMINANCE_TOLERANCE, (
        f"EEVEE vs Cycles luminance drift on {scene_name}: "
        f"eevee={eluma:.4f}, cycles={cluma:.4f}, diff={abs(eluma - cluma):.4f}"
    )
