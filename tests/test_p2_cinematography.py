"""P2 Cinematography tests: camera nodes, presets, 85° pole safety, DoF, cuts, and 0.1->0.2 migration parity."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from engine_core.compile import compile_file, compile_text
from engine_core.errors import Stage1Error
from engine_core.executor import run_blender_executor
from engine_ir import migrate_ir_dict, validate_ir_dict
from test_m0_ir_schema import SECTION_6_EXAMPLE_IR
from test_m1_executor import BLENDER_SRC, _run_blender_expr, requires_blender
from test_p0_golden_images import _mean_normalized_pixel_diff

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLES_DIR = REPO_ROOT / "examples"


# ---------------------------------------------------------------------------
# Stage 1 P2 tests: camera nodes, presets, pole checks, cuts, and DoF
# ---------------------------------------------------------------------------


def test_p2_camera_presets_dof_and_cuts() -> None:
    cfg = """
video: {length: 4s, fps: 24, size: 640x360, quality: low, seed: 5}
objects:
  plinth:
    position: center
    parts: {base: {shape: box, size: [1.0, 1.0, 0.2], color: gray}}
  hero:
    on_top_of: plinth
    parts: {orb: {shape: sphere, size: 0.3, color: red}}
cameras:
  main:
    view: front
    shot: medium
    look_at: hero
    dof: {focus_on: hero, fstop: 2.8}
  top_cam:
    view: top
    shot: wide
    look_at: plinth
story:
  - {camera: main, do: "dolly_in(0.8)", time: 0-1s}
  - {camera: main, do: "crane_up(0.6)", time: 1-2s}
  - {camera: main, do: "rack_zoom(85)", time: 2-3s}
  - {cut: top_cam, at: 3s}
output: out.mp4
"""
    compiled = compile_text(cfg)
    ir = compiled.ir
    assert ir.ir_version == "0.2.0"
    assert ir.camera is None
    assert set(ir.features) == {"camera_clip", "camera_cuts", "camera_nodes", "dof"}

    nodes = {n.id: n for n in ir.objects}
    assert "main" in nodes and "main.target" in nodes
    assert nodes["main"].geometry.kind == "camera"
    assert nodes["main"].track_to == "main.target"
    assert nodes["main"].geometry.dof is not None
    assert nodes["main"].geometry.dof.focus_on == "hero"
    assert nodes["main"].geometry.dof.fstop == pytest.approx(2.8)

    # Static `top` view has track_to=None and no target group node
    assert "top_cam" in nodes and "top_cam.target" not in nodes
    assert nodes["top_cam"].geometry.kind == "camera"
    assert nodes["top_cam"].track_to is None

    # Cuts at frame 0 (default main) and frame 72 (3s * 24fps -> top_cam)
    assert ir.cuts is not None
    assert [(c.frame, c.camera) for c in ir.cuts] == [(0, "main"), (72, "top_cam")]

    # Tracks include dolly_in (location.y/z), crane_up (location.z), and rack_zoom (camera.lens_mm)
    channels = {(t.target.object, t.target.channel) for t in ir.tracks}
    assert ("main", "location.y") in channels
    assert ("main", "location.z") in channels
    assert ("main", "camera.lens_mm") in channels


def test_p2_camera_pole_safety_and_clamping() -> None:
    # 1. Explicit camera action exceeding 85° elevation -> E_CAMERA_POLE
    pole_cfg = """
video: {length: 2s, fps: 24, size: 320x240, quality: low}
actions:
  fly_over_pole:
    steps:
      - {at: 0%, move: [0, 0, 0]}
      - {at: 100%, move: [0, 5.527647, 15.0]}
objects:
  cube:
    parts: {body: {shape: box, size: 1}}
camera: {view: front, shot: medium, look_at: cube}
story:
  - {camera: main, do: fly_over_pole, time: 0-2s}
output: out.mp4
"""
    with pytest.raises(Stage1Error) as exc_pole:
        compile_text(pole_cfg)
    assert exc_pole.value.items[0].code == "E_CAMERA_POLE"

    # 2. Static `top` camera attempting to move -> E_CAMERA_POLE
    top_move_cfg = """
video: {length: 2s, fps: 24, size: 320x240, quality: low}
actions:
  pan:
    steps:
      - {at: 0%, move: [0, 0, 0]}
      - {at: 100%, move: [2, 0, 0]}
objects:
  cube:
    parts: {body: {shape: box, size: 1}}
camera: {view: top, shot: medium, look_at: cube}
story:
  - {camera: main, do: pan, time: 0-2s}
output: out.mp4
"""
    with pytest.raises(Stage1Error) as exc_top:
        compile_text(top_move_cfg)
    assert exc_top.value.items[0].code == "E_CAMERA_POLE"

    # 3. `crane_up` clamps elevation safely at <= 85° instead of flipping
    clamped_crane = compile_text(
        """
video: {length: 2s, fps: 24, size: 320x240, quality: low}
objects:
  cube:
    parts: {body: {shape: box, size: 1}}
camera: {view: front, shot: medium, look_at: cube}
story:
  - {camera: main, do: "crane_up(500)", time: 0-2s}
