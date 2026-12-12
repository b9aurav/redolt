"""M5 tests: bend deformation, primitive segment raising, pre_subdivide, and W_RIGID_ON_DEFORM."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from engine_core.cli import main as cli_main
from engine_core.compile import compile_file, compile_text
from engine_core.data import deg_to_rad
from engine_core.errors import SourceLocation, Stage1Error
from engine_core.layout import compute_pre_subdivide
from test_m0_ir_schema import SECTION_6_EXAMPLE_IR
from test_m1_executor import BLENDER_SRC, _run_blender_expr, requires_blender

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLES_DIR = REPO_ROOT / "examples"


# ---------------------------------------------------------------------------
# Stage 1 bend, density checks, and W_RIGID_ON_DEFORM
# ---------------------------------------------------------------------------


def test_stem_bend_example_compiles() -> None:
    compiled = compile_file(EXAMPLES_DIR / "stem_bend.yaml", project_root=EXAMPLES_DIR)
    nodes = {n.id: n for n in compiled.ir.objects}
    stem = nodes["plant.stem"]

    assert stem.geometry.kind == "primitive"
    assert stem.geometry.segments >= 16
    assert stem.deform.bend is not None
    assert stem.deform.bend.axis == "X"
    assert stem.deform.bend.angle == 0.0
    assert stem.deform.bend.pivot == (0.0, 0.0, 0.0)

    assert len(compiled.ir.tracks) == 1
    trk = compiled.ir.tracks[0]
    assert trk.target.object == "plant.stem"
    assert trk.target.channel == "deform.bend.angle"
    assert [k.frame for k in trk.keys] == [0, 36]
    assert [k.value for k in trk.keys] == pytest.approx([0.0, deg_to_rad(60.0)], abs=1e-6)


@pytest.mark.parametrize(
    ("shape", "input_segs", "expected_min_segs"),
    [
        ("box", 2, 16),
        ("cylinder", 4, 16),
        ("cone", 6, 16),
        ("sphere", 8, 32),
        ("box", 24, 24),
    ],
)
def test_primitive_segments_raised_for_bend(shape: str, input_segs: int, expected_min_segs: int) -> None:
    cfg = f"""
video: {{length: 2s, fps: 24, size: 640x480, quality: low}}
objects:
  obj:
    parts:
      part_a: {{shape: {shape}, size: [0.5, 0.5, 1.0], segments: {input_segs}}}
    controls:
      b: {{part: part_a, type: bend, axis: x}}
    states:
      s0: {{b: 0}}
      s1: {{b: 45}}
story:
  - {{object: obj, from: s0, to: s1, time: 0-1s}}
output: out.mp4
"""
    out = compile_text(cfg)
    nodes = {n.id: n for n in out.ir.objects}
    assert nodes["obj.part_a"].geometry.segments == expected_min_segs


def test_pre_subdivide_levels_and_low_density_error() -> None:
    src = SourceLocation("asset.yaml", 10, 5, "objects.car.parts.body")
    assert compute_pre_subdivide(16, src) is None
    assert compute_pre_subdivide(24, src) is None
    assert compute_pre_subdivide(15, src) == {"levels": 1, "mode": "SIMPLE"}
    assert compute_pre_subdivide(8, src) == {"levels": 1, "mode": "SIMPLE"}
    assert compute_pre_subdivide(4, src) == {"levels": 2, "mode": "SIMPLE"}
    assert compute_pre_subdivide(2, src) == {"levels": 3, "mode": "SIMPLE"}
    assert compute_pre_subdivide(1, src) == {"levels": 4, "mode": "SIMPLE"}

    with pytest.raises(Stage1Error) as exc_info:
        compute_pre_subdivide(0, src)
    assert exc_info.value.items[0].code == "E_DENSITY_LOW"
    assert exc_info.value.items[0].src == src


def test_rigid_on_deform_warning_and_conflicting_bend_axes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = """
video: {length: 2s, fps: 24, size: 640x480, quality: low}
objects:
  plant:
    parts:
      stem: {shape: cylinder, size: [0.1, 0.1, 1.0]}
      leaf: {shape: box, size: [0.3, 0.1, 0.05], attach_to: stem.top}
    controls:
      sway: {part: stem, type: bend, axis: x}
    states:
      s0: {sway: 0}
      s1: {sway: 45}
