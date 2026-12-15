"""H5 tests: Stage 1 `cut` compilation + Stage 2 Blender exact boolean, caching, and X_BOOLEAN_FAILED."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from engine_core.compile import compile_file
from engine_core.errors import Stage1Error
from engine_core.executor import run_blender_executor
from engine_core.models import ModelError, compile_model_instance, validate_model_spec, verify_model_geometry
from test_m1_executor import BLENDER_SRC, _run_blender_expr, requires_blender


def _write_model_and_scene(
    tmp_path: Path,
    model_yaml: str,
    model_name: str = "widget",
) -> Path:
    models_dir = tmp_path / "models"
    models_dir.mkdir(parents=True, exist_ok=True)
    (models_dir / f"{model_name}.model.yaml").write_text(model_yaml, encoding="utf-8")
    scene_path = tmp_path / "scene.yaml"
    scene_path.write_text(
        f"""
output: out.mp4
video: {{length: 1s, fps: 24, size: 320x240, quality: low}}
objects:
  item:
    use: {model_name}
""",
        encoding="utf-8",
    )
    return scene_path


# ---------------------------------------------------------------------------
# Stage 1 H5 tests
# ---------------------------------------------------------------------------


def test_h5_stage1_top_level_and_part_level_cut_compilation(tmp_path: Path) -> None:
    top_cut_yaml = """
model: block_top
model_version: 1.0.0
parts:
  body:
    op: rounded_box
    size: [0.10, 0.08, 0.04]
    radius: 0.002
    segments: 4
    material: {color: "#aaaaaa"}
  slot_a:
    op: rounded_box
    size: [0.02, 0.02, 0.06]
    radius: 0.001
    segments: 3
  slot_b:
    op: cylinder
    radius: 0.008
    height: 0.06
    segments: 12
    offset: [0.025, 0.0]
cut: {from: body, with: [slot_a, slot_b]}
"""
    scene_top = _write_model_and_scene(tmp_path / "top", top_cut_yaml, "block_top")
    out_top = compile_file(scene_top, project_root=tmp_path / "top")
    ir_top = json.loads(out_top.ir_json)
    assert "boolean" in ir_top["features"]

    obj_ids = [o["id"] for o in ir_top["objects"]]
    assert "item.body" in obj_ids
    # Cutter parts are not rendered
    assert "item.slot_a" not in obj_ids
    assert "item.slot_b" not in obj_ids

    body_node = next(o for o in ir_top["objects"] if o["id"] == "item.body")
    assert body_node["geometry"]["kind"] == "boolean"
    assert body_node["geometry"]["op"] == "difference"
    assert body_node["geometry"]["source"]["op"] == "rounded_box"
    assert len(body_node["geometry"]["cutters"]) == 2
    assert body_node["material"]["color"] == pytest.approx([0.401978, 0.401978, 0.401978, 1.0], abs=1e-4)

    part_cut_yaml = """
model: block_part
model_version: 1.0.0
parts:
  raw_body:
    op: rounded_box
    size: [0.10, 0.08, 0.04]
    radius: 0.002
    segments: 4
    material: {color: "#336699"}
  hole:
    op: cylinder
    radius: 0.01
    height: 0.06
    segments: 12
    offset: [0.01, -0.01]
  body:
    cut: {from: raw_body, with: [hole]}