output: out.mp4
"""
    )
    nodes = {n.id: n for n in clamped_crane.ir.objects}
    cam_loc = nodes["main"].transform.location
    tgt_loc = nodes["main.target"].transform.location
    z_trk = next(t for t in clamped_crane.ir.tracks if t.target.object == "main" and t.target.channel == "location.z")
    final_z = z_trk.keys[-1].value
    horiz = math.hypot(cam_loc[0] - tgt_loc[0], cam_loc[1] - tgt_loc[1])
    elev_deg = math.degrees(math.atan2(abs(final_z - tgt_loc[2]), horiz))
    assert elev_deg == pytest.approx(85.0, abs=0.05)


# ---------------------------------------------------------------------------
# Headless Blender P2 tests: Track To, DoF, lens_mm, cuts, and 0.1->0.2 parity
# ---------------------------------------------------------------------------


@requires_blender
def test_blender_p2_camera_nodes_cuts_dof_and_migration_parity(tmp_path: Path) -> None:
    cfg_path = tmp_path / "cine.yaml"
    cfg_path.write_text(
        """
video: {length: 2s, fps: 24, size: 320x240, quality: low, seed: 3}
objects:
  subject:
    position: center
    parts: {box_p: {shape: box, size: [0.8, 0.8, 0.8], color: red}}
cameras:
  cam_a:
    view: front
    shot: medium
    look_at: subject
    lens_mm: 35
    dof: {focus_on: subject, fstop: 2.8}
  cam_b:
    view: three_quarter
    shot: close
    look_at: subject
    lens_mm: 85
story:
  - {camera: cam_a, do: "rack_zoom(60)", time: 0-1s}
  - {cut: cam_b, at: 1s}
output: cine.mp4
""",
        encoding="utf-8",
    )
    compiled = compile_file(cfg_path, project_root=tmp_path)
    ir_path = tmp_path / "cine.ir.json"
    ir_path.write_text(compiled.ir_json, encoding="utf-8")

    probe = f"""
import json, sys
sys.path.insert(0, {str(BLENDER_SRC)!r})
import bpy
from engine_blender.build.scene_setup import build_scene_from_ir

with open({str(ir_path)!r}, "r", encoding="utf-8") as f:
    ir = json.load(f)

built = build_scene_from_ir(ir)
scene = built["scene"]
cam_a = built["objects"]["cam_a"]
cam_b = built["objects"]["cam_b"]

scene.frame_set(1)
bpy.context.view_layer.update()
lens_f0 = round(float(cam_a.data.lens), 4)

scene.frame_set(25)  # IR frame 24 (1s)
bpy.context.view_layer.update()
lens_f24 = round(float(cam_a.data.lens), 4)

markers = [(m.frame, m.camera.name if m.camera else None) for m in scene.timeline_markers]
result = {{
    "cam_a_constraints": [c.type for c in cam_a.constraints],
    "cam_a_dof": bool(cam_a.data.dof.use_dof),
    "cam_a_focus": cam_a.data.dof.focus_object.name if cam_a.data.dof.focus_object else None,
    "cam_a_fstop": round(float(cam_a.data.dof.aperture_fstop), 4),
    "lens_f0": lens_f0,
    "lens_f24": lens_f24,
    "markers": markers,
}}
print("P2_PROBE=" + json.dumps(result))
"""
    res = _run_blender_expr(probe)
    assert res.returncode == 0, res.stderr + "\n" + res.stdout
    marker = [ln for ln in res.stdout.splitlines() if ln.startswith("P2_PROBE=")]
    assert len(marker) == 1
    info = json.loads(marker[0][len("P2_PROBE=") :])

    assert info["cam_a_constraints"] == ["TRACK_TO"]
    assert info["cam_a_dof"] is True
    assert info["cam_a_focus"] == "subject"
    assert info["cam_a_fstop"] == pytest.approx(2.8)
    assert info["lens_f0"] == pytest.approx(35.0)
    assert info["lens_f24"] == pytest.approx(60.0)
    assert info["markers"] == [[1, "cam_a"], [25, "cam_b"]]

    # Section 23 exit criterion: a 0.1 IR migrates to 0.2 and renders identically
    ir_v1 = json.loads(json.dumps(SECTION_6_EXAMPLE_IR))
    ir_v1["output"]["preview"]["width"] = 160
    ir_v1["output"]["preview"]["height"] = 90
    ir_v1["output"]["preview"]["samples"] = 4

    ir_v2 = migrate_ir_dict(ir_v1, target_version="0.2.0")
    validate_ir_dict(ir_v2)

    p_v1 = tmp_path / "v1.ir.json"
    p_v2 = tmp_path / "v2.ir.json"
    p_v1.write_text(json.dumps(ir_v1), encoding="utf-8")
    p_v2.write_text(json.dumps(ir_v2), encoding="utf-8")

    out_v1 = tmp_path / "out_v1"
    out_v2 = tmp_path / "out_v2"

    rc1, err1, _, _ = run_blender_executor(
        json.dumps(ir_v1),
        mode="preview",
        out_dir=out_v1,
        project_root=tmp_path,
        frames="0-0",
    )
    rc2, err2, _, _ = run_blender_executor(
        json.dumps(ir_v2),
        mode="preview",
        out_dir=out_v2,
        project_root=tmp_path,
        frames="0-0",
    )
    assert rc1 == 0, err1
    assert rc2 == 0, err2

    png1 = sorted(out_v1.rglob("frame_000000.png"))[0]
    png2 = sorted(out_v2.rglob("frame_000000.png"))[0]
    assert _mean_normalized_pixel_diff(png1, png2) <= 0.005