story:
  - {object: plant, from: s0, to: s1, time: 0-1s}
output: out.mp4
"""
    compiled = compile_text(cfg)
    assert len(compiled.warnings) == 1
    assert compiled.warnings[0].code == "W_RIGID_ON_DEFORM"
    assert "plant.leaf" in compiled.warnings[0].message

    cfg_path = tmp_path / "warn.yaml"
    cfg_path.write_text(cfg, encoding="utf-8")
    rc = cli_main(["check", str(cfg_path)])
    assert rc == 0
    captured = capsys.readouterr()
    assert "W_RIGID_ON_DEFORM" in captured.err

    # Conflicting bend axes on same part -> E_SCHEMA
    bad_axes = """
video: {length: 2s, fps: 24, size: 640x480, quality: low}
objects:
  plant:
    parts: {stem: {shape: cylinder, size: [0.1, 0.1, 1.0]}}
    controls:
      bx: {part: stem, type: bend, axis: x}
      by: {part: stem, type: bend, axis: y}
output: out.mp4
"""
    with pytest.raises(Stage1Error) as exc_ax:
        compile_text(bad_axes)
    assert exc_ax.value.items[0].code == "E_SCHEMA"


# ---------------------------------------------------------------------------
# Headless Blender M5 executor tests: bend Empty, SimpleDeform, pre_subdivide
# ---------------------------------------------------------------------------


@requires_blender
def test_blender_stem_bend_and_pre_subdivide(tmp_path: Path) -> None:
    compiled = compile_file(EXAMPLES_DIR / "stem_bend.yaml", project_root=EXAMPLES_DIR)
    ir_path = tmp_path / "stem_bend.ir.json"
    ir_path.write_text(compiled.ir_json, encoding="utf-8")

    # Build a synthetic IR node with pre_subdivide + bend to verify SUBSURF -> SIMPLE_DEFORM order
    sub_ir = copy.deepcopy(SECTION_6_EXAMPLE_IR)
    sub_ir["tracks"] = [
        {
            "id": "t1",
            "src": {"file": "t.yaml", "line": 1, "column": 1, "yaml_path": "story[0]"},
            "target": {"object": "beam", "channel": "deform.bend.angle"},
            "keys": [
                {"frame": 0, "value": 0.0, "easing": "linear"},
                {"frame": 10, "value": deg_to_rad(45.0), "easing": "linear"},
            ],
        }
    ]
    sub_ir["objects"] = [
        {
            "id": "beam",
            "src": {"file": "t.yaml", "line": 1, "column": 1, "yaml_path": "objects.beam"},
            "parent": None,
            "attach": None,
            "pivot": None,
            "pre_subdivide": {"levels": 2, "mode": "SIMPLE"},
            "geometry": {"kind": "primitive", "shape": "box", "size": [0.2, 0.2, 2.0], "segments": 4},
            "material": {"color": [0.5, 0.5, 0.5, 1.0], "roughness": 0.5, "metallic": 0.0},
            "deform": {"bend": {"axis": "X", "angle": 0.0, "pivot": [0.0, 0.0, 0.0]}},
            "transform": {
                "location": [0.0, 0.0, 1.0],
                "rotation_euler": [0.0, 0.0, 0.0],
                "rotation_order": "XYZ",
                "scale": [1.0, 1.0, 1.0],
            },
        }
    ]
    sub_ir_path = tmp_path / "sub_bend.ir.json"
    sub_ir_path.write_text(json.dumps(sub_ir), encoding="utf-8")

    probe_code = f"""
import json, sys
sys.path.insert(0, {str(BLENDER_SRC)!r})
import bpy
from engine_blender.build.scene_setup import build_scene_from_ir