"""
    scene_part = _write_model_and_scene(tmp_path / "part", part_cut_yaml, "block_part")
    out_part = compile_file(scene_part, project_root=tmp_path / "part")
    ir_part = json.loads(out_part.ir_json)
    assert "boolean" in ir_part["features"]
    part_ids = [o["id"] for o in ir_part["objects"]]
    assert "item.body" in part_ids
    assert "item.raw_body" not in part_ids
    assert "item.hole" not in part_ids

    cut_node = next(o for o in ir_part["objects"] if o["id"] == "item.body")
    assert cut_node["geometry"]["kind"] == "boolean"
    assert cut_node["geometry"]["cutters"][0]["offset"] == [0.01, -0.01]


def test_h5_stage1_cut_validation_errors(tmp_path: Path) -> None:
    bad_unknown_from = {
        "model": "bad1",
        "model_version": "1.0.0",
        "parts": {"c": {"op": "rounded_box", "size": [0.1, 0.1, 0.1]}},
        "cut": {"from": "missing", "with": ["c"]},
    }
    with pytest.raises(ModelError) as exc1:
        validate_model_spec(bad_unknown_from)
    assert exc1.value.code == "E_UNKNOWN_PART"

    bad_unknown_with = {
        "model": "bad2",
        "model_version": "1.0.0",
        "parts": {"b": {"op": "rounded_box", "size": [0.1, 0.1, 0.1]}},
        "cut": {"from": "b", "with": ["missing_cutter"]},
    }
    with pytest.raises(ModelError) as exc2:
        validate_model_spec(bad_unknown_with)
    assert exc2.value.code == "E_UNKNOWN_PART"

    bad_self = {
        "model": "bad3",
        "model_version": "1.0.0",
        "parts": {"b": {"op": "rounded_box", "size": [0.1, 0.1, 0.1]}},
        "cut": {"from": "b", "with": ["b"]},
    }
    with pytest.raises(ModelError) as exc3:
        validate_model_spec(bad_self)
    assert exc3.value.code == "E_SCHEMA"

    bad_decal_cutter = {
        "model": "bad4",
        "model_version": "1.0.0",
        "parts": {
            "b": {"op": "rounded_box", "size": [0.1, 0.1, 0.1]},
            "d": {"op": "decal", "asset": "textures/a.png", "size": [0.02, 0.02]},
        },
        "cut": {"from": "b", "with": ["d"]},
    }
    with pytest.raises(ModelError) as exc4:
        validate_model_spec(bad_decal_cutter)
    assert exc4.value.code == "E_SCHEMA"

    inst = compile_model_instance(
        "item",
        {
            "model": "ok_verify",
            "model_version": "1.0.0",
            "parts": {
                "b": {"op": "rounded_box", "size": [0.1, 0.1, 0.04], "radius": 0.002, "segments": 4},
                "h": {"op": "cylinder", "radius": 0.01, "height": 0.06, "segments": 12},
            },
            "cut": {"from": "b", "with": ["h"]},
        },
        verify_geometry=True,
    )
    verify_model_geometry(inst)


# ---------------------------------------------------------------------------
# Stage 2 H5 Blender tests
# ---------------------------------------------------------------------------


@requires_blender
def test_h5_blender_exact_boolean_volume_manifold_bounds_and_version_cache(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    model_yaml = """
model: bracket
model_version: 1.0.0
parts:
  body:
    op: rounded_box
    size: [0.12, 0.08, 0.04]
    radius: 0.004
    segments: 4
    material: anodized_aluminum
  bore:
    op: cylinder
    radius: 0.015
    height: 0.06
    segments: 16
    elevation: -0.01
  slot:
    op: rounded_box
    size: [0.02, 0.02, 0.06]
    radius: 0.002
    segments: 4
    offset: [0.035, 0.0]
    elevation: -0.01
cut: {from: body, with: [bore, slot]}
"""
    scene_path = _write_model_and_scene(proj, model_yaml, "bracket")
    out_bool = compile_file(scene_path, project_root=proj)
    ir_path = tmp_path / "ir_bool.json"
    ir_path.write_text(out_bool.ir_json, encoding="utf-8")

    inspect_code = f"""
import sys
sys.path.insert(0, {str(BLENDER_SRC)!r})
import bpy, bmesh
from engine_blender.build.scene_setup import build_scene_from_ir
import json
ir = json.loads(open({str(ir_path)!r}, 'r', encoding='utf-8').read())
bpy.ops.wm.read_factory_settings(use_empty=True)
build_scene_from_ir(ir, project_root={str(proj)!r}, greybox=False)
names = sorted(o.name for o in bpy.context.scene.objects)
assert 'item.body' in names, names
assert 'item.bore' not in names, names
assert 'item.slot' not in names, names
obj = bpy.data.objects['item.body']
bm = bmesh.new()
bm.from_mesh(obj.data)
bm.edges.ensure_lookup_table()
non_manifold = [e.index for e in bm.edges if not e.is_manifold]
assert len(non_manifold) == 0, non_manifold
vol = bm.calc_volume(signed=True)
zs = [v.co.z for v in bm.verts]
xs = [v.co.x for v in bm.verts]
bm.free()
# Uncut volume <= 0.12 * 0.08 * 0.04 = 0.000384; after bore+slot cuts must strictly shrink
assert 0.00020 < vol < 0.00037, vol
assert min(zs) >= -1e-3 and max(zs) <= 0.04 + 1e-3
assert min(xs) >= -0.06 - 1e-3 and max(xs) <= 0.06 + 1e-3
print('BOOL_OK:' + repr(round(vol, 7)))
"""
    vres = _run_blender_expr(inspect_code)
    assert vres.returncode == 0, f"Blender boolean check failed:\nSTDOUT:\n{vres.stdout}\nSTDERR:\n{vres.stderr}"
    assert "BOOL_OK:" in vres.stdout

    cache_dir = proj / ".engine_cache" / "booleans"
    cached_files = list(cache_dir.glob("*.json.gz"))
    assert len(cached_files) == 1

    # Cache hit when same Blender version & second check of distinct Blender version key
    cache_check_code = f"""
