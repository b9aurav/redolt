"""H1 tests: orient, roll_deg, rotate_deg, blind pockets, convex cap_bevel, and extrude taper (Section 29.4 & 29.11)."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from engine_core.cli import main as cli_main
from engine_core.compile import compile_file
from engine_core.errors import Stage1Error
from engine_core.executor import run_blender_executor
from engine_geometry import (
    GeometryError,
    build_mesh,
    compute_bounds,
    estimate_triangles,
    verify_mesh,
)
from test_m1_executor import requires_blender

_ALL_ORIENTS = ("+z", "-z", "+x", "-x", "+y", "-y")
_ALL_ROLLS = (0, 90, 180, 270)


def _ref_orient_vec(v: tuple[float, float, float], orient: str, roll_deg: int) -> tuple[float, float, float]:
    x, y, z = v
    if roll_deg == 90:
        x, y = -y, x
    elif roll_deg == 180:
        x, y = -x, -y
    elif roll_deg == 270:
        x, y = y, -x
    mapping = {
        "+z": (x, y, z),
        "-z": (x, -y, -z),
        "+x": (z, y, -x),
        "-x": (-z, y, x),
        "+y": (x, z, -y),
        "-y": (x, -z, y),
    }
    return mapping[orient]


def _mesh_actual_bounds(verts) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    return (
        (min(v[0] for v in verts), min(v[1] for v in verts), min(v[2] for v in verts)),
        (max(v[0] for v in verts), max(v[1] for v in verts), max(v[2] for v in verts)),
    )


# ---------------------------------------------------------------------------
# Kernel H1 tests: orient, rotate_deg, modifier order
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("orient", _ALL_ORIENTS)
@pytest.mark.parametrize("roll_deg", _ALL_ROLLS)
def test_h1_orient_all_six_directions_and_four_rolls_exact(orient: str, roll_deg: int) -> None:
    # Asymmetric L-shaped extrude so every direction/roll produces distinct vertex coordinates
    args = {
        "profile": [[0.0, 0.0], [0.2, 0.0], [0.2, 0.05], [0.08, 0.05], [0.08, 0.15], [0.0, 0.15]],
        "depth": 0.12,
    }
    base = build_mesh("extrude", args)
    oriented = build_mesh("extrude", args, {"orient": {"dir": orient, "roll_deg": roll_deg}})
    verify_mesh(oriented)

    assert len(oriented.vertices) == len(base.vertices)
    for v_base, v_out in zip(base.vertices, oriented.vertices):
        exp = _ref_orient_vec(v_base, orient, roll_deg)
        assert v_out == pytest.approx(exp, abs=1e-7)

    bounds = compute_bounds("extrude", args, {"orient": {"dir": orient, "roll_deg": roll_deg}})
    bmin, bmax = _mesh_actual_bounds(oriented.vertices)
    assert bounds.min == pytest.approx(bmin, abs=1e-6)
    assert bounds.max == pytest.approx(bmax, abs=1e-6)


def test_h1_orient_rotate_deg_mirror_array_order_and_validation() -> None:
    args = {"size": [0.1, 0.06, 0.2], "radius": 0.005, "fillet_segments": 3}
    mods = {
        "orient": "-y",
        "rotate_deg": [15.0, -10.0, 25.0],
        "mirror": {"axis": "x", "merge": False},
        "array": {"count": 2, "offset": [0.3, 0.0, 0.0], "rotate_deg": [0.0, 0.0, 0.0]},
    }
    mesh = build_mesh("rounded_box", args, mods)
    verify_mesh(mesh)
    assert len(mesh.faces) == estimate_triangles("rounded_box", args, mods)

    bounds = compute_bounds("rounded_box", args, mods)
    bmin, bmax = _mesh_actual_bounds(mesh.vertices)
    # Conservative rotated AABB must enclose all actual vertices
    for i in range(3):
        assert bounds.min[i] <= bmin[i] + 1e-6
        assert bounds.max[i] >= bmax[i] - 1e-6

    with pytest.raises(GeometryError) as exc_dir:
        build_mesh("rounded_box", args, {"orient": "+w"})
    assert exc_dir.value.code == "E_ORIENT"

    with pytest.raises(GeometryError) as exc_roll:
        build_mesh("rounded_box", args, {"orient": {"dir": "+x", "roll_deg": 45}})
    assert exc_roll.value.code == "E_ORIENT"


# ---------------------------------------------------------------------------
# Kernel H1 tests: pockets, convex cap_bevel, scale_end
# ---------------------------------------------------------------------------


def test_h1_extrude_pockets_top_bottom_fillet_and_holes() -> None:
    args = {
        "profile": [[-0.04, -0.03], [0.04, -0.03], [0.04, 0.03], [-0.04, 0.03]],
        "depth": 0.02,
        "fillet": 0.004,
        "fillet_segments": 4,
        "holes": [[[-0.03, -0.02], [-0.022, -0.02], [-0.022, -0.012], [-0.03, -0.012]]],
        "pockets": [
            {
                "profile": [[-0.012, -0.012], [0.012, -0.012], [0.012, 0.012], [-0.012, 0.012]],
                "depth": 0.008,
                "fillet": 0.002,
                "fillet_segments": 4,
                "side": "top",
            },
            {
                "profile": [[-0.010, -0.010], [0.010, -0.010], [0.010, 0.010], [-0.010, 0.010]],
                "depth": 0.008,
                "side": "bottom",
            },
            {
                "profile": [[0.018, -0.010], [0.032, -0.010], [0.032, 0.010], [0.018, 0.010]],
                "depth": 0.015,
                "side": "top",
            },
        ],
    }
    mesh = build_mesh("extrude", args)
    verify_mesh(mesh)
    assert len(mesh.faces) == estimate_triangles("extrude", args)
    bounds = compute_bounds("extrude", args)
    bmin, bmax = _mesh_actual_bounds(mesh.vertices)
    assert bounds.min == pytest.approx(bmin, abs=1e-6)
    assert bounds.max == pytest.approx(bmax, abs=1e-6)


def test_h1_extrude_pocket_error_cases() -> None:
    base_profile = [[-0.04, -0.03], [0.04, -0.03], [0.04, 0.03], [-0.04, 0.03]]

    # Depth >= extrude_depth - 0.0001 -> E_POCKET
    with pytest.raises(GeometryError) as e_deep:
        build_mesh(
            "extrude",
            {
                "profile": base_profile,
                "depth": 0.01,
                "pockets": [{"profile": [[-0.01, -0.01], [0.01, -0.01], [0.01, 0.01], [-0.01, 0.01]], "depth": 0.00995}],
            },
        )
    assert e_deep.value.code == "E_POCKET"

    # Overlapping opposite-side pockets exceeding depth - 0.0001 -> E_POCKET
    with pytest.raises(GeometryError) as e_opp:
        build_mesh(
            "extrude",
            {
                "profile": base_profile,
                "depth": 0.01,
                "pockets": [
                    {
                        "profile": [[-0.01, -0.01], [0.01, -0.01], [0.01, 0.01], [-0.01, 0.01]],
                        "depth": 0.006,
                        "side": "top",
                    },
                    {
                        "profile": [[-0.008, -0.008], [0.008, -0.008], [0.008, 0.008], [-0.008, 0.008]],
                        "depth": 0.004,
                        "side": "bottom",
                    },
                ],
            },
        )
    assert e_opp.value.code == "E_POCKET"

    # Overlapping same-side pockets -> E_POCKET
    with pytest.raises(GeometryError) as e_same:
        build_mesh(
            "extrude",
            {
                "profile": base_profile,
                "depth": 0.02,
                "pockets": [
                    {"profile": [[-0.02, -0.01], [0.01, -0.01], [0.01, 0.01], [-0.02, 0.01]], "depth": 0.005},
                    {"profile": [[0.0, -0.01], [0.02, -0.01], [0.02, 0.01], [0.0, 0.01]], "depth": 0.005},
                ],
            },
        )
    assert e_same.value.code == "E_POCKET"

    # Pocket outside cap_bevel inset -> E_POCKET
    with pytest.raises(GeometryError) as e_inset:
        build_mesh(
            "extrude",
            {
                "profile": base_profile,
                "depth": 0.02,
                "cap_bevel": {"width": 0.004, "segments": 2},
                "pockets": [{"profile": [[-0.038, -0.01], [0.01, -0.01], [0.01, 0.01], [-0.038, 0.01]], "depth": 0.005}],
            },
        )
    assert e_inset.value.code == "E_POCKET"


def test_h1_cap_bevel_visor_golden_and_validation() -> None:
    # Exact visor recipe from ARCHITECTURE.md Section 29 example
    args = {
        "profile": [[-0.018, -0.008], [0.018, -0.008], [0.018, 0.008], [-0.018, 0.008]],
        "depth": 0.004,
        "fillet": 0.006,
        "fillet_segments": 6,
        "cap_bevel": {"width": 0.0008, "segments": 3},
        "pockets": [
            {
                "profile": [[-0.015, -0.005], [0.015, -0.005], [0.015, 0.005], [-0.015, 0.005]],
                "depth": 0.001,
                "fillet": 0.004,
                "fillet_segments": 6,
            }
        ],
    }
    mesh = build_mesh("extrude", args, {"orient": "-y"})
    verify_mesh(mesh)
    assert len(mesh.faces) == estimate_triangles("extrude", args, {"orient": "-y"})

    # Boundary case: cap_bevel.width == depth / 2 (zero vertical mid-wall; rings must merge cleanly)
    half_depth_args = {
        "profile": [[-0.02, -0.02], [0.02, -0.02], [0.02, 0.02], [-0.02, 0.02]],
        "depth": 0.004,
        "cap_bevel": {"width": 0.002, "segments": 2},
    }
    hd_mesh = build_mesh("extrude", half_depth_args)
    verify_mesh(hd_mesh)
    assert len(hd_mesh.faces) == estimate_triangles("extrude", half_depth_args)

    # Concave outline rejected with E_PROFILE
    with pytest.raises(GeometryError) as e_concave:
        build_mesh(
            "extrude",
            {
                "profile": [[0.0, 0.0], [0.04, 0.0], [0.04, 0.02], [0.02, 0.02], [0.02, 0.04], [0.0, 0.04]],
                "depth": 0.01,
                "cap_bevel": {"width": 0.001, "segments": 2},
            },
        )
    assert e_concave.value.code == "E_PROFILE"

    # width > half depth -> E_PROFILE
    with pytest.raises(GeometryError) as e_wdepth:
        build_mesh(
            "extrude",
            {
                "profile": [[-0.02, -0.02], [0.02, -0.02], [0.02, 0.02], [-0.02, 0.02]],
                "depth": 0.004,
                "cap_bevel": {"width": 0.0025, "segments": 2},
            },
        )
    assert e_wdepth.value.code == "E_PROFILE"


def test_h1_extrude_taper_scale_end_and_conflicts() -> None:
    args = {
        "profile": [[0.0, 0.0], [0.04, 0.0], [0.04, 0.02], [0.0, 0.02]],
        "depth": 0.05,
        "scale_end": [0.5, 0.75],
    }
    mesh = build_mesh("extrude", args)
    verify_mesh(mesh)
    assert len(mesh.faces) == estimate_triangles("extrude", args)

    # Top vertices (z == 0.05) should be scaled about centroid (0.02, 0.01) to x in [0.01, 0.03], y in [0.0025, 0.0175]
    top_verts = [v for v in mesh.vertices if math.isclose(v[2], 0.05, abs_tol=1e-6)]
    assert min(v[0] for v in top_verts) == pytest.approx(0.01, abs=1e-6)
    assert max(v[0] for v in top_verts) == pytest.approx(0.03, abs=1e-6)
    assert min(v[1] for v in top_verts) == pytest.approx(0.0025, abs=1e-6)
    assert max(v[1] for v in top_verts) == pytest.approx(0.0175, abs=1e-6)

    with pytest.raises(GeometryError) as e_hole:
        build_mesh(
            "extrude",
            {
                "profile": [[-0.04, -0.04], [0.04, -0.04], [0.04, 0.04], [-0.04, 0.04]],
                "depth": 0.02,
                "holes": [[[-0.01, -0.01], [0.01, -0.01], [0.01, 0.01], [-0.01, 0.01]]],
                "scale_end": 0.8,
            },
        )
    assert e_hole.value.code == "E_PROFILE"


# ---------------------------------------------------------------------------
# Stage 1 & Blender Stage 2 integration tests
# ---------------------------------------------------------------------------


def test_h1_model_file_stage1_compilation_and_errors(tmp_path: Path) -> None:
    model_path = tmp_path / "models" / "visor_unit.model.yaml"
    model_path.parent.mkdir(parents=True, exist_ok=True)
    model_path.write_text(
        """
