"""M3 tests: rest-pose layout, on_top_of, sides, anchors, elevation, offset, and camera framing."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from engine_core.compile import compile_file, compile_text
from test_m1_executor import BLENDER_SRC, _run_blender_expr, requires_blender

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures"


def _reference_camera_framing(
    target_min: tuple[float, float, float] | None,
    target_max: tuple[float, float, float] | None,
    explicit_look_at: tuple[float, float, float] | None,
    view: str,
    shot: str,
    width: int,
    height: int,
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """Independent Section 7.4 reference implementation written in the test."""
    lens_mm = 50.0
    sensor_width_mm = 36.0
    elevation_deg = 15.0
    shot_factors = {"close": 0.6, "medium": 1.0, "wide": 1.6}
    default_radius_m = 1.0

    if explicit_look_at is not None:
        tx, ty, tz = explicit_look_at
        radius = default_radius_m
    else:
        assert target_min is not None and target_max is not None
        tx = 0.5 * (target_min[0] + target_max[0])
        ty = 0.5 * (target_min[1] + target_max[1])
        tz = 0.5 * (target_min[2] + target_max[2])
        dx = target_max[0] - target_min[0]
        dy = target_max[1] - target_min[1]
        dz = target_max[2] - target_min[2]
        radius = 0.5 * math.sqrt(dx * dx + dy * dy + dz * dz)

    h = 2.0 * math.atan(sensor_width_mm / (2.0 * lens_mm))
    aspect = width / height
    v = 2.0 * math.atan(math.tan(h / 2.0) / aspect)
    f = min(h, v)
    d = shot_factors[shot] * radius / math.sin(f / 2.0)

    if view == "top":
        return (tx, ty, tz + d), (tx, ty, tz)

    dirs = {
        "front": (0.0, -1.0, 0.0),
        "back": (0.0, 1.0, 0.0),
        "left": (-1.0, 0.0, 0.0),
        "right": (1.0, 0.0, 0.0),
    }
    dx, dy, dz = dirs[view]
    el = math.radians(elevation_deg)
    loc = (
        tx + d * (dx * math.cos(el)),
        ty + d * (dy * math.cos(el)),
        tz + d * (dz * math.cos(el) + math.sin(el)),
    )
    return loc, (tx, ty, tz)


# ---------------------------------------------------------------------------
# Section 7.2 worked check + placement tests
# ---------------------------------------------------------------------------


def test_worked_check_7_2_ball_on_table() -> None:
    compiled = compile_file(FIXTURES_DIR / "ball_bounce.yaml", project_root=FIXTURES_DIR)
    nodes = {n.id: n for n in compiled.ir.objects}

    assert nodes["table"].transform.location == (0.0, 0.0, 0.0)
    assert nodes["table.top"].transform.location == pytest.approx((0.0, 0.0, 0.95), abs=1e-6)
    assert nodes["ball"].parent == "table"
    assert nodes["ball"].attach is not None
    assert nodes["ball"].attach.model_dump() == {"to": "table", "anchor": "top", "mode": "rigid"}
    assert nodes["ball"].transform.location == pytest.approx((-0.5, 0.0, 1.0), abs=1e-6)
    assert nodes["ball.body"].transform.location == pytest.approx((0.0, 0.0, 0.15), abs=1e-6)


def test_top_level_position_words_and_numeric() -> None:
    cfg = """
video: {length: 2s, fps: 24, size: 640x480, quality: low}
objects:
  o_default: {parts: {p: {shape: box, size: 1}}}
  o_center:  {position: center, parts: {p: {shape: box, size: 1}}}
  o_left:    {position: left,   parts: {p: {shape: box, size: 1}}}
  o_right:   {position: right,  parts: {p: {shape: box, size: 1}}}
  o_front:   {position: front,  parts: {p: {shape: box, size: 1}}}
  o_back:    {position: back,   parts: {p: {shape: box, size: 1}}}
  o_custom:  {position: [1.25, -2.5, 0.5], parts: {p: {shape: box, size: 1}}}
