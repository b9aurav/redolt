"""H2 tests: tube, loft, deterministic hashes, kernel_version checks, and error triggers (Section 29.5, 29.10, 29.11)."""

from __future__ import annotations

import json
from pathlib import Path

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


def _assert_mesh_matches_bounds(op: str, args: dict, modifiers: dict | None = None, exact: bool = True) -> None:
    m1 = build_mesh(op, args, modifiers)
    m2 = build_mesh(op, args, modifiers)
    verify_mesh(m1)
    assert mesh_digest(m1) == mesh_digest(m2)
    assert len(m1.faces) == estimate_triangles(op, args, modifiers)
    b = compute_bounds(op, args, modifiers)
    xs = [v[0] for v in m1.vertices]
    ys = [v[1] for v in m1.vertices]
    zs = [v[2] for v in m1.vertices]
    actual_min = (min(xs), min(ys), min(zs))
    actual_max = (max(xs), max(ys), max(zs))
    if exact:
        assert b.min == pytest.approx(actual_min, abs=1e-6)
        assert b.max == pytest.approx(actual_max, abs=1e-6)
    else:
        for i in range(3):
            assert b.min[i] <= actual_min[i] + 1e-6
            assert b.max[i] >= actual_max[i] - 1e-6


# ---------------------------------------------------------------------------
# Kernel H2 tests: tube & loft
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("cap", ("flat", "round"))
def test_h2_tube_branch_topology_bounds_and_determinism(cap: str) -> None:
    # Branch recipe from ARCHITECTURE.md Section 29 example
    args = {
        "path": [[0.0, 0.0, 0.0], [0.01, 0.005, 0.04], [0.03, 0.01, 0.07]],
        "radii": [0.006, 0.004, 0.002],
        "segments": 12,
        "path_segments": 8,
        "cap": cap,
    }
    _assert_mesh_matches_bounds("tube", args)


def test_h2_tube_straight_uniform_radius_and_rejections() -> None:
    _assert_mesh_matches_bounds(
        "tube",
        {"path": [[0.0, 0.0, 0.0], [0.0, 0.0, 0.2]], "radius": 0.015, "segments": 16, "path_segments": 4, "cap": "round"},
    )

    # Fewer than 2 points -> E_PATH
    with pytest.raises(GeometryError) as e_short:
        build_mesh("tube", {"path": [[0.0, 0.0, 0.0]], "radius": 0.01})
    assert e_short.value.code == "E_PATH"

    # Repeated consecutive points -> E_PATH
    with pytest.raises(GeometryError) as e_dup:
        build_mesh("tube", {"path": [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.1, 0.0, 0.0]], "radius": 0.01})
    assert e_dup.value.code == "E_PATH"

    # Non-positive radius -> E_PATH
    with pytest.raises(GeometryError) as e_rad:
        build_mesh("tube", {"path": [[0.0, 0.0, 0.0], [0.1, 0.0, 0.0]], "radius": 0.0})
    assert e_rad.value.code == "E_PATH"

    # len(radii) != len(path) -> E_PATH
    with pytest.raises(GeometryError) as e_rlen:
        build_mesh("tube", {"path": [[0.0, 0.0, 0.0], [0.1, 0.0, 0.0]], "radii": [0.01, 0.02, 0.03]})
    assert e_rlen.value.code == "E_PATH"

    # Radius exceeding local bend radius -> E_PATH
    with pytest.raises(GeometryError) as e_bend:
        build_mesh(
            "tube",
            {
                "path": [[0.0, 0.0, 0.0], [0.05, 0.0, 0.05], [0.0, 0.0, 0.10]],
                "radius": 0.08,
                "segments": 12,
                "path_segments": 6,
            },
        )
    assert e_bend.value.code == "E_PATH"

    # > 64 points -> E_LIMIT
    too_many = [[float(i) * 0.01, 0.0, 0.0] for i in range(65)]
    with pytest.raises(GeometryError) as e_lim:
        build_mesh("tube", {"path": too_many, "radius": 0.002})
    assert e_lim.value.code == "E_LIMIT"