with open({str(ir_path)!r}, "r", encoding="utf-8") as f:
    ir = json.load(f)
built = build_scene_from_ir(ir)
scene = built["scene"]
stem = built["objects"]["plant.stem"]
origin = built["bend_origins"]["plant.stem"]
mod = stem.modifiers["engine_bend"]

scene.frame_set(1)
bpy.context.view_layer.update()
deps = bpy.context.evaluated_depsgraph_get()
ev0 = stem.evaluated_get(deps).to_mesh()
y_range_0 = [min(v.co.y for v in ev0.vertices), max(v.co.y for v in ev0.vertices)]
z_rows_0 = len({{round(v.co.z, 4) for v in stem.data.vertices}})

scene.frame_set(37)  # IR frame 36
bpy.context.view_layer.update()
deps = bpy.context.evaluated_depsgraph_get()
ev36 = stem.evaluated_get(deps).to_mesh()
y_range_36 = [min(v.co.y for v in ev36.vertices), max(v.co.y for v in ev36.vertices)]
angle_36 = mod.angle

stem_result = {{
    "origin_name": origin.name,
    "origin_parent": origin.parent.name if origin.parent else None,
    "mod_method": mod.deform_method,
    "mod_axis": mod.deform_axis,
    "mod_origin": mod.origin.name if mod.origin else None,
    "z_rows_0": z_rows_0,
    "y_range_0": y_range_0,
    "y_range_36": y_range_36,
    "angle_36": angle_36,
}}

# Check pre_subdivide + bend modifier order and vertex row increase
with open({str(sub_ir_path)!r}, "r", encoding="utf-8") as f:
    sub_ir = json.load(f)
built_sub = build_scene_from_ir(sub_ir)
beam = built_sub["objects"]["beam"]
mod_types = [m.type for m in beam.modifiers]
sub_mod = beam.modifiers["engine_pre_subdivide"]
raw_z_rows = len({{round(v.co.z, 4) for v in beam.data.vertices}})
built_sub["scene"].frame_set(1)
bpy.context.view_layer.update()
ev_sub = beam.evaluated_get(bpy.context.evaluated_depsgraph_get()).to_mesh()
eval_z_rows = len({{round(v.co.z, 4) for v in ev_sub.vertices}})

stem_result.update({{
    "mod_types": mod_types,
    "sub_type": sub_mod.subdivision_type,
    "sub_levels": sub_mod.levels,
    "raw_z_rows": raw_z_rows,
    "eval_z_rows": eval_z_rows,
}})
print("M5_JSON=" + json.dumps(stem_result))
"""
    res = _run_blender_expr(probe_code)
    assert res.returncode == 0, res.stderr + "\n" + res.stdout
    marker = [ln for ln in res.stdout.splitlines() if ln.startswith("M5_JSON=")]
    assert len(marker) == 1, res.stderr + "\n" + res.stdout
    data = json.loads(marker[0][len("M5_JSON=") :])

    assert data["origin_name"] == "plant.stem.bend_origin"
    assert data["origin_parent"] == "plant.stem"
    assert data["mod_method"] == "BEND"
    assert data["mod_axis"] == "X"
    assert data["mod_origin"] == "plant.stem.bend_origin"
    assert data["z_rows_0"] >= 16
    assert data["y_range_0"] == pytest.approx([-0.06, 0.06], abs=1e-4)
    # At 60 degrees bend, stem bows noticeably in +Y beyond its 0.06 radius
    assert data["y_range_36"][1] > 0.25
    assert data["angle_36"] == pytest.approx(deg_to_rad(60.0), abs=1e-5)

    assert data["mod_types"] == ["SUBSURF", "SIMPLE_DEFORM"]
    assert data["sub_type"] == "SIMPLE"
    assert data["sub_levels"] == 2
    assert data["raw_z_rows"] == 5
    assert data["eval_z_rows"] == 17  # 4 segments * 2^2 = 16 subdivisions -> 17 rows
