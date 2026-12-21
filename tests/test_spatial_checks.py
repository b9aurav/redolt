import json
from pathlib import Path
import time

import pytest

from engine_core.compile import compile_parsed
from engine_core.parse import parse_config_text
from engine_core.spatial_checks import analyze_compiled_scene, normalize_socket_path

REPO_ROOT = Path(__file__).resolve().parents[1]
PRELOAD_DIR = REPO_ROOT / "apps" / "studio" / "public" / "preload"

SPATIAL_CODES = frozenset(
    {
        "W_SHARED_ANCHOR",
        "W_OBJECT_OVERLAP",
        "W_OUT_OF_FRAME",
        "W_CAMERA_INSIDE_OBJECT",
    }
)


def _run_spatial(yaml_text: str, file_label: str = "scene.yaml", aabb_cache=None):
    parsed = parse_config_text(yaml_text, file_label=file_label)
    compiled = compile_parsed(
        parsed,
        target="threejs",
        project_root=PRELOAD_DIR,
        allow_preview_approximations=True,
    )
    ir_dict = json.loads(compiled.ir_json)
    return analyze_compiled_scene(
        ir_dict,
        raw_data=parsed.data,
        source_map=parsed.source_map,
        local_mesh_aabb_cache=aabb_cache,
    )


def test_normalize_socket_path():
    assert normalize_socket_path("console_deck.halo_emitter.bottom") == "console_deck.halo_emitter"
    assert normalize_socket_path("console_deck.halo_emitter.top") == "console_deck.halo_emitter"
    assert normalize_socket_path("console_deck.halo_emitter.right_edge") == "console_deck.halo_emitter"
    assert normalize_socket_path("console_deck.halo_emitter.center") == "console_deck.halo_emitter"


@pytest.mark.parametrize(
    "rel_path",
    [
        "audio_dial.yaml",
        "pedestal.yaml",
        "examples/demo_showcase.yaml",
        "examples/owl_and_plant_cinematic.yaml",
        "examples/showcase_phone_v2.yaml",
        "examples/showcase_robot.yaml",
    ],
)
def test_bundled_parametric_scenes_zero_spatial_warnings(rel_path: str):
    scene_path = PRELOAD_DIR / rel_path
    result = _run_spatial(scene_path.read_text(encoding="utf-8"), file_label=scene_path.name)
    codes = [w["code"] for w in result["warnings"] if w["code"] in SPATIAL_CODES]
    assert codes == []
    summary = result["spatial_summary"]
    assert len(summary["objects"]) >= 1
    assert len(summary["cameras"]) >= 1
    for cam in summary["cameras"]:
        assert cam["in_frame"] == "full"


@pytest.mark.parametrize(
    "rel_path",
    [
        "examples/rocket_launch.yaml",
        "examples/zen_courtyard.yaml",
    ],
)
def test_bundled_diorama_scenes_zero_anchor_and_camera_false_positives(rel_path: str):
    scene_path = PRELOAD_DIR / rel_path
    result = _run_spatial(scene_path.read_text(encoding="utf-8"), file_label=scene_path.name)
    cam_or_anchor = [
        w["code"]
        for w in result["warnings"]
        if w["code"] in {"W_SHARED_ANCHOR", "W_OUT_OF_FRAME", "W_CAMERA_INSIDE_OBJECT"}
    ]
    assert cam_or_anchor == []


def test_three_dials_on_same_socket_triggers_shared_anchor_and_overlap():
    yaml_text = """
import: [models/audio_console.model.yaml, models/audio_dial.model.yaml]
video: {length: 2s, fps: 24, size: 1280x720, quality: low}
objects:
  console_deck:
    use: audio_console
    position: center
  dial_a:
    use: audio_dial
    attach_to: console_deck.halo_emitter.bottom
  dial_b:
    use: audio_dial
    attach_to: console_deck.halo_emitter.top
  dial_c:
    use: audio_dial
    attach_to: console_deck.halo_emitter.right_edge
camera: {view: three_quarter, shot: medium, fit: box, look_at: console_deck}
output: out.mp4
"""
    result = _run_spatial(yaml_text, file_label="three_dials.yaml")
    codes = {w["code"] for w in result["warnings"]}
    assert "W_SHARED_ANCHOR" in codes
    assert "W_OBJECT_OVERLAP" in codes
    anchor_warn = next(w for w in result["warnings"] if w["code"] == "W_SHARED_ANCHOR")
    assert "console_deck.halo_emitter" in anchor_warn["message"]
    assert all(name in anchor_warn["message"] for name in ("dial_a", "dial_b", "dial_c"))


