"""M4 tests: controls, states, rotate pivots, scale, move, color, and sRGB-to-linear."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from engine_core.colors import srgb_to_linear
from engine_core.compile import compile_file, compile_text
from engine_core.data import deg_to_rad
from engine_core.errors import Stage1Error
from test_m1_executor import BLENDER_SRC, _run_blender_expr, requires_blender

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures"


# ---------------------------------------------------------------------------
# Color conversion & Stage 1 controls/states tests
# ---------------------------------------------------------------------------


def test_srgb_to_linear_piecewise() -> None:
    assert srgb_to_linear(0.0) == 0.0
    assert srgb_to_linear(1.0) == 1.0
    # Linear segment below/at threshold 0.04045
    assert srgb_to_linear(0.04045) == pytest.approx(0.04045 / 12.92, abs=1e-9)
    assert srgb_to_linear(0.02) == pytest.approx(0.02 / 12.92, abs=1e-9)
    # Gamma segment above 0.04045
    assert srgb_to_linear(0.5) == pytest.approx(((0.5 + 0.055) / 1.055) ** 2.4, abs=1e-9)
    # Gray (#808080) matches Section 6 value
    c_gray = srgb_to_linear(128.0 / 255.0)
    assert c_gray == pytest.approx(0.215861, abs=1e-6)


def test_door_example_compiles_with_left_edge_pivot() -> None:
    compiled = compile_file(FIXTURES_DIR / "door_swing.yaml", project_root=FIXTURES_DIR)
    nodes = {n.id: n for n in compiled.ir.objects}

    assert nodes["door.panel"].pivot == pytest.approx((-0.5, 0.0, 0.0), abs=1e-6)
    assert len(compiled.ir.tracks) == 1
    trk = compiled.ir.tracks[0]
    assert trk.target.object == "door.panel"
    assert trk.target.channel == "rotation_euler.z"
    assert [k.frame for k in trk.keys] == [0, 48]
    assert [k.value for k in trk.keys] == pytest.approx([0.0, deg_to_rad(60.0)], abs=1e-6)


def test_center_pivot_omits_explicit_pivot_in_ir() -> None:
    cfg = """
video: {length: 2s, fps: 24, size: 640x480, quality: low}
objects:
  spinner:
    parts: {blade: {shape: box, size: [1, 0.2, 0.1]}}
    controls: {spin: {part: blade, type: rotate, axis: z}}
    states: {idle: {spin: 0}, turned: {spin: 90}}
story:
  - {object: spinner, from: idle, to: turned, time: 0-1s}
output: out.mp4
"""
    out = compile_text(cfg)
    nodes = {n.id: n for n in out.ir.objects}
    assert nodes["spinner.blade"].pivot is None


def test_controls_move_scale_color_and_implicit_from() -> None:
    cfg = """
video: {length: 4s, fps: 10, size: 640x480, quality: low}
objects:
  widget:
    parts:
      cap: {shape: box, size: [0.4, 0.4, 0.2], elevation: 0.5, offset: [0.1, 0.0], color: red}
    controls:
      lift: {part: cap, type: move, axis: z}
      grow: {part: cap, type: scale}
      stretch_x: {part: cap, type: scale, axis: x}
      tint: {part: cap, type: color}
    states:
      raised: {lift: 0.4, grow: 2.0, tint: blue}
      reset:  {lift: 0.0, grow: 1.0, tint: red}
      unchanged_again: {lift: 0.0}
story:
  - {object: widget, to: raised, time: 0-1s}
  - {object: widget, to: reset, time: 1-2s}
  - {object: widget, to: unchanged_again, time: 2-3s}
