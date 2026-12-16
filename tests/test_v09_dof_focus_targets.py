"""Task 2 (v0.9) tests: part and anchor DoF focus_on validation, helper node layout, and Blender focus_object."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from engine_core.compile import compile_file, compile_text
from engine_core.errors import Stage1Error
from test_m1_executor import BLENDER_SRC, _run_blender_expr, requires_blender


def _world_pos(nodes_by_id: dict[str, dict], nid: str) -> tuple[float, float, float]:
    cur = nodes_by_id[nid]
    lx, ly, lz = (float(v) for v in cur["transform"]["location"])
    if cur["parent"] is None:
        return (lx, ly, lz)
    px, py, pz = _world_pos(nodes_by_id, cur["parent"])
    return (px + lx, py + ly, pz + lz)


def test_v09_dof_focus_on_object_part_anchor_and_errors(tmp_path: Path) -> None:
    # 1. Object-level focus remains unchanged
    out_obj = compile_text(
        """
video: {length: 1s, fps: 24, size: 640x480, quality: low}
objects:
  plinth:
    position: center
    parts: {base: {shape: box, size: [0.4, 0.4, 0.1]}}
  hero:
    on_top_of: plinth
    parts:
      body: {shape: sphere, size: [0.2, 0.2, 0.2]}
      head: {shape: sphere, size: [0.1, 0.1, 0.1], elevation: 0.2}
camera:
  view: front
  look_at: hero
  dof: {focus_on: hero, fstop: 2.2}
output: out.mp4
"""
    )
    cam_obj = next(n for n in out_obj.ir.objects if n.id == "main")
    assert cam_obj.geometry.dof is not None
    assert cam_obj.geometry.dof.focus_on == "hero"
    assert not any(".focus." in n.id for n in out_obj.ir.objects)

    # 2. Part-level focus resolves to <object>.<part>
    out_part = compile_text(
        """
video: {length: 1s, fps: 24, size: 640x480, quality: low}
objects:
  hero:
    position: [0.1, -0.2, 0.0]
    parts:
      body: {shape: box, size: [0.2, 0.2, 0.3]}
      head: {shape: sphere, size: [0.12, 0.12, 0.12], elevation: 0.3}
camera:
  dof: {focus_on: hero.head, fstop: 2.2}
output: out.mp4
"""
    )
    cam_part = next(n for n in out_part.ir.objects if n.id == "main")
    assert cam_part.geometry.dof is not None
    assert cam_part.geometry.dof.focus_on == "hero.head"
    assert not any(".focus." in n.id for n in out_part.ir.objects)

    # 3. Anchor-level focus emits rigidly attached group node at exact anchor world position
    out_anchor = compile_text(
        """
video: {length: 1s, fps: 24, size: 640x480, quality: low}
objects:
  plinth:
    position: [0.0, 0.0, 0.0]
    parts: {base: {shape: box, size: [0.4, 0.4, 0.1]}}
  hero:
    on_top_of: plinth
    parts:
      body: {shape: box, size: [0.2, 0.2, 0.3]}
      head: {shape: sphere, size: [0.12, 0.12, 0.12], elevation: 0.3}
cameras:
  cam_top:
    dof: {focus_on: hero.head.top, fstop: 2.0}
  cam_dupe:
    dof: {focus_on: hero.head.top, fstop: 4.0}
output: out.mp4
"""
    )
    ir_dict = json.loads(out_anchor.ir_json)
    by_id = {o["id"]: o for o in ir_dict["objects"]}
    assert "hero.head.focus.top" in by_id
    fnode = by_id["hero.head.focus.top"]
    assert fnode["geometry"]["kind"] == "group"
    assert fnode["parent"] == "hero.head"
    assert fnode["attach"] == {"to": "hero.head", "anchor": "top", "mode": "rigid"}
    # plinth top z=0.1, body 0..0.3, head 0.3..0.42 -> head.top world z = 0.1 + 0.42 = 0.52
    assert _world_pos(by_id, "hero.head.focus.top") == pytest.approx((0.0, 0.0, 0.52), abs=1e-6)
    assert by_id["cam_top"]["geometry"]["dof"]["focus_on"] == "hero.head.focus.top"
    assert by_id["cam_dupe"]["geometry"]["dof"]["focus_on"] == "hero.head.focus.top"

    # 4. Custom model anchor in dof.focus_on
    models_dir = tmp_path / "models"
    models_dir.mkdir(parents=True, exist_ok=True)
    (models_dir / "buddy.model.yaml").write_text(
        """
model: buddy
model_version: 1.0.0
anchors:
  eye_center: [0.0, -0.04, 0.25]
parts:
  head:
    op: rounded_box
    size: [0.1, 0.08, 0.1]
    radius: 0.01
    elevation: 0.2
""",
        encoding="utf-8",
    )
    sc = tmp_path / "buddy_scene.yaml"
    sc.write_text(
        """
import: [models/buddy.model.yaml]
video: {length: 1s, fps: 24, size: 640x480, quality: low}
objects:
  actor: {use: buddy, position: [1.0, 2.0, 0.0]}
camera:
  look_at: actor
  dof: {focus_on: actor.head.eye_center, fstop: 2.2}