model: visor_unit
model_version: 1.0.0
parts:
  visor:
    op: extrude
    profile: [[-0.018, -0.008], [0.018, -0.008], [0.018, 0.008], [-0.018, 0.008]]
    depth: 0.004
    fillet: 0.006
    cap_bevel: {width: 0.0008, segments: 3}
    orient: -y
    pockets:
      - {profile: [[-0.015, -0.005], [0.015, -0.005], [0.015, 0.005], [-0.015, 0.005]], depth: 0.001, fillet: 0.004}
    material: painted_metal
  fin:
    op: extrude
    profile: [[-0.005, -0.005], [0.005, -0.005], [0.005, 0.005], [-0.005, 0.005]]
    depth: 0.02
    scale_end: 0.4
    rotate_deg: [15, 0, 30]
    elevation: 0.01
    material: brushed_titanium
""",
        encoding="utf-8",
    )

    scene_path = tmp_path / "visor_scene.yaml"
    scene_path.write_text(
        """
import: [models/visor_unit.model.yaml]
video: {length: 1s, fps: 24, size: 320x240, quality: low}
objects:
  bot: {use: visor_unit, position: center}
output: out.mp4
""",
        encoding="utf-8",
    )
    compiled = compile_file(scene_path, project_root=tmp_path)
    nodes = {n.id: n for n in compiled.ir.objects}
    assert nodes["bot.visor"].geometry.modifiers.orient == "-y"
    assert nodes["bot.fin"].geometry.modifiers.rotate_deg == (15.0, 0.0, 30.0)
    assert cli_main(["check", str(scene_path), "--verify-geometry"]) == 0

    # Negative Stage 1 errors: E_ORIENT & E_POCKET
    bad_orient = tmp_path / "models" / "bad_orient.model.yaml"
    bad_orient.write_text(
        "model: bad_orient\nmodel_version: 1.0.0\nparts:\n"
        "  p: {op: rounded_box, size: [0.1, 0.1, 0.1], radius: 0.01, orient: up}\n",
        encoding="utf-8",
    )
    bad_scene = tmp_path / "bad_orient.yaml"
    bad_scene.write_text(
        "import: [models/bad_orient.model.yaml]\n"
        "video: {length: 1s, fps: 24, size: 320x240, quality: low}\n"
        "objects: {o: {use: bad_orient}}\n"
        "output: out.mp4\n",
        encoding="utf-8",
    )
    with pytest.raises(Stage1Error) as e_or:
        compile_file(bad_scene, project_root=tmp_path)
    assert e_or.value.items[0].code == "E_ORIENT"

    bad_pocket = tmp_path / "models" / "bad_pocket.model.yaml"
    bad_pocket.write_text(
        "model: bad_pocket\nmodel_version: 1.0.0\nparts:\n"
        "  p:\n"
        "    op: extrude\n"
        "    profile: [[-0.02, -0.02], [0.02, -0.02], [0.02, 0.02], [-0.02, 0.02]]\n"
        "    depth: 0.01\n"
        "    pockets:\n"
        "      - {profile: [[-0.01, -0.01], [0.01, -0.01], [0.01, 0.01], [-0.01, 0.01]], depth: 0.01}\n",
        encoding="utf-8",
    )
    bad_pocket_scene = tmp_path / "bad_pocket.yaml"
    bad_pocket_scene.write_text(
        "import: [models/bad_pocket.model.yaml]\n"
        "video: {length: 1s, fps: 24, size: 320x240, quality: low}\n"
        "objects: {o: {use: bad_pocket}}\n"
        "output: out.mp4\n",
        encoding="utf-8",
    )
    with pytest.raises(Stage1Error) as e_pk:
        compile_file(bad_pocket_scene, project_root=tmp_path)
    assert e_pk.value.items[0].code == "E_POCKET"


@requires_blender
def test_h1_visor_renders_in_blender(tmp_path: Path) -> None:
    model_path = tmp_path / "models" / "visor_render.model.yaml"
    model_path.parent.mkdir(parents=True, exist_ok=True)
    model_path.write_text(
        """