output: out.mp4
"""
    out = compile_text(cfg)
    nodes = {n.id: n for n in out.ir.objects}
    assert nodes["o_default"].transform.location == (0.0, 0.0, 0.0)
    assert nodes["o_center"].transform.location == (0.0, 0.0, 0.0)
    assert nodes["o_left"].transform.location == (-1.5, 0.0, 0.0)
    assert nodes["o_right"].transform.location == (1.5, 0.0, 0.0)
    assert nodes["o_front"].transform.location == (0.0, -1.5, 0.0)
    assert nodes["o_back"].transform.location == (0.0, 1.5, 0.0)
    assert nodes["o_custom"].transform.location == (1.25, -2.5, 0.5)


def test_on_top_of_all_sides_and_chained_stacking() -> None:
    cfg = """
video: {length: 2s, fps: 24, size: 640x480, quality: low}
objects:
  desk:
    position: [1.0, 2.0, 0.0]
    parts:
      leg: {shape: box, size: [0.2, 0.2, 0.8], offset: [0.0, 0.0], elevation: 0.0}
      top: {shape: box, size: [4.0, 2.0, 0.2], offset: [0.0, 0.0], elevation: 0.8}
  a_center: {on_top_of: desk, parts: {p: {shape: box, size: 0.4}}}
  a_left:   {on_top_of: desk, side: left,  parts: {p: {shape: box, size: 0.4}}}
  a_right:  {on_top_of: desk, side: right, parts: {p: {shape: box, size: 0.4}}}
  a_front:  {on_top_of: desk, side: front, parts: {p: {shape: box, size: 0.4}}}
  a_back:   {on_top_of: desk, side: back,  parts: {p: {shape: box, size: 0.4, elevation: 0.1, offset: [0.2, -0.1]}}}
  stacked:  {on_top_of: a_back, side: center, parts: {p: {shape: sphere, size: 0.2}}}
output: out.mp4
"""
    out = compile_text(cfg)
    nodes = {n.id: n for n in out.ir.objects}

    # desk PB: x in [-2, 2], y in [-1, 1], z in [0, 1.0] -> size=(4, 2, 1), c=(0, 0, 0.5), max.z=1.0
    assert nodes["a_center"].transform.location == pytest.approx((0.0, 0.0, 1.0), abs=1e-6)
    assert nodes["a_left"].transform.location == pytest.approx((-1.0, 0.0, 1.0), abs=1e-6)
    assert nodes["a_right"].transform.location == pytest.approx((1.0, 0.0, 1.0), abs=1e-6)
    assert nodes["a_front"].transform.location == pytest.approx((0.0, -0.5, 1.0), abs=1e-6)
    # a_back part has offset [0.2, -0.1], elevation 0.1 -> CB.c=(0.2, -0.1, 0.3), CB.min.z=0.1
    # location = (0 - 0.2, 0.5 - (-0.1), 1.0 - 0.1) = (-0.2, 0.6, 0.9)
    assert nodes["a_back"].transform.location == pytest.approx((-0.2, 0.6, 0.9), abs=1e-6)
    # stacked on a_back: a_back PB.c=(0.2, -0.1, 0.3), PB.max.z=0.5, stacked CB.min.z=0 -> loc=(0.2, -0.1, 0.5)
    assert nodes["stacked"].parent == "a_back"
    assert nodes["stacked"].transform.location == pytest.approx((0.2, -0.1, 0.5), abs=1e-6)


def test_part_attach_to_all_anchors_with_offset_and_elevation() -> None:
    cfg = """