output: out.mp4
"""
    out = compile_text(cfg)
    by_ch = {(t.target.object, t.target.channel): t for t in out.ir.tracks}

    # cap rest z = elevation (0.5) + sz/2 (0.1) = 0.6; lift=0.4 -> 1.0; back to 0.6; merged at frame 10!
    assert [k.frame for k in by_ch[("widget.cap", "location.z")].keys] == [0, 10, 20]
    assert [k.value for k in by_ch[("widget.cap", "location.z")].keys] == pytest.approx([0.6, 1.0, 0.6], abs=1e-6)

    # Uniform scale emits x, y, z; stretch_x didn't change so no extra conflict
    for ax in ("x", "y", "z"):
        assert [k.value for k in by_ch[("widget.cap", f"scale.{ax}")].keys] == pytest.approx([1.0, 2.0, 1.0], abs=1e-6)

    # Color starts from rest red (1, 0, 0) -> blue (0, 0, 1) -> red (1, 0, 0)
    assert [k.value for k in by_ch[("widget.cap", "material.color.r")].keys] == pytest.approx([1.0, 0.0, 1.0], abs=1e-6)
    assert [k.value for k in by_ch[("widget.cap", "material.color.b")].keys] == pytest.approx([0.0, 1.0, 0.0], abs=1e-6)
    # green stayed 0.0 -> unchanged? Wait: color tuple changed so g track has [0, 0, 0]
    assert [k.value for k in by_ch[("widget.cap", "material.color.g")].keys] == pytest.approx([0.0, 0.0, 0.0], abs=1e-6)


# ---------------------------------------------------------------------------
# Negative tests for controls, states, and pivots
# ---------------------------------------------------------------------------


def test_control_and_state_error_codes() -> None:
    # E_UNKNOWN_PART in control
    with pytest.raises(Stage1Error) as e_part:
        compile_text(
            "video: {length: 2s, fps: 24, size: 640x480, quality: low}\n"
            "objects:\n  d:\n    parts: {panel: {shape: box, size: 1}}\n"
            "    controls: {c: {part: panl, type: rotate, axis: z}}\n"
            "output: out.mp4\n"
        )
    assert e_part.value.items[0].code == "E_UNKNOWN_PART"
    assert "panel" in (e_part.value.items[0].hint or "")

    # E_UNKNOWN_ANCHOR in control pivot
    with pytest.raises(Stage1Error) as e_anc:
        compile_text(
            "video: {length: 2s, fps: 24, size: 640x480, quality: low}\n"
            "objects:\n  d:\n    parts: {panel: {shape: box, size: 1}}\n"
            "    controls: {c: {part: panel, type: rotate, axis: z, pivot: left_edg}}\n"
            "output: out.mp4\n"
        )
    assert e_anc.value.items[0].code == "E_UNKNOWN_ANCHOR"

    # E_UNKNOWN_CONTROL in state
    with pytest.raises(Stage1Error) as e_ctrl:
        compile_text(
            "video: {length: 2s, fps: 24, size: 640x480, quality: low}\n"
            "objects:\n  d:\n    parts: {panel: {shape: box, size: 1}}\n"
            "    controls: {swing: {part: panel, type: rotate, axis: z}}\n"
            "    states: {open: {swng: 45}}\n"
            "output: out.mp4\n"
        )
    assert e_ctrl.value.items[0].code == "E_UNKNOWN_CONTROL"
    assert "swing" in (e_ctrl.value.items[0].hint or "")

    # E_UNKNOWN_STATE in story
    with pytest.raises(Stage1Error) as e_st:
        compile_text(
            "video: {length: 2s, fps: 24, size: 640x480, quality: low}\n"
            "objects:\n  d:\n    parts: {panel: {shape: box, size: 1}}\n"
            "    controls: {swing: {part: panel, type: rotate, axis: z}}\n"
            "    states: {shut: {swing: 0}, ajar: {swing: 60}}\n"
            "story: [{object: d, from: sht, to: ajr, time: 0-1s}]\n"
            "output: out.mp4\n"
        )
    assert [i.code for i in e_st.value.items] == ["E_UNKNOWN_STATE", "E_UNKNOWN_STATE"]

    # E_PIVOT_UNSUPPORTED: pivoted part also receives move/scale
    with pytest.raises(Stage1Error) as e_piv:
        compile_text(
            "video: {length: 2s, fps: 24, size: 640x480, quality: low}\n"
            "objects:\n  d:\n    parts: {panel: {shape: box, size: 1}}\n"
            "    controls:\n      swing: {part: panel, type: rotate, axis: z, pivot: left_edge}\n"
            "      slide: {part: panel, type: move, axis: x}\n"
            "    states: {a: {swing: 0, slide: 0}, b: {swing: 30, slide: 1}}\n"
            "story: [{object: d, from: a, to: b, time: 0-1s}]\n"
            "output: out.mp4\n"
        )
    assert e_piv.value.items[0].code == "E_PIVOT_UNSUPPORTED"

    # E_SCHEMA: pivot on move control, axis on color control
    with pytest.raises(Stage1Error) as e_sch:
        compile_text(
            "video: {length: 2s, fps: 24, size: 640x480, quality: low}\n"
            "objects:\n  d:\n    parts: {panel: {shape: box, size: 1}}\n"
            "    controls:\n      m: {part: panel, type: move, axis: x, pivot: center}\n"
            "      c: {part: panel, type: color, axis: x}\n"
            "output: out.mp4\n"
        )
    assert all(i.code == "E_SCHEMA" for i in e_sch.value.items)
    assert len(e_sch.value.items) == 2


# ---------------------------------------------------------------------------
# Headless Blender M4 executor tests: door pivot Empty, scale, move, color
# ---------------------------------------------------------------------------


@requires_blender
def test_blender_door_pivot_animates_correctly(tmp_path: Path) -> None:
    compiled = compile_file(FIXTURES_DIR / "door_swing.yaml", project_root=FIXTURES_DIR)
    ir_path = tmp_path / "door.ir.json"
    ir_path.write_text(compiled.ir_json, encoding="utf-8")

    probe_code = f"""