output: out.mp4
""",
        encoding="utf-8",
    )
    out_custom = compile_file(sc, project_root=tmp_path)
    ir_c = json.loads(out_custom.ir_json)
    by_id_c = {o["id"]: o for o in ir_c["objects"]}
    assert "actor.head.focus.eye_center" in by_id_c
    assert _world_pos(by_id_c, "actor.head.focus.eye_center") == pytest.approx((1.0, 1.96, 0.25), abs=1e-6)

    # 5. Negative checks: E_UNKNOWN_OBJECT, E_UNKNOWN_PART, E_UNKNOWN_ANCHOR, E_SCHEMA
    for focus_str, expected_code in [
        ("missing_obj", "E_UNKNOWN_OBJECT"),
        ("hero.missing_part", "E_UNKNOWN_PART"),
        ("hero.head.missing_anchor", "E_UNKNOWN_ANCHOR"),
        ("hero.head.top.extra", "E_SCHEMA"),
        ("hero..top", "E_SCHEMA"),
    ]:
        with pytest.raises(Stage1Error) as exc:
            compile_text(
                f"""
video: {{length: 1s, fps: 24, size: 640x480, quality: low}}
objects:
  hero:
    parts: {{head: {{shape: sphere, size: [0.2, 0.2, 0.2]}}}}
camera:
  dof: {{focus_on: "{focus_str}", fstop: 2.8}}
output: out.mp4
"""
            )
        assert exc.value.items[0].code == expected_code


@requires_blender
def test_v09_blender_dof_focus_object_group_and_animated_distance(tmp_path: Path) -> None:
    yaml_cfg = """
video: {length: 1s, fps: 24, size: 320x240, quality: low, seed: 1}
actions:
  lift:
    steps:
      - {at: 0%, up: 0}
      - {at: 100%, up: 0.5}
objects:
  hero:
    position: [0.0, 0.0, 0.0]
    parts:
      base: {shape: box, size: [0.2, 0.2, 0.1]}
      head: {shape: sphere, size: [0.1, 0.1, 0.1], elevation: 0.2}
story:
  - {object: hero, do: lift, time: 0-1s}
cameras:
  cam_anchor:
    view: front
    shot: close
    fit: box
    look_at: hero
    dof: {focus_on: hero.head.top, fstop: 2.2}
  cam_part:
    view: three_quarter
    shot: close
    fit: box
    look_at: hero
    dof: {focus_on: hero.head, fstop: 2.8}
  cam_obj:
    view: front
    shot: medium
    look_at: hero
    dof: {focus_on: hero, fstop: 4.0}
output: out.mp4
"""
    compiled = compile_text(yaml_cfg)
    ir_path = tmp_path / "dof_ir.json"
    ir_path.write_text(compiled.ir_json, encoding="utf-8")

    check_code = f"""
import sys, json, math
sys.path.insert(0, {str(BLENDER_SRC)!r})
import bpy
from engine_blender.build.scene_setup import build_scene_from_ir

ir = json.loads(open({str(ir_path)!r}, 'r', encoding='utf-8').read())
bpy.ops.wm.read_factory_settings(use_empty=True)
build_scene_from_ir(ir, greybox=False)

scene = bpy.context.scene
scene.frame_set(1)
bpy.context.view_layer.update()

c_anch = bpy.data.objects['cam_anchor']
f_anch = bpy.data.objects['hero.head.focus.top']
assert c_anch.data.dof.use_dof is True
assert c_anch.data.dof.focus_object == f_anch
assert f_anch.type == 'EMPTY'
assert tuple(round(v, 5) for v in f_anch.matrix_world.translation) == (0.0, 0.0, 0.3)
dist0 = (c_anch.matrix_world.translation - f_anch.matrix_world.translation).length
assert abs(dist0 - (c_anch.location - f_anch.matrix_world.translation).length) < 1e-4

c_part = bpy.data.objects['cam_part']
f_part = bpy.data.objects['hero.head']
assert c_part.data.dof.use_dof is True
assert c_part.data.dof.focus_object == f_part
dist_part = (c_part.matrix_world.translation - f_part.matrix_world.translation).length
assert abs(dist_part - (c_part.location - f_part.matrix_world.translation).length) < 1e-4

c_obj = bpy.data.objects['cam_obj']
assert c_obj.data.dof.focus_object == bpy.data.objects['hero']

# Animated parent moves focus_object at end frame (IR frame 24 -> Blender frame 25)
scene.frame_set(25)
bpy.context.view_layer.update()
assert tuple(round(v, 4) for v in f_anch.matrix_world.translation) == (0.0, 0.0, 0.8)
dist24 = (c_anch.matrix_world.translation - f_anch.matrix_world.translation).length
expected24 = (c_anch.matrix_world.translation - bpy.data.objects['hero.head.focus.top'].matrix_world.translation).length
assert abs(dist24 - expected24) < 1e-4
print('DOF_BLENDER_OK', round(dist0, 6), round(dist24, 6))
"""
    res = _run_blender_expr(check_code)
    assert res.returncode == 0, f"Blender DoF test failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    assert "DOF_BLENDER_OK" in res.stdout