def test_h2_loft_leaf_twist_cw_and_rejections() -> None:
    # Leaf recipe from ARCHITECTURE.md Section 29 example
    leaf_args = {
        "sections": [
            {"z": 0.0, "profile": [[0.0, -0.002], [0.010, 0.0], [0.0, 0.030], [-0.010, 0.0]]},
            {"z": 0.003, "profile": [[0.0, -0.001], [0.006, 0.0], [0.0, 0.022], [-0.006, 0.0]]},
        ]
    }
    _assert_mesh_matches_bounds("loft", leaf_args, exact=True)
    _assert_mesh_matches_bounds("loft", leaf_args, {"rotate_deg": [20.0, 0.0, 35.0]}, exact=False)

    # Multi-section loft with twist_deg and CW-wound matching profiles
    twist_args = {
        "sections": [
            {"z": 0.0, "profile": [[-0.02, -0.01], [-0.02, 0.01], [0.02, 0.01], [0.02, -0.01]]},
            {"z": 0.04, "profile": [[-0.015, -0.015], [-0.015, 0.015], [0.015, 0.015], [0.015, -0.015]]},
            {"z": 0.08, "profile": [[-0.01, -0.005], [-0.01, 0.005], [0.01, 0.005], [0.01, -0.005]]},
        ],
        "twist_deg": 45.0,
    }
    _assert_mesh_matches_bounds("loft", twist_args)

    # Fewer than 2 sections -> E_PROFILE
    with pytest.raises(GeometryError) as e_few:
        build_mesh("loft", {"sections": [{"z": 0.0, "profile": [[0, 0], [1, 0], [0, 1]]}]})
    assert e_few.value.code == "E_PROFILE"

    # z[0] < 0 -> E_PROFILE
    with pytest.raises(GeometryError) as e_z0:
        build_mesh(
            "loft",
            {
                "sections": [
                    {"z": -0.01, "profile": [[0, 0], [1, 0], [0, 1]]},
                    {"z": 0.01, "profile": [[0, 0], [1, 0], [0, 1]]},
                ]
            },
        )
    assert e_z0.value.code == "E_PROFILE"

    # Non-increasing z -> E_PROFILE
    with pytest.raises(GeometryError) as e_zorder:
        build_mesh(
            "loft",
            {
                "sections": [
                    {"z": 0.02, "profile": [[0, 0], [1, 0], [0, 1]]},
                    {"z": 0.02, "profile": [[0, 0], [1, 0], [0, 1]]},
                ]
            },
        )
    assert e_zorder.value.code == "E_PROFILE"

    # Point count mismatch -> E_PROFILE
    with pytest.raises(GeometryError) as e_cnt:
        build_mesh(
            "loft",
            {
                "sections": [
                    {"z": 0.0, "profile": [[0, 0], [1, 0], [1, 1], [0, 1]]},
                    {"z": 0.1, "profile": [[0, 0], [1, 0], [0, 1]]},
                ]
            },
        )
    assert e_cnt.value.code == "E_PROFILE"

    # Winding mismatch -> E_PROFILE
    with pytest.raises(GeometryError) as e_wind:
        build_mesh(
            "loft",
            {
                "sections": [
                    {"z": 0.0, "profile": [[0, 0], [1, 0], [0, 1]]},
                    {"z": 0.1, "profile": [[0, 0], [0, 1], [1, 0]]},
                ]
            },
        )
    assert e_wind.value.code == "E_PROFILE"

    # Per-section fillet not supported -> E_SCHEMA
    with pytest.raises(GeometryError) as e_fil:
        build_mesh(
            "loft",
            {
                "sections": [
                    {"z": 0.0, "profile": [[0, 0], [1, 0], [0, 1]], "fillet": 0.05},
                    {"z": 0.1, "profile": [[0, 0], [1, 0], [0, 1]]},
                ]
            },
        )
    assert e_fil.value.code == "E_SCHEMA"

    # > 32 sections -> E_LIMIT
    many_secs = [{"z": float(i) * 0.01, "profile": [[0, 0], [1, 0], [0, 1]]} for i in range(33)]
    with pytest.raises(GeometryError) as e_sec_lim:
        build_mesh("loft", {"sections": many_secs})
    assert e_sec_lim.value.code == "E_LIMIT"


# ---------------------------------------------------------------------------
# Stage 1 & Blender Stage 2 integration tests
# ---------------------------------------------------------------------------