import sys, json
sys.path.insert(0, {str(BLENDER_SRC)!r})
from pathlib import Path
from unittest import mock
import bpy
from engine_blender.build.boolean_op import build_boolean_object, compute_boolean_cache_key
ir = json.loads(open({str(ir_path)!r}, 'r', encoding='utf-8').read())
node = next(o for o in ir['objects'] if o['id'] == 'item.body')
rhash = node['geometry']['recipe_hash']
real_ver = '.'.join(str(x) for x in bpy.app.version)
k1 = compute_boolean_cache_key(rhash, real_ver)
k2 = compute_boolean_cache_key(rhash, '9.9.9')
assert k1 != k2
# Build again with warm disk cache; ensure cache directory still has only 1 entry
bpy.ops.wm.read_factory_settings(use_empty=True)
obj = build_boolean_object(node, project_root={str(proj)!r}, scene=bpy.context.scene)
assert len(obj.data.polygons) > 0
print('CACHE_HIT_OK')
"""
    vres2 = _run_blender_expr(cache_check_code)
    assert vres2.returncode == 0, f"Cache check failed:\nSTDOUT:\n{vres2.stdout}\nSTDERR:\n{vres2.stderr}"
    assert "CACHE_HIT_OK" in vres2.stdout
    assert len(list(cache_dir.glob("*.json.gz"))) == 1


@requires_blender
def test_h5_blender_x_boolean_failed_on_empty_or_non_reducing_cut(tmp_path: Path) -> None:
    # Cutter swallows entire source -> empty mesh -> X_BOOLEAN_FAILED
    proj_empty = tmp_path / "empty_cut"
    swallow_yaml = """
model: swallowed
model_version: 1.0.0
parts:
  body:
    op: rounded_box
    size: [0.04, 0.04, 0.02]
    radius: 0.002
    segments: 4
  giant_cutter:
    op: rounded_box
    size: [0.10, 0.10, 0.10]
    radius: 0.002
    segments: 4
    elevation: -0.02
cut: {from: body, with: [giant_cutter]}
"""
    scene_swallow = _write_model_and_scene(proj_empty, swallow_yaml, "swallowed")
    out_swallow = compile_file(scene_swallow, project_root=proj_empty)

    rc1, err1, _, _ = run_blender_executor(
        out_swallow.ir_json,
        mode="preview",
        out_dir=tmp_path / "swallow_out",
        project_root=proj_empty,
        frames="0-0",
    )
    assert rc1 != 0 and err1 is not None
    assert err1["code"] == "X_BOOLEAN_FAILED"

    # Disjoint cutter that does not intersect source -> no volume decrease -> X_BOOLEAN_FAILED
    proj_miss = tmp_path / "miss_cut"
    miss_yaml = """
model: missed
model_version: 1.0.0
parts:
  body:
    op: rounded_box
    size: [0.04, 0.04, 0.02]
    radius: 0.002
    segments: 4
  far_cutter:
    op: rounded_box
    size: [0.02, 0.02, 0.02]
    radius: 0.002
    segments: 4
    offset: [0.50, 0.0]
cut: {from: body, with: [far_cutter]}
"""
    scene_miss = _write_model_and_scene(proj_miss, miss_yaml, "missed")
    out_miss = compile_file(scene_miss, project_root=proj_miss)

    rc2, err2, _, _ = run_blender_executor(
        out_miss.ir_json,
        mode="preview",
        out_dir=tmp_path / "miss_out",
        project_root=proj_miss,
        frames="0-0",
    )
    assert rc2 != 0 and err2 is not None
    assert err2["code"] == "X_BOOLEAN_FAILED"