import json, sys
sys.path.insert(0, {str(BLENDER_SRC)!r})
import bpy, mathutils
from engine_blender.build.scene_setup import build_scene_from_ir

with open({str(ir_path)!r}, "r", encoding="utf-8") as f:
    ir = json.load(f)

built = build_scene_from_ir(ir)
scene = built["scene"]
panel = built["objects"]["door.panel"]
pivot_obj = built["pivots"]["door.panel"]

samples = {{}}
for ir_f in (0, 24, 48):
    scene.frame_set(ir_f + 1)
    bpy.context.view_layer.update()
    # Left-edge local point (-0.5, 0, 0) and right-edge local point (+0.5, 0, 0)
    hinge_world = list(panel.matrix_world @ mathutils.Vector((-0.5, 0.0, 0.0)))
    center_world = list(panel.matrix_world @ mathutils.Vector((0.0, 0.0, 0.0)))
    tip_world = list(panel.matrix_world @ mathutils.Vector((0.5, 0.0, 0.0)))
    samples[str(ir_f)] = {{
        "pivot_rot_z": pivot_obj.rotation_euler.z,
        "hinge_world": hinge_world,
        "center_world": center_world,
        "tip_world": tip_world,
    }}

print("DOOR_JSON=" + json.dumps({{
    "pivot_name": pivot_obj.name,
    "pivot_parent": pivot_obj.parent.name if pivot_obj.parent else None,
    "panel_parent": panel.parent.name if panel.parent else None,
    "samples": samples,
}}))
"""
    res = _run_blender_expr(probe_code)
    assert res.returncode == 0, res.stderr + "\n" + res.stdout
    marker = [ln for ln in res.stdout.splitlines() if ln.startswith("DOOR_JSON=")]
    assert len(marker) == 1, res.stdout
    data = json.loads(marker[0][len("DOOR_JSON=") :])

    assert data["pivot_name"] == "door.panel.pivot"
    assert data["pivot_parent"] == "door"
    assert data["panel_parent"] == "door.panel.pivot"

    # Hinge edge remains pinned at (-0.5, 0.0, 1.1) throughout swing!
    for f_key in ("0", "24", "48"):
        assert data["samples"][f_key]["hinge_world"] == pytest.approx([-0.5, 0.0, 1.1], abs=1e-5)

    # Frame 0 (0 deg): center (0, 0, 1.1), tip (0.5, 0, 1.1)
    assert data["samples"]["0"]["center_world"] == pytest.approx([0.0, 0.0, 1.1], abs=1e-5)
    assert data["samples"]["0"]["tip_world"] == pytest.approx([0.5, 0.0, 1.1], abs=1e-5)

    # Frame 24 (30 deg): center (-0.5 + 0.5*cos(30), 0.5*sin(30), 1.1)
    assert data["samples"]["24"]["pivot_rot_z"] == pytest.approx(deg_to_rad(30.0), abs=1e-5)
    assert data["samples"]["24"]["center_world"] == pytest.approx(
        [-0.5 + 0.5 * math.cos(math.radians(30)), 0.5 * math.sin(math.radians(30)), 1.1], abs=1e-5
    )

    # Frame 48 (60 deg): center (-0.25, 0.433013, 1.1), tip (0.0, 0.866025, 1.1)
    assert data["samples"]["48"]["pivot_rot_z"] == pytest.approx(deg_to_rad(60.0), abs=1e-5)
    assert data["samples"]["48"]["center_world"] == pytest.approx([-0.25, math.sqrt(3) / 4.0, 1.1], abs=1e-5)
    assert data["samples"]["48"]["tip_world"] == pytest.approx([0.0, math.sqrt(3) / 2.0, 1.1], abs=1e-5)


@requires_blender
def test_blender_move_scale_color_controls(tmp_path: Path) -> None:
    cfg = """