def test_h2_plant_model_stage1_compilation_and_errors(tmp_path: Path) -> None:
    model_path = tmp_path / "models" / "plant.model.yaml"
    model_path.parent.mkdir(parents=True, exist_ok=True)
    model_path.write_text(
        """
model: plant
model_version: 1.0.0
parts:
  pot:
    op: revolve
    profile: [[0, 0], [0.04, 0], [0.05, 0.06], [0, 0.06]]
    segments: 24
    material: clay
  branch:
    op: tube
    path: [[0, 0, 0.05], [0.01, 0.005, 0.09], [0.03, 0.01, 0.12]]
    radii: [0.006, 0.004, 0.002]
    segments: 12
    path_segments: 8
    cap: round
    material: {color: "#5C4033", roughness: 0.8}
  leaf:
    op: loft
    sections:
      - {z: 0.000, profile: [[0, -0.002], [0.010, 0], [0, 0.030], [-0.010, 0]]}
      - {z: 0.003, profile: [[0, -0.001], [0.006, 0], [0, 0.022], [-0.006, 0]]}
    rotate_deg: [20, 0, 35]
    offset: [0.03, 0.01]
    elevation: 0.12
    material: {color: "#2E7D32", roughness: 0.5}
""",
        encoding="utf-8",
    )

    scene_path = tmp_path / "plant_scene.yaml"
    scene_path.write_text(
        """
import: [models/plant.model.yaml]
video: {length: 1s, fps: 24, size: 320x240, quality: low}
objects:
  p: {use: plant, position: center}
output: out.mp4
""",
        encoding="utf-8",
    )
    compiled = compile_file(scene_path, project_root=tmp_path)
    nodes = {n.id: n for n in compiled.ir.objects}
    assert nodes["p.branch"].geometry.kernel_version == KERNEL_VERSION == "0.2.0"
    assert nodes["p.leaf"].geometry.op == "loft"
    assert cli_main(["check", str(scene_path), "--verify-geometry"]) == 0

    # Stage 1 E_PATH rejection
    bad_model = tmp_path / "models" / "bad_tube.model.yaml"
    bad_model.write_text(
        "model: bad_tube\nmodel_version: 1.0.0\nparts:\n"
        "  t: {op: tube, path: [[0, 0, 0], [0.1, 0, 0]], radii: [0.01]}\n",
        encoding="utf-8",
    )
    bad_scene = tmp_path / "bad_tube.yaml"
    bad_scene.write_text(
        "import: [models/bad_tube.model.yaml]\n"
        "video: {length: 1s, fps: 24, size: 320x240, quality: low}\n"
        "objects: {o: {use: bad_tube}}\n"
        "output: out.mp4\n",
        encoding="utf-8",
    )
    with pytest.raises(Stage1Error) as e_path:
        compile_file(bad_scene, project_root=tmp_path)
    assert e_path.value.items[0].code == "E_PATH"


@requires_blender
def test_h2_plant_renders_and_kernel_version_check(tmp_path: Path) -> None:
    model_path = tmp_path / "models" / "branch_leaf.model.yaml"
    model_path.parent.mkdir(parents=True, exist_ok=True)
    model_path.write_text(
        """
model: branch_leaf
model_version: 1.0.0
parts:
  branch:
    op: tube
    path: [[0, 0, 0], [0.01, 0.005, 0.04], [0.03, 0.01, 0.07]]
    radii: [0.006, 0.004, 0.002]
    segments: 12
    path_segments: 8
    cap: round
    material: {color: "#5C4033", roughness: 0.8}
  leaf:
    op: loft
    sections:
      - {z: 0.000, profile: [[0, -0.002], [0.010, 0], [0, 0.030], [-0.010, 0]]}
      - {z: 0.003, profile: [[0, -0.001], [0.006, 0], [0, 0.022], [-0.006, 0]]}
    rotate_deg: [20, 0, 35]
    offset: [0.03, 0.01]
    elevation: 0.07
    material: {color: "#2E7D32", roughness: 0.5}
""",
        encoding="utf-8",
    )
    scene_path = tmp_path / "scene.yaml"
    scene_path.write_text(
        """
import: [models/branch_leaf.model.yaml]
video: {length: 1s, fps: 24, size: 160x120, quality: low, seed: 1}
objects:
  plant: {use: branch_leaf, position: center}
camera: {view: three_quarter, shot: close, look_at: plant}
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
    assert rc == 0, f"H2 Blender preview failed: {err}"
    assert len(sorted((tmp_path / "render").rglob("frame_000000.png"))) == 1

    # Kernel version compatibility check: future 0.3.0 IR rejected loudly with X_MESH_FAILED
    bad_ir = json.loads(compiled.ir_json)
    for obj in bad_ir["objects"]:
        if obj["geometry"]["kind"] == "mesh_recipe":
            obj["geometry"]["kernel_version"] = "0.3.0"
            break
    rc_bad, err_bad, _, _ = run_blender_executor(
        json.dumps(bad_ir, sort_keys=True),
        mode="preview",
        out_dir=tmp_path / "bad_render",
        project_root=tmp_path,
        frames="0-0",
    )
    assert rc_bad != 0
    assert err_bad is not None and err_bad["code"] == "X_MESH_FAILED"
