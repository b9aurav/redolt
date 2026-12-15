"""H4 tests: SDF primitives, smooth union/subtraction, marching tetrahedra, limits, determinism, and faceted owl (Section 29.7 & 29.11)."""

from __future__ import annotations

import json
from pathlib import Path
import time

import pytest

from engine_core.cli import main as cli_main
from engine_core.compile import compile_file
from engine_core.errors import Stage1Error
from engine_core.executor import run_blender_executor
from engine_geometry import (
    KERNEL_VERSION,
    GeometryError,
    build_mesh,
    compute_bounds,
    estimate_triangles,
    mesh_digest,
    verify_mesh,
)
from test_m1_executor import requires_blender


# ---------------------------------------------------------------------------
# Kernel H4 tests: SDF shapes, smooth union & subtraction, limits, determinism
# ---------------------------------------------------------------------------


def test_h4_sdf_all_shapes_smooth_union_subtract_and_determinism() -> None:
    args = {
        "grid": 24,
        "blend": 0.03,
        "shapes": [
            {"type": "ellipsoid", "radii": [0.06, 0.055, 0.08], "pos": [0.0, 0.0, 0.08]},
            {"type": "sphere", "radius": 0.05, "pos": [0.0, 0.0, 0.16]},
            {"type": "capsule", "radius": 0.015, "a": [-0.04, 0.0, 0.06], "b": [-0.07, 0.01, 0.12]},
            {"type": "rounded_box", "size": [0.06, 0.04, 0.03], "radius": 0.008, "pos": [0.0, 0.01, 0.02], "rotate_deg": [0.0, 0.0, 15.0]},
        ],
        "subtract": [
            {"type": "sphere", "radius": 0.018, "pos": [0.02, -0.048, 0.165]},
            {"type": "sphere", "radius": 0.018, "pos": [-0.02, -0.048, 0.165]},
        ],
        "crease_deg": 0.0,
    }
    t0 = time.perf_counter()
    m1 = build_mesh("sdf", args)
    elapsed = time.perf_counter() - t0
    assert elapsed < 5.0

    m2 = build_mesh("sdf", args)
    verify_mesh(m1)
    assert mesh_digest(m1) == mesh_digest(m2)
    assert len(m1.faces) == estimate_triangles("sdf", args)

    b = compute_bounds("sdf", args)
    xs = [v[0] for v in m1.vertices]
    ys = [v[1] for v in m1.vertices]
    zs = [v[2] for v in m1.vertices]
    assert b.min == pytest.approx((min(xs), min(ys), min(zs)), abs=1e-6)
    assert b.max == pytest.approx((max(xs), max(ys), max(zs)), abs=1e-6)


def test_h4_sdf_limits_and_error_cases() -> None:
    valid_shape = {"type": "sphere", "radius": 0.05}

    # Grid > 96 -> E_LIMIT
    with pytest.raises(GeometryError) as e_grid_hi:
        build_mesh("sdf", {"shapes": [valid_shape], "grid": 97})
    assert e_grid_hi.value.code == "E_LIMIT"

    # Grid < 4 -> E_SDF
    with pytest.raises(GeometryError) as e_grid_lo:
        build_mesh("sdf", {"shapes": [valid_shape], "grid": 3})
    assert e_grid_lo.value.code == "E_SDF"

    # Shapes > 64 -> E_LIMIT
    with pytest.raises(GeometryError) as e_sh_lim:
        build_mesh("sdf", {"shapes": [valid_shape] * 65, "grid": 16})
    assert e_sh_lim.value.code == "E_LIMIT"

    # Empty shapes -> E_SDF
    with pytest.raises(GeometryError) as e_empty:
        build_mesh("sdf", {"shapes": [], "grid": 16})
    assert e_empty.value.code == "E_SDF"

    # Unknown shape type -> E_SDF
    with pytest.raises(GeometryError) as e_kind:
        build_mesh("sdf", {"shapes": [{"type": "torus", "radius": 0.1}], "grid": 16})
    assert e_kind.value.code == "E_SDF"

    # Negative blend -> E_SDF
    with pytest.raises(GeometryError) as e_blend:
        build_mesh("sdf", {"shapes": [valid_shape], "blend": -0.01, "grid": 16})
    assert e_blend.value.code == "E_SDF"

    # Subtraction completely erasing additive shape -> empty surface E_SDF
    with pytest.raises(GeometryError) as e_erased:
        build_mesh(
            "sdf",
            {
                "shapes": [{"type": "sphere", "radius": 0.02}],
                "subtract": [{"type": "sphere", "radius": 0.10}],
                "blend": 0.0,
                "grid": 16,
            },
        )
    assert e_erased.value.code == "E_SDF"


# ---------------------------------------------------------------------------
# Stage 1 & Blender Stage 2 H4 tests: faceted owl reference
# ---------------------------------------------------------------------------