video: {length: 2s, fps: 24, size: 640x480, quality: low}
objects:
  rig:
    parts:
      base:   {shape: box, size: [2.0, 1.0, 0.6], elevation: 0.2, offset: [0.1, -0.2]}
      p_top:  {shape: box, size: 0.2, attach_to: base.top, offset: [0.05, 0.0], elevation: 0.1}
      p_bot:  {shape: box, size: 0.2, attach_to: base.bottom}
      p_left: {shape: box, size: 0.2, attach_to: base.left_edge}
      p_rgt:  {shape: box, size: 0.2, attach_to: base.right_edge}
      p_fnt:  {shape: box, size: 0.2, attach_to: base.front_edge}
      p_bck:  {shape: box, size: 0.2, attach_to: base.back_edge}
      p_ctr:  {shape: box, size: 0.2, attach_to: base.center}
output: out.mp4
"""
    out = compile_text(cfg)
    nodes = {n.id: n for n in out.ir.objects}

    # base center in object frame is (0.1, -0.2, 0.5)
    # anchors relative to base center:
    # top=(0, 0, +0.3), bottom=(0, 0, -0.3), left=(-1.0, 0, 0), right=(+1.0, 0, 0),
    # front=(0, -0.5, 0), back=(0, +0.5, 0), center=(0, 0, 0)
    # Each attached 0.2 cube adds (offset.x, offset.y, elevation + 0.1) to anchor!
    assert nodes["rig.p_top"].parent == "rig.base"
    assert nodes["rig.p_top"].attach.model_dump() == {"to": "rig.base", "anchor": "top", "mode": "rigid"}
    assert nodes["rig.p_top"].transform.location == pytest.approx((0.05, 0.0, 0.5), abs=1e-6)
    assert nodes["rig.p_bot"].transform.location == pytest.approx((0.0, 0.0, -0.2), abs=1e-6)
    assert nodes["rig.p_left"].transform.location == pytest.approx((-1.0, 0.0, 0.1), abs=1e-6)
    assert nodes["rig.p_rgt"].transform.location == pytest.approx((1.0, 0.0, 0.1), abs=1e-6)
    assert nodes["rig.p_fnt"].transform.location == pytest.approx((0.0, -0.5, 0.1), abs=1e-6)
    assert nodes["rig.p_bck"].transform.location == pytest.approx((0.0, 0.5, 0.1), abs=1e-6)
    assert nodes["rig.p_ctr"].transform.location == pytest.approx((0.0, 0.0, 0.1), abs=1e-6)


# ---------------------------------------------------------------------------
# Section 7.4 camera framing tests (independent reference implementation)
# ---------------------------------------------------------------------------


def test_worked_check_7_4_independent_reference() -> None:
    compiled = compile_file(FIXTURES_DIR / "ball_bounce.yaml", project_root=FIXTURES_DIR)

    # Combined world AABB of table [-1..1, -0.5..0.5, 0.9..1.0] and ball [-0.65..-0.35, -0.15..0.15, 1.0..1.3]
    # Union: min=(-1.0, -0.5, 0.9), max=(1.0, 0.5, 1.3)
    ref_loc, ref_look = _reference_camera_framing(
        target_min=(-1.0, -0.5, 0.9),
        target_max=(1.0, 0.5, 1.3),
        explicit_look_at=None,
        view="front",
        shot="medium",
        width=1920,
        height=1080,
    )
    assert compiled.ir.camera.location == pytest.approx(ref_loc, abs=1e-3)
    assert compiled.ir.camera.look_at == pytest.approx(ref_look, abs=1e-6)
    assert compiled.ir.camera.location == pytest.approx((0.0, -5.527647, 2.581128), abs=1e-3)
    assert compiled.ir.camera.look_at == pytest.approx((0.0, 0.0, 1.1), abs=1e-6)


@pytest.mark.parametrize("view", ["front", "back", "left", "right", "top"])
@pytest.mark.parametrize("shot", ["close", "medium", "wide"])
def test_camera_all_views_and_shots_match_reference(view: str, shot: str) -> None:
    cfg = f"""