video: {length: 2s, fps: 10, size: 640x480, quality: low}
objects:
  cube:
    parts:
      body: {shape: box, size: 1, color: red}
    controls:
      lift: {part: body, type: move, axis: z}
      grow: {part: body, type: scale}
      tint: {part: body, type: color}
    states:
      s0: {lift: 0.0, grow: 1.0, tint: red}
      s1: {lift: 1.0, grow: 2.0, tint: blue}
story:
  - {object: cube, from: s0, to: s1, time: 0-1s}
output: out.mp4
"""
    compiled = compile_text(cfg)
    ir_path = tmp_path / "msc.ir.json"
    ir_path.write_text(compiled.ir_json, encoding="utf-8")

    probe_code = f"""
import json, sys
sys.path.insert(0, {str(BLENDER_SRC)!r})
import bpy
from engine_blender.build.scene_setup import build_scene_from_ir

with open({str(ir_path)!r}, "r", encoding="utf-8") as f:
    ir = json.load(f)

built = build_scene_from_ir(ir)
scene = built["scene"]
body = built["objects"]["cube.body"]
bsdf = body.data.materials[0].node_tree.nodes["Principled BSDF"]

samples = {{}}
for ir_f in (0, 5, 10):
    scene.frame_set(ir_f + 1)
    bpy.context.view_layer.update()
    samples[str(ir_f)] = {{
        "loc_z": body.location.z,
        "scale": list(body.scale),
        "color": list(bsdf.inputs["Base Color"].default_value)[:3],
    }}

print("MSC_JSON=" + json.dumps(samples))
"""
    res = _run_blender_expr(probe_code)
    assert res.returncode == 0, res.stderr + "\n" + res.stdout
    marker = [ln for ln in res.stdout.splitlines() if ln.startswith("MSC_JSON=")]
    assert len(marker) == 1, res.stdout
    data = json.loads(marker[0][len("MSC_JSON=") :])

    assert data["0"]["loc_z"] == pytest.approx(0.5, abs=1e-5)
    assert data["0"]["scale"] == pytest.approx([1.0, 1.0, 1.0], abs=1e-5)
    assert data["0"]["color"] == pytest.approx([1.0, 0.0, 0.0], abs=1e-5)

    assert data["5"]["loc_z"] == pytest.approx(1.0, abs=1e-5)
    assert data["5"]["scale"] == pytest.approx([1.5, 1.5, 1.5], abs=1e-5)
    assert data["5"]["color"] == pytest.approx([0.5, 0.0, 0.5], abs=1e-5)

    assert data["10"]["loc_z"] == pytest.approx(1.5, abs=1e-5)
    assert data["10"]["scale"] == pytest.approx([2.0, 2.0, 2.0], abs=1e-5)
    assert data["10"]["color"] == pytest.approx([0.0, 0.0, 1.0], abs=1e-5)