def test_h4_owl_model_stage1_compilation_and_errors(tmp_path: Path) -> None:
    model_path = tmp_path / "models" / "owl_body.model.yaml"
    model_path.parent.mkdir(parents=True, exist_ok=True)
    model_path.write_text(
        """
model: owl_body
model_version: 1.0.0
crease_deg: 0
parts:
  body:
    op: sdf
    grid: 20
    blend: 0.02
    shapes:
      - {type: ellipsoid, radii: [0.055, 0.050, 0.070], pos: [0, 0, 0.070]}
      - {type: sphere, radius: 0.045, pos: [0, 0, 0.145]}
      - {type: capsule, radius: 0.014, a: [-0.048, 0, 0.045], b: [-0.058, 0.01, 0.105]}
      - {type: capsule, radius: 0.014, a: [0.048, 0, 0.045], b: [0.058, 0.01, 0.105]}
    subtract:
      - {type: sphere, radius: 0.014, pos: [-0.018, -0.042, 0.150]}
      - {type: sphere, radius: 0.014, pos: [0.018, -0.042, 0.150]}
    material: clay
""",
        encoding="utf-8",
    )

    scene_path = tmp_path / "owl_scene.yaml"
    scene_path.write_text(
        """
import: [models/owl_body.model.yaml]
video: {length: 1s, fps: 24, size: 320x240, quality: low}
objects:
  owl: {use: owl_body, position: center}
output: out.mp4
""",
        encoding="utf-8",
    )
    compiled = compile_file(scene_path, project_root=tmp_path)
    body = next(n for n in compiled.ir.objects if n.id == "owl.body")
    assert body.geometry.kind == "mesh_recipe"
    assert body.geometry.op == "sdf"
    assert body.geometry.kernel_version == KERNEL_VERSION
    assert body.geometry.triangles > 0
    assert cli_main(["check", str(scene_path), "--verify-geometry"]) == 0

    # Stage 1 E_LIMIT on grid > 96
    bad_grid = tmp_path / "models" / "bad_grid.model.yaml"
    bad_grid.write_text(
        "model: bad_grid\nmodel_version: 1.0.0\nparts:\n"
        "  p: {op: sdf, grid: 100, shapes: [{type: sphere, radius: 0.1}]}\n",
        encoding="utf-8",
    )
    bad_scene = tmp_path / "bad_grid.yaml"
    bad_scene.write_text(
        "import: [models/bad_grid.model.yaml]\n"
        "video: {length: 1s, fps: 24, size: 320x240, quality: low}\n"
        "objects: {o: {use: bad_grid}}\n"
        "output: out.mp4\n",
        encoding="utf-8",
    )
    with pytest.raises(Stage1Error) as e_lim:
        compile_file(bad_scene, project_root=tmp_path)
    assert e_lim.value.items[0].code == "E_LIMIT"


@requires_blender
def test_h4_faceted_owl_reference_render_in_blender(tmp_path: Path) -> None:
    model_path = tmp_path / "models" / "faceted_owl.model.yaml"
    model_path.parent.mkdir(parents=True, exist_ok=True)
    model_path.write_text(
        """
model: faceted_owl
model_version: 1.0.0
crease_deg: 0
parts:
  body:
    op: sdf
    grid: 18
    blend: 0.02
    shapes:
      - {type: ellipsoid, radii: [0.055, 0.050, 0.070], pos: [0, 0, 0.070]}
      - {type: sphere, radius: 0.045, pos: [0, 0, 0.145]}
    material: clay
  beak:
    op: cone
    radius: 0.012
    height: 0.025
    segments: 6
    orient: -y
    offset: [0, -0.045]
    elevation: 0.140
    material: {color: "#E09F3E", roughness: 0.5}
""",
        encoding="utf-8",
    )
    scene_path = tmp_path / "owl.yaml"
    scene_path.write_text(
        """
import: [models/faceted_owl.model.yaml]
video: {length: 1s, fps: 24, size: 160x120, quality: low, seed: 1}
objects:
  owl: {use: faceted_owl, position: center}
camera: {view: three_quarter, shot: close, look_at: owl}
scene: {light: studio}
output: out.mp4
""",
        encoding="utf-8",
    )
    compiled = compile_file(scene_path, project_root=tmp_path)
    ir_dict = json.loads(compiled.ir_json)
    ir_dict["output"]["preview"]["samples"] = 4

    rc, err, _, _ = run_blender_executor(
        json.dumps(ir_dict, sort_keys=True),
        mode="preview",
        out_dir=tmp_path / "render",
        project_root=tmp_path,
        frames="0-0",
    )
    assert rc == 0, f"Faceted owl preview failed: {err}"
    assert len(sorted((tmp_path / "render").rglob("frame_000000.png"))) == 1