video: {{length: 2s, fps: 24, size: 1280x720, quality: low}}
objects:
  crate:
    position: [2.0, 1.0, 0.0]
    parts:
      body: {{shape: box, size: [1.0, 2.0, 1.0]}}
camera: {{view: {view}, shot: {shot}, look_at: crate}}
output: out.mp4
"""
    out = compile_text(cfg)
    ref_loc, ref_look = _reference_camera_framing(
        target_min=(1.5, 0.0, 0.0),
        target_max=(2.5, 2.0, 1.0),
        explicit_look_at=None,
        view=view,
        shot=shot,
        width=1280,
        height=720,
    )
    assert out.ir.camera.location == pytest.approx(ref_loc, abs=1e-3)
    assert out.ir.camera.look_at == pytest.approx(ref_look, abs=1e-6)


def test_camera_explicit_look_at_and_omitted_look_at() -> None:
    # Explicit [x, y, z] uses default_radius_m = 1.0
    cfg_pts = """
video: {length: 2s, fps: 24, size: 1920x1080, quality: low}
objects:
  a: {position: [10, 10, 0], parts: {p: {shape: box, size: 1}}}
camera: {view: front, shot: medium, look_at: [1.0, 2.0, 3.0]}
output: out.mp4
"""
    out_pts = compile_text(cfg_pts)
    ref_loc, ref_look = _reference_camera_framing(
        target_min=None,
        target_max=None,
        explicit_look_at=(1.0, 2.0, 3.0),
        view="front",
        shot="medium",
        width=1920,
        height=1080,
    )
    assert out_pts.ir.camera.location == pytest.approx(ref_loc, abs=1e-3)
    assert out_pts.ir.camera.look_at == pytest.approx(ref_look, abs=1e-6)

    # Omitted look_at frames all objects combined
    cfg_auto = """
video: {length: 2s, fps: 24, size: 1920x1080, quality: low}
objects:
  a: {position: left, parts: {p: {shape: box, size: 1}}}
  b: {position: right, parts: {p: {shape: box, size: 1}}}
camera: {view: front, shot: wide}
output: out.mp4
"""
    out_auto = compile_text(cfg_auto)
    ref_loc2, ref_look2 = _reference_camera_framing(
        target_min=(-2.0, -0.5, 0.0),
        target_max=(2.0, 0.5, 1.0),
        explicit_look_at=None,
        view="front",
        shot="wide",
        width=1920,
        height=1080,
    )
    assert out_auto.ir.camera.location == pytest.approx(ref_loc2, abs=1e-3)
    assert out_auto.ir.camera.look_at == pytest.approx(ref_look2, abs=1e-6)


def test_h0_camera_clip_and_subpixel_warning() -> None:
    cfg = """
video: {length: 2s, fps: 24, size: 640x480, quality: low}
objects:
  device:
    parts:
      body: {shape: box, size: 1.0}
      indicator: {shape: box, size: 0.0001, elevation: 0.5}