def test_sibling_primitive_overlap_and_flush_tolerance():
    overlapping = """
video: {length: 2s, fps: 24, size: 1280x720, quality: low}
objects:
  box_a:
    position: [0.0, 0.0, 0.0]
    parts:
      p: {shape: box, size: [1.0, 1.0, 1.0]}
  box_b:
    position: [0.5, 0.0, 0.0]
    parts:
      p: {shape: box, size: [1.0, 1.0, 1.0]}
camera: {view: front, shot: medium, look_at: box_a}
output: out.mp4
"""
    res_overlap = _run_spatial(overlapping, file_label="overlap.yaml")
    overlap_warns = [w for w in res_overlap["warnings"] if w["code"] == "W_OBJECT_OVERLAP"]
    assert len(overlap_warns) == 1
    assert "50.0%" in overlap_warns[0]["message"]
    assert "box_a" in overlap_warns[0]["message"] and "box_b" in overlap_warns[0]["message"]

    flush_stacked = """
video: {length: 2s, fps: 24, size: 1280x720, quality: low}
objects:
  box_a:
    position: [0.0, 0.0, 0.0]
    parts:
      p: {shape: box, size: [1.0, 1.0, 1.0]}
  box_b:
    position: [0.0, 0.0, 1.0]
    parts:
      p: {shape: box, size: [1.0, 1.0, 1.0]}
camera: {view: three_quarter, shot: medium}
output: out.mp4
"""
    res_flush = _run_spatial(flush_stacked, file_label="flush.yaml")
    assert [w for w in res_flush["warnings"] if w["code"] in SPATIAL_CODES] == []


def test_camera_out_of_frame_and_inside_object_warnings():
    out_of_frame = """
video: {length: 2s, fps: 24, size: 1280x720, quality: low}
objects:
  cube:
    position: [0.0, 0.0, 0.0]
    parts:
      p: {shape: box, size: [0.2, 0.2, 0.2]}
camera: {view: front, shot: close, look_at: [10.0, 10.0, 0.0]}
output: out.mp4
"""
    res_oof = _run_spatial(out_of_frame, file_label="oof.yaml")
    oof_warns = [w for w in res_oof["warnings"] if w["code"] == "W_OUT_OF_FRAME"]
    assert len(oof_warns) == 1
    assert res_oof["spatial_summary"]["cameras"][0]["in_frame"] == "outside"

    cam_inside = """
video: {length: 2s, fps: 24, size: 1280x720, quality: low}
objects:
  subject:
    position: [0.0, 0.0, 0.0]
    parts:
      p: {shape: box, size: [0.2, 0.2, 0.2]}
  enclosure:
    position: [0.0, 0.0, 0.0]
    parts:
      wall: {shape: box, size: [6.0, 6.0, 6.0]}
camera: {view: front, shot: close, look_at: subject}
output: out.mp4
"""
    res_inside = _run_spatial(cam_inside, file_label="inside.yaml")
    inside_warns = [w for w in res_inside["warnings"] if w["code"] == "W_CAMERA_INSIDE_OBJECT"]
    assert len(inside_warns) == 1
    assert "enclosure" in inside_warns[0]["message"]


def test_audio_dial_spatial_overhead_under_50ms():
    yaml_text = (PRELOAD_DIR / "audio_dial.yaml").read_text(encoding="utf-8")
    parsed = parse_config_text(yaml_text, file_label="audio_dial.yaml")
    compiled = compile_parsed(
        parsed,
        target="threejs",
        project_root=PRELOAD_DIR,
        allow_preview_approximations=True,
    )
    ir_dict = json.loads(compiled.ir_json)
    aabb_cache = {}

    t0 = time.perf_counter()
    analyze_compiled_scene(
        ir_dict,
        raw_data=parsed.data,
        source_map=parsed.source_map,
        local_mesh_aabb_cache=aabb_cache,
    )
    cold_ms = (time.perf_counter() - t0) * 1000.0

    t1 = time.perf_counter()
    analyze_compiled_scene(
        ir_dict,
        raw_data=parsed.data,
        source_map=parsed.source_map,
        local_mesh_aabb_cache=aabb_cache,
    )
    warm_ms = (time.perf_counter() - t1) * 1000.0

    assert warm_ms < 50.0, f"Expected warm overhead < 50 ms, got {warm_ms:.2f} ms (cold={cold_ms:.2f} ms)"