model: visor_render
model_version: 1.0.0
parts:
  visor:
    op: extrude
    profile: [[-0.018, -0.008], [0.018, -0.008], [0.018, 0.008], [-0.018, 0.008]]
    depth: 0.004
    fillet: 0.006
    cap_bevel: {width: 0.0008, segments: 3}
    orient: -y
    pockets:
      - {profile: [[-0.015, -0.005], [0.015, -0.005], [0.015, 0.005], [-0.015, 0.005]], depth: 0.001, fillet: 0.004}
    material: painted_metal
""",
        encoding="utf-8",
    )
    scene_path = tmp_path / "scene.yaml"
    scene_path.write_text(
        """
import: [models/visor_render.model.yaml]
video: {length: 1s, fps: 24, size: 160x120, quality: low, seed: 1}
objects:
  bot: {use: visor_render, position: center}
camera: {view: three_quarter, shot: close, look_at: bot}
scene: {light: studio}
output: out.mp4
""",
        encoding="utf-8",
    )
    compiled = compile_file(scene_path, project_root=tmp_path)
    ir_dict = json.loads(compiled.ir_json)
    ir_dict["output"]["preview"]["samples"] = 4
    out_dir = tmp_path / "render"
    rc, err, _, _ = run_blender_executor(
        json.dumps(ir_dict, sort_keys=True),
        mode="preview",
        out_dir=out_dir,
        project_root=tmp_path,
        frames="0-0",
    )
    assert rc == 0, f"Visor Blender preview failed: {err}"
    assert len(sorted(out_dir.rglob("frame_000000.png"))) == 1