output: out.mp4
"""
    out = compile_text(cfg)

    assert out.ir.camera is not None
    assert out.ir.camera.clip_start_m is not None
    assert out.ir.camera.clip_end_m is not None
    assert "camera_clip" in out.ir.features
    warning = next(w for w in out.warnings if w.code == "W_SUBPIXEL_FEATURE")
    assert warning.src.yaml_path == "objects.device.parts.indicator"


def test_emit_expands_single_and_multi_light_presets() -> None:
    from engine_core.emit import expand_light_preset

    single = {
        "type": "SUN",
        "color": [1.0, 0.9, 0.8],
        "energy": 2.0,
        "rotation_euler_deg": [90.0, 0.0, -45.0],
    }
    expanded_single = expand_light_preset("test", single)
    assert len(expanded_single) == 1
    assert expanded_single[0]["rotation_euler"] == pytest.approx(
        [math.pi / 2.0, 0.0, -math.pi / 4.0], abs=1e-6
    )

    rig = {
        "lights": [
            single,
            {
                "type": "AREA",
                "color": [0.5, 0.6, 0.7],
                "energy": 3.0,
                "rotation_euler_deg": [0.0, 45.0, 0.0],
            },
        ]
    }
    expanded_rig = expand_light_preset("studio", rig)
    assert len(expanded_rig) == 2
    assert all(light["preset"] == "studio" for light in expanded_rig)


# ---------------------------------------------------------------------------
# Headless Blender verification: ball sits exactly on table top & top camera up=+Y
# ---------------------------------------------------------------------------


@requires_blender
def test_blender_ball_sits_exactly_on_table_top_and_top_view_up_vector(tmp_path: Path) -> None:
    compiled = compile_file(FIXTURES_DIR / "ball_bounce.yaml", project_root=FIXTURES_DIR)
    ir_path = tmp_path / "ball_bounce.ir.json"
    ir_path.write_text(compiled.ir_json, encoding="utf-8")

    # Also compile a top-view variant to inspect camera orientation
    top_compiled = compile_text(
        "video: {length: 2s, fps: 24, size: 640x480, quality: low}\n"
        "objects: {box_a: {parts: {p: {shape: box, size: 1}}}}\n"
        "camera: {view: top, shot: medium}\n"
        "output: out.mp4\n"
    )
    top_ir_path = tmp_path / "top.ir.json"
    top_ir_path.write_text(top_compiled.ir_json, encoding="utf-8")

    probe_code = f"""
import json, sys
sys.path.insert(0, {str(BLENDER_SRC)!r})
import bpy, mathutils
from engine_blender.build.scene_setup import build_scene_from_ir

def world_z_bounds(obj):
    zs = [(obj.matrix_world @ v.co).z for v in obj.data.vertices]
    return min(zs), max(zs)

with open({str(ir_path)!r}, "r", encoding="utf-8") as f:
    ir = json.load(f)
built = build_scene_from_ir(ir)
built["scene"].frame_set(1)  # IR frame 0 (rest pose before bounce starts at frame 24)
bpy.context.view_layer.update()

table_top_min_z, table_top_max_z = world_z_bounds(built["objects"]["table.top"])
ball_min_z, ball_max_z = world_z_bounds(built["objects"]["ball.body"])

with open({str(top_ir_path)!r}, "r", encoding="utf-8") as f:
    top_ir = json.load(f)
top_built = build_scene_from_ir(top_ir)
cam = top_built["camera"]
rot_mat = cam.matrix_world.to_3x3()
cam_fwd = list(rot_mat @ mathutils.Vector((0.0, 0.0, -1.0)))
cam_up = list(rot_mat @ mathutils.Vector((0.0, 1.0, 0.0)))

print("M3_JSON=" + json.dumps({{
    "table_top_max_z": table_top_max_z,
    "ball_min_z": ball_min_z,
    "ball_max_z": ball_max_z,
    "cam_fwd": cam_fwd,
    "cam_up": cam_up,
}}))
"""
    res = _run_blender_expr(probe_code)
    assert res.returncode == 0, res.stderr + "\n" + res.stdout
    marker = [ln for ln in res.stdout.splitlines() if ln.startswith("M3_JSON=")]
    assert len(marker) == 1, res.stdout
    data = json.loads(marker[0][len("M3_JSON=") :])

    assert data["table_top_max_z"] == pytest.approx(1.0, abs=1e-5)
    assert data["ball_min_z"] == pytest.approx(1.0, abs=1e-5)
    assert data["ball_max_z"] == pytest.approx(1.3, abs=1e-5)
    assert data["cam_fwd"] == pytest.approx([0.0, 0.0, -1.0], abs=1e-5)
    assert data["cam_up"] == pytest.approx([0.0, 1.0, 0.0], abs=1e-5)
