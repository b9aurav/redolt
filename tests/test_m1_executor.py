"""M1 tests: Stage 2 headless Blender executor, primitives, tracks, and render smoke tests."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys

import pytest

from engine_ir.branding import env
from test_m0_ir_schema import SECTION_6_EXAMPLE_IR

REPO_ROOT = Path(__file__).resolve().parent.parent
BLENDER_SRC = REPO_ROOT / "packages" / "engine_blender" / "src"
WORKER_PY = BLENDER_SRC / "engine_blender" / "worker.py"

if str(BLENDER_SRC) not in sys.path:
    sys.path.insert(0, str(BLENDER_SRC))

from engine_blender.build.errors import EngineBlenderError
from engine_blender.build.primitives import ir_frame_to_blender
from engine_blender.build.render import (
    configure_render_format,
    parse_frame_slice,
    resolve_output_target,
    resolve_render_engine,
)
from engine_blender.build.scene_setup import validate_ir_envelope


def _find_blender() -> str | None:
    return env("BLENDER_BIN") or shutil.which("blender")


BLENDER_BIN = _find_blender()
requires_blender = pytest.mark.skipif(BLENDER_BIN is None, reason="blender binary not installed")


def _run_blender_expr(expr: str) -> subprocess.CompletedProcess[str]:
    assert BLENDER_BIN is not None
    return subprocess.run(
        [BLENDER_BIN, "--factory-startup", "-b", "--python-exit-code", "1", "--python-expr", expr],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )


def _run_worker(ir_path: Path, out_dir: Path, mode: str = "preview", frames: str | None = None) -> subprocess.CompletedProcess[str]:
    assert BLENDER_BIN is not None
    cmd = [
        BLENDER_BIN,
        "--factory-startup",
        "-b",
        "-P",
        str(WORKER_PY),
        "--",
        "--ir",
        str(ir_path),
        "--mode",
        mode,
        "--out",
        str(out_dir),
    ]
    if frames is not None:
        cmd.extend(["--frames", frames])
    return subprocess.run(cmd, cwd=str(REPO_ROOT), capture_output=True, text=True, check=False)


def _read_png_dimensions(png_path: Path) -> tuple[int, int]:
    data = png_path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", f"Not a PNG: {png_path}"
    assert data[12:16] == b"IHDR"
    width, height = struct.unpack(">II", data[16:24])
    return width, height


# ---------------------------------------------------------------------------
# Pure-Python Stage 2 unit & negative tests (no Blender required)
# ---------------------------------------------------------------------------


def test_ir_frame_to_blender_offset() -> None:
    assert ir_frame_to_blender(0) == 1
    assert ir_frame_to_blender(24) == 25
    assert ir_frame_to_blender(192) == 193


def test_resolve_output_target_sandbox(tmp_path: Path) -> None:
    safe = resolve_output_target(str(tmp_path), "video.mp4")
    assert safe == os.path.realpath(tmp_path / "video.mp4")

    for bad in ("/abs/out.mp4", "../escape.mp4", "sub/../../escape.mp4", "a\\b.mp4", "", "."):
        with pytest.raises(ValueError):
            resolve_output_target(str(tmp_path), bad)


def test_parse_frame_slice() -> None:
    assert parse_frame_slice(None, 0, 192) == (0, 192)
    assert parse_frame_slice("40-41", 0, 192) == (40, 41)
    for bad in ("40", "10-5", "-1-5", "a-b"):
        with pytest.raises(EngineBlenderError) as exc_info:
            parse_frame_slice(bad, 0, 192)
        assert exc_info.value.code == "X_BUILD_FAILED"


def test_validate_ir_envelope_negative_codes() -> None:
    bad_ver = copy.deepcopy(SECTION_6_EXAMPLE_IR)
    bad_ver["ir_version"] = "1.0.0"
    with pytest.raises(EngineBlenderError) as exc_ver:
        validate_ir_envelope(bad_ver)
    assert exc_ver.value.code == "X_IR_VERSION"

    bad_kind = copy.deepcopy(SECTION_6_EXAMPLE_IR)
    bad_kind["objects"][0]["geometry"] = {"kind": "nurbs"}
    with pytest.raises(EngineBlenderError) as exc_kind:
        validate_ir_envelope(bad_kind)
    assert exc_kind.value.code == "X_UNKNOWN_KIND"
    assert exc_kind.value.src == bad_kind["objects"][0]["src"]

    bad_ch = copy.deepcopy(SECTION_6_EXAMPLE_IR)
    bad_ch["tracks"][0]["target"]["channel"] = "light.energy"
    with pytest.raises(EngineBlenderError) as exc_ch:
        validate_ir_envelope(bad_ch)
    assert exc_ch.value.code == "X_UNKNOWN_CHANNEL"
    assert exc_ch.value.src == bad_ch["tracks"][0]["src"]


def test_encoder_unavailable_guard() -> None:
    class _FakeEnumItem:
        def __init__(self, identifier: str) -> None:
            self.identifier = identifier

    class _FakeProp:
        def __init__(self, items: list[str]) -> None:
            self.enum_items = [_FakeEnumItem(i) for i in items]

    class _FakeRNA:
        def __init__(self, props: dict[str, list[str]]) -> None:
            self.properties = {k: _FakeProp(v) for k, v in props.items()}

    class _FakeImgSettings:
        media_type = "IMAGE"
        file_format = "PNG"
        bl_rna = _FakeRNA({"media_type": ["IMAGE"], "file_format": ["PNG"]})

    class _FakeRender:
        image_settings = _FakeImgSettings()

    class _FakeScene:
        render = _FakeRender()

    with pytest.raises(EngineBlenderError) as exc_info:
        configure_render_format(_FakeScene(), "mp4")
    assert exc_info.value.code == "X_ENCODER_UNAVAILABLE"


def test_resolve_render_engine_dynamic_enum_matching() -> None:
    class _FakeEnumItem:
        def __init__(self, identifier: str, name: str) -> None:
            self.identifier = identifier
            self.name = name

    class _FakeProp:
        def __init__(self, items: list[tuple[str, str]]) -> None:
            self.enum_items = [_FakeEnumItem(i, n) for i, n in items]

    class _FakeRNA:
        def __init__(self, items: list[tuple[str, str]]) -> None:
            self.properties = {"engine": _FakeProp(items)}

    class _FakeRender:
        def __init__(self, items: list[tuple[str, str]]) -> None:
            self.bl_rna = _FakeRNA(items)

    class _FakeScene:
        def __init__(self, items: list[tuple[str, str]]) -> None:
            self.render = _FakeRender(items)

    s_all = _FakeScene(
        [
            ("BLENDER_EEVEE_NEXT", "EEVEE"),
            ("BLENDER_WORKBENCH_NEXT", "Workbench"),
            ("CYCLES_RENDER", "Cycles"),
        ]
    )
    assert resolve_render_engine(s_all, "fast") == "BLENDER_WORKBENCH_NEXT"
    assert resolve_render_engine(s_all, "quality") == "CYCLES_RENDER"

    s_eevee_only = _FakeScene([("BLENDER_EEVEE", "EEVEE")])
    assert resolve_render_engine(s_eevee_only, "fast") == "BLENDER_EEVEE"
    assert resolve_render_engine(s_eevee_only, "quality") == "BLENDER_EEVEE"


def test_worker_cli_reports_structured_engine_error(tmp_path: Path) -> None:
    bad = copy.deepcopy(SECTION_6_EXAMPLE_IR)
    bad["tracks"][0]["target"]["channel"] = "modifiers.bend"
    ir_path = tmp_path / "bad_ir.json"
    ir_path.write_text(json.dumps(bad), encoding="utf-8")

    res = subprocess.run(
        [sys.executable, str(WORKER_PY), "--ir", str(ir_path), "--out", str(tmp_path)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 3
    err_lines = [ln for ln in res.stderr.splitlines() if ln.startswith("ENGINE_ERROR ")]
    assert len(err_lines) == 1
    payload = json.loads(err_lines[0][len("ENGINE_ERROR ") :])
    assert payload["code"] == "X_UNKNOWN_CHANNEL"
    assert payload["src"] == bad["tracks"][0]["src"]


# ---------------------------------------------------------------------------
# Headless Blender executor & render smoke tests
# ---------------------------------------------------------------------------


@requires_blender
def test_executor_builds_section_6_scene_accurately(tmp_path: Path) -> None:
    ir_path = tmp_path / "scene_ir.json"
    ir_path.write_text(json.dumps(SECTION_6_EXAMPLE_IR), encoding="utf-8")

    probe_code = f"""
import json, sys
sys.path.insert(0, {str(BLENDER_SRC)!r})
import bpy
from engine_blender.build.scene_setup import build_scene_from_ir
from engine_blender.build.tracks import find_fcurve

with open({str(ir_path)!r}, "r", encoding="utf-8") as f:
    ir = json.load(f)

built = build_scene_from_ir(ir)
scene = built["scene"]

# Sample ball.location.z across frames
samples = {{}}
for ir_f in (0, 24, 32, 40, 56, 120):
    scene.frame_set(ir_f + 1)
    bpy.context.view_layer.update()
    ball = built["objects"]["ball"]
    ball_body = built["objects"]["ball.body"]
    samples[str(ir_f)] = {{
        "ball_local": list(ball.location),
        "ball_world": list(ball.matrix_world.translation),
        "ball_body_world": list(ball_body.matrix_world.translation),
    }}

scene.frame_set(1)
bpy.context.view_layer.update()
table = built["objects"]["table"]
table_top = built["objects"]["table.top"]
ball = built["objects"]["ball"]
ball_body = built["objects"]["ball.body"]

fc = find_fcurve(ball.animation_data, "location", 2)
kf_frames = [int(round(kp.co.x)) for kp in fc.keyframe_points] if fc else []

floor_obj = bpy.data.objects.get("engine_floor")
floor_zs = [v.co.z for v in floor_obj.data.vertices] if floor_obj else []

out = {{
    "scene_object_count": len(scene.objects),
    "ir_object_count": len(built["objects"]),
    "fps": scene.render.fps,
    "frame_start": scene.frame_start,
    "frame_end": scene.frame_end,
    "table_loc": list(table.location),
    "table_top_loc": list(table_top.location),
    "table_top_parent": table_top.parent.name if table_top.parent else None,
    "ball_parent": ball.parent.name if ball.parent else None,
    "ball_body_loc": list(ball_body.location),
    "kf_count": len(kf_frames),
    "kf_frames": kf_frames,
    "samples": samples,
    "camera_loc": list(scene.camera.location),
    "camera_lens": scene.camera.data.lens,
    "light_count": len(built["lights"]),
    "light_type": built["lights"][0].data.type,
    "floor_zs": floor_zs,
}}
print("RESULT_JSON=" + json.dumps(out))
"""
    res = _run_blender_expr(probe_code)
    assert res.returncode == 0, res.stderr + "\n" + res.stdout
    marker = [ln for ln in res.stdout.splitlines() if ln.startswith("RESULT_JSON=")]
    assert len(marker) == 1, res.stdout
    data = json.loads(marker[0][len("RESULT_JSON=") :])

    assert data["scene_object_count"] == 7  # 4 IR nodes + camera + light + floor
    assert data["ir_object_count"] == 4
    assert data["fps"] == 24
    assert data["frame_start"] == 1
    assert data["frame_end"] == 193

    assert data["table_loc"] == pytest.approx([0.0, 0.0, 0.0], abs=1e-6)
    assert data["table_top_loc"] == pytest.approx([0.0, 0.0, 0.95], abs=1e-6)
    assert data["table_top_parent"] == "table"
    assert data["ball_parent"] == "table"
    assert data["ball_body_loc"] == pytest.approx([0.0, 0.0, 0.15], abs=1e-6)

    assert data["kf_count"] == 7
    assert data["kf_frames"] == [25, 41, 57, 73, 89, 105, 121]

    # Transforms at chosen frames
    assert data["samples"]["0"]["ball_local"] == pytest.approx([-0.5, 0.0, 1.0], abs=1e-5)
    assert data["samples"]["0"]["ball_body_world"] == pytest.approx([-0.5, 0.0, 1.15], abs=1e-5)
    assert data["samples"]["24"]["ball_local"] == pytest.approx([-0.5, 0.0, 1.0], abs=1e-5)
    assert data["samples"]["40"]["ball_local"] == pytest.approx([-0.5, 0.0, 1.8], abs=1e-5)
    assert data["samples"]["56"]["ball_local"] == pytest.approx([-0.5, 0.0, 1.0], abs=1e-5)
    assert data["samples"]["120"]["ball_local"] == pytest.approx([-0.5, 0.0, 1.0], abs=1e-5)
    # Midpoint of ease_out (frame 32 between 24 and 40) must be strictly above linear midpoint 1.4
    assert data["samples"]["32"]["ball_local"][2] > 1.45

    assert data["camera_loc"] == pytest.approx([0.0, -5.527647, 2.581128], abs=1e-5)
    assert data["camera_lens"] == pytest.approx(50.0, abs=1e-5)
    assert data["light_count"] == 1
    assert data["light_type"] == "SUN"
    assert data["floor_zs"] == pytest.approx([0.0, 0.0, 0.0, 0.0], abs=1e-6)


@requires_blender
def test_primitive_bboxes_match_analytic_extents(tmp_path: Path) -> None:
    ir = copy.deepcopy(SECTION_6_EXAMPLE_IR)
    ir["tracks"] = []
    ir["objects"] = [
        {
            "id": "p_box",
            "src": {"file": "t.yaml", "line": 1, "column": 1, "yaml_path": "objects.p_box"},
            "parent": None,
            "attach": None,
            "pivot": None,
            "geometry": {"kind": "primitive", "shape": "box", "size": [2.0, 1.0, 0.1], "segments": 2},
            "material": {"color": [1.0, 0.0, 0.0, 1.0], "roughness": 0.5, "metallic": 0.0},
            "deform": {},
            "transform": {"location": [0, 0, 0], "rotation_euler": [0, 0, 0], "rotation_order": "XYZ", "scale": [1, 1, 1]},
        },
        {
            "id": "p_sphere",
            "src": {"file": "t.yaml", "line": 2, "column": 1, "yaml_path": "objects.p_sphere"},
            "parent": None,
            "attach": None,
            "pivot": None,
            "geometry": {"kind": "primitive", "shape": "sphere", "size": [0.3, 0.5, 0.7], "segments": 32},
            "material": {"color": [0.0, 1.0, 0.0, 1.0], "roughness": 0.5, "metallic": 0.0},
            "deform": {},
            "transform": {"location": [0, 0, 0], "rotation_euler": [0, 0, 0], "rotation_order": "XYZ", "scale": [1, 1, 1]},
        },
        {
            "id": "p_cyl",
            "src": {"file": "t.yaml", "line": 3, "column": 1, "yaml_path": "objects.p_cyl"},
            "parent": None,
            "attach": None,
            "pivot": None,
            "geometry": {"kind": "primitive", "shape": "cylinder", "size": [0.4, 0.6, 1.2], "segments": 32},
            "material": {"color": [0.0, 0.0, 1.0, 1.0], "roughness": 0.5, "metallic": 0.0},
            "deform": {},
            "transform": {"location": [0, 0, 0], "rotation_euler": [0, 0, 0], "rotation_order": "XYZ", "scale": [1, 1, 1]},
        },
        {
            "id": "p_cone",
            "src": {"file": "t.yaml", "line": 4, "column": 1, "yaml_path": "objects.p_cone"},
            "parent": None,
            "attach": None,
            "pivot": None,
            "geometry": {"kind": "primitive", "shape": "cone", "size": [0.8, 0.6, 0.9], "segments": 32},
            "material": {"color": [1.0, 1.0, 0.0, 1.0], "roughness": 0.5, "metallic": 0.0},
            "deform": {},
            "transform": {"location": [0, 0, 0], "rotation_euler": [0, 0, 0], "rotation_order": "XYZ", "scale": [1, 1, 1]},
        },
    ]
    ir_path = tmp_path / "prims.json"
    ir_path.write_text(json.dumps(ir), encoding="utf-8")

    probe_code = f"""
import json, sys
sys.path.insert(0, {str(BLENDER_SRC)!r})
from engine_blender.build.scene_setup import build_scene_from_ir

with open({str(ir_path)!r}, "r", encoding="utf-8") as f:
    ir = json.load(f)
built = build_scene_from_ir(ir)
bboxes = {{}}
for oid in ("p_box", "p_sphere", "p_cyl", "p_cone"):
    me = built["objects"][oid].data
    xs = [v.co.x for v in me.vertices]
    ys = [v.co.y for v in me.vertices]
    zs = [v.co.z for v in me.vertices]
    bboxes[oid] = [[min(xs), max(xs)], [min(ys), max(ys)], [min(zs), max(zs)]]
print("BBOX_JSON=" + json.dumps(bboxes))
"""
    res = _run_blender_expr(probe_code)
    assert res.returncode == 0, res.stderr + "\n" + res.stdout
    marker = [ln for ln in res.stdout.splitlines() if ln.startswith("BBOX_JSON=")]
    assert len(marker) == 1
    bboxes = json.loads(marker[0][len("BBOX_JSON=") :])

    expected_sizes = {
        "p_box": (2.0, 1.0, 0.1),
        "p_sphere": (0.3, 0.5, 0.7),
        "p_cyl": (0.4, 0.6, 1.2),
        "p_cone": (0.8, 0.6, 0.9),
    }
    for oid, (sx, sy, sz) in expected_sizes.items():
        assert bboxes[oid][0] == pytest.approx([-sx / 2, sx / 2], abs=1e-5)
        assert bboxes[oid][1] == pytest.approx([-sy / 2, sy / 2], abs=1e-5)
        assert bboxes[oid][2] == pytest.approx([-sz / 2, sz / 2], abs=1e-5)


@requires_blender
def test_render_smoke_two_frames_and_mp4(tmp_path: Path) -> None:
    ir_path = tmp_path / "scene_ir.json"
    ir_path.write_text(json.dumps(SECTION_6_EXAMPLE_IR), encoding="utf-8")

    res = _run_worker(ir_path, tmp_path, mode="preview", frames="39-40")
    assert res.returncode == 0, res.stderr + "\n" + res.stdout

    f39 = tmp_path / "video" / "frame_000039.png"
    f40 = tmp_path / "video" / "frame_000040.png"
    assert f39.is_file()
    assert f40.is_file()
    assert _read_png_dimensions(f39) == (960, 540)
    assert _read_png_dimensions(f40) == (960, 540)
    assert f39.stat().st_size > 1000
    assert f40.stat().st_size > 1000
    assert f39.read_bytes() != f40.read_bytes()

    # Short MP4 render via built-in FFMPEG encoder
    mp4_ir = copy.deepcopy(SECTION_6_EXAMPLE_IR)
    mp4_ir["video"]["frame_end"] = 2
    mp4_ir["output"]["frame_end"] = 2
    mp4_ir["output"]["preview"]["width"] = 160
    mp4_ir["output"]["preview"]["height"] = 90
    mp4_ir["output"]["preview"]["samples"] = 4
    mp4_ir["tracks"] = []
    mp4_ir_path = tmp_path / "mp4_ir.json"
    mp4_ir_path.write_text(json.dumps(mp4_ir), encoding="utf-8")

    mp4_res = _run_worker(mp4_ir_path, tmp_path, mode="preview")
    assert mp4_res.returncode == 0, mp4_res.stderr + "\n" + mp4_res.stdout
    mp4_file = tmp_path / "video.mp4"
    assert mp4_file.is_file()
    assert mp4_file.stat().st_size > 0


@requires_blender
def test_executor_negative_keyframe_mismatch_and_asset_stub(tmp_path: Path) -> None:
    # Duplicate frame in IR track triggers X_KEYFRAME_MISMATCH
    dup_ir = copy.deepcopy(SECTION_6_EXAMPLE_IR)
    dup_ir["tracks"][0]["keys"] = [
        {"frame": 10, "value": 1.0, "easing": "linear"},
        {"frame": 10, "value": 2.0, "easing": "linear"},
    ]
    dup_path = tmp_path / "dup.json"
    dup_path.write_text(json.dumps(dup_ir), encoding="utf-8")
    res_dup = _run_worker(dup_path, tmp_path, mode="preview", frames="0-0")
    assert res_dup.returncode == 3
    err_lines = [ln for ln in res_dup.stderr.splitlines() if ln.startswith("ENGINE_ERROR ")]
    assert len(err_lines) == 1
    assert json.loads(err_lines[0][len("ENGINE_ERROR ") :])["code"] == "X_KEYFRAME_MISMATCH"

    # Asset geometry triggers X_ASSET_IMPORT_FAILED before M6
    asset_ir = copy.deepcopy(SECTION_6_EXAMPLE_IR)
    asset_ir["objects"].append(
        {
            "id": "car",
            "src": {"file": "v.yaml", "line": 99, "column": 1, "yaml_path": "objects.car"},
            "parent": None,
            "attach": None,
            "pivot": None,
            "geometry": {"kind": "asset", "asset_id": "car_glb"},
            "material": None,
            "deform": {},
            "transform": {"location": [0, 0, 0], "rotation_euler": [0, 0, 0], "rotation_order": "XYZ", "scale": [1, 1, 1]},
        }
    )
    asset_path = tmp_path / "asset.json"
    asset_path.write_text(json.dumps(asset_ir), encoding="utf-8")
    res_asset = _run_worker(asset_path, tmp_path, mode="preview", frames="0-0")
    assert res_asset.returncode == 3
    err_lines2 = [ln for ln in res_asset.stderr.splitlines() if ln.startswith("ENGINE_ERROR ")]
    assert len(err_lines2) == 1
    assert json.loads(err_lines2[0][len("ENGINE_ERROR ") :])["code"] == "X_ASSET_IMPORT_FAILED"


def test_configure_cycles_quality_and_oidn_fallback() -> None:
    from engine_blender.build.render import configure_cycles_quality

    class _FakeCycles:
        def __init__(self) -> None:
            self.use_denoising = False
            self.denoiser = "NLM"
            self.denoising_input_passes = "RGB"
            self.caustics_reflective = True
            self.caustics_refractive = True
            self.sample_clamp_indirect = 0.0
            self.blur_glossy = 0.0
            self.filter_glossy = 0.0
            self.transmission_bounces = 4
            self.max_bounces = 4
            self.transparent_max_bounces = 4
            self.use_adaptive_sampling = False
            self.adaptive_threshold = 0.1

    class _FakeScene:
        def __init__(self) -> None:
            self.cycles = _FakeCycles()

    scn = _FakeScene()
    configure_cycles_quality(scn, {"denoise": None})
    c = scn.cycles
    assert c.use_denoising is True
    assert c.denoiser == "OPENIMAGEDENOISE"
    assert c.denoising_input_passes == "RGB_ALBEDO_NORMAL"
    assert c.caustics_reflective is False
    assert c.caustics_refractive is False
    assert c.sample_clamp_indirect == pytest.approx(10.0)
    assert c.blur_glossy == pytest.approx(1.0)
    assert c.filter_glossy == pytest.approx(1.0)
    assert c.transmission_bounces >= 8
    assert c.max_bounces >= 8
    assert c.transparent_max_bounces >= 8
    assert c.use_adaptive_sampling is True
    assert c.adaptive_threshold == pytest.approx(0.02)

    # Explicit denoise=False keeps denoising disabled while still configuring bounces/caustics
    scn2 = _FakeScene()
    configure_cycles_quality(scn2, {"denoise": False})
    assert scn2.cycles.use_denoising is False
    assert scn2.cycles.transmission_bounces >= 8

    # Headless build missing OPENIMAGEDENOISE enum item falls back cleanly without raising
    class _EnumItem:
        def __init__(self, ident: str) -> None:
            self.identifier = ident

    class _Prop:
        def __init__(self, items: list[str]) -> None:
            self.enum_items = [_EnumItem(i) for i in items]

    class _RNA:
        properties = {"denoiser": _Prop(["OPTIX"])}

    scn3 = _FakeScene()
    scn3.cycles.bl_rna = _RNA()  # type: ignore[attr-defined]
    configure_cycles_quality(scn3, None)
    assert scn3.cycles.denoiser == "NLM"


@requires_blender
def test_blender_floor_matte_defaults_and_cycles_oidn(tmp_path: Path) -> None:
    ir_with_floor = copy.deepcopy(SECTION_6_EXAMPLE_IR)
    ir_path = tmp_path / "floor_ir.json"
    ir_path.write_text(json.dumps(ir_with_floor), encoding="utf-8")

    probe = f"""
import json, sys
sys.path.insert(0, {str(BLENDER_SRC)!r})
from pathlib import Path
import bpy
from engine_blender.build.scene_setup import build_scene_from_ir
from engine_blender.build.render import configure_cycles_quality

ir = json.loads(Path({str(ir_path)!r}).read_text(encoding='utf-8'))
built = build_scene_from_ir(ir, project_root=None)
scn = built['scene']
scn.render.engine = 'CYCLES'
configure_cycles_quality(scn, ir['output']['final'])
floor_obj = bpy.data.objects.get('engine_floor')
bsdf = floor_obj.data.materials[0].node_tree.nodes['Principled BSDF']
print('FLOOR_CYCLES_OK', json.dumps({{
    'roughness': round(float(bsdf.inputs['Roughness'].default_value), 4),
    'metallic': round(float(bsdf.inputs['Metallic'].default_value), 4),
    'spec': round(float(bsdf.inputs['Specular IOR Level'].default_value), 4),
    'use_denoising': bool(scn.cycles.use_denoising),
    'denoiser': str(scn.cycles.denoiser),
    'passes': str(scn.cycles.denoising_input_passes),
    'trans_bounces': int(scn.cycles.transmission_bounces),
    'adaptive': bool(scn.cycles.use_adaptive_sampling),
}}))
"""
    res = _run_blender_expr(probe)
    assert res.returncode == 0, res.stderr + "\n" + res.stdout
    marker = [ln for ln in res.stdout.splitlines() if ln.startswith("FLOOR_CYCLES_OK ")]
    assert marker, res.stdout
    data = json.loads(marker[-1].split(" ", 1)[1])
    assert data["roughness"] == pytest.approx(0.82)
    assert data["metallic"] == pytest.approx(0.0)
    assert data["spec"] == pytest.approx(0.25)
    assert data["use_denoising"] is True
    assert data["denoiser"] == "OPENIMAGEDENOISE"
    assert data["passes"] == "RGB_ALBEDO_NORMAL"
    assert data["trans_bounces"] >= 8
    assert data["adaptive"] is True


def test_configure_eevee_quality_and_summary_logging() -> None:
    from engine_blender.build.render import configure_eevee_quality, format_render_summary

    class _FakeRT:
        def __init__(self) -> None:
            self.resolution_scale = "2"
            self.use_denoise = False
            self.denoise_spatial = False
            self.denoise_temporal = False
            self.denoise_bilateral = False
            self.screen_trace_quality = 0.25
            self.screen_trace_thickness = 0.1

    class _FakeEevee:
        def __init__(self) -> None:
            self.taa_render_samples = 16
            self.shadow_ray_count = 1
            self.shadow_step_count = 6
            self.shadow_resolution_scale = 0.5
            self.use_shadow_jitter_viewport = True
            self.use_raytracing = False
            self.ray_tracing_options = _FakeRT()

    class _FakeLightData:
        use_shadow_jitter = False

    class _FakeLightObj:
        type = "LIGHT"
        data = _FakeLightData()

    class _FakeScene:
        def __init__(self) -> None:
            self.eevee = _FakeEevee()
            self.objects = [_FakeLightObj()]

    scn_med = _FakeScene()
    med_ir = {"output": {"preview": {"samples": 16}, "final": {"samples": 64}}}
    n_med = configure_eevee_quality(scn_med, med_ir, med_ir["output"]["preview"])
    assert n_med == 64
    assert scn_med.eevee.taa_render_samples == 64
    assert scn_med.eevee.shadow_ray_count == 3
    assert scn_med.eevee.shadow_step_count == 8
    assert scn_med.eevee.shadow_resolution_scale == pytest.approx(1.0)
    assert scn_med.eevee.use_shadow_jitter_viewport is False
    assert scn_med.objects[0].data.use_shadow_jitter is True
    assert scn_med.eevee.use_raytracing is True
    rt = scn_med.eevee.ray_tracing_options
    assert rt.resolution_scale == "1"
    assert rt.use_denoise is True
    assert rt.denoise_spatial is True
    assert rt.denoise_temporal is True
    assert rt.denoise_bilateral is True
    assert rt.screen_trace_quality >= 0.5
    assert rt.screen_trace_thickness == pytest.approx(0.03)
    summary = format_render_summary(scn_med, "BLENDER_EEVEE")
    assert "engine=BLENDER_EEVEE" in summary
    assert "samples=64" in summary
    assert "raytracing=True" in summary
    assert "rt_res=1" in summary
    assert "shadow_rays=3" in summary

    # Low preset remains fast (16 samples, no full-res RT override)
    scn_low = _FakeScene()
    low_ir = {"output": {"preview": {"samples": 8}, "final": {"samples": 32}}}
    n_low = configure_eevee_quality(scn_low, low_ir, low_ir["output"]["preview"])
    assert 16 <= n_low <= 24
    assert scn_low.eevee.use_raytracing is False


@requires_blender
def test_blender_transmissive_material_blended_and_dual_outputs() -> None:
    probe = f"""
import json, sys
sys.path.insert(0, {str(BLENDER_SRC)!r})
import bpy
from engine_blender.build.materials import create_material

mat = create_material('test_glass', {{'color': [0.5, 0.7, 1.0, 1.0], 'roughness': 0.06, 'metallic': 0.05, 'transmission': 0.82, 'ior': 1.52}})
outputs = {{n.target: n.name for n in mat.node_tree.nodes if n.type == 'OUTPUT_MATERIAL'}}
c_bsdf = mat.node_tree.nodes['Principled BSDF']
e_bsdf = mat.node_tree.nodes['Principled BSDF EEVEE']
print('GLASS_MAT_OK', json.dumps({{
    'method': str(mat.surface_render_method),
    'rt_refract': bool(mat.use_raytrace_refraction),
    'bfc': bool(mat.use_backface_culling),
    'thick': str(mat.thickness_mode),
    'targets': sorted(outputs.keys()),
    'c_tx': round(float(c_bsdf.inputs['Transmission Weight'].default_value), 3),
    'e_tx': round(float(e_bsdf.inputs['Transmission Weight'].default_value), 3),
    'e_alpha': round(float(e_bsdf.inputs['Alpha'].default_value), 3),
}}))
"""
    res = _run_blender_expr(probe)
    assert res.returncode == 0, res.stderr + "\n" + res.stdout
    marker = [ln for ln in res.stdout.splitlines() if ln.startswith("GLASS_MAT_OK ")]
    assert marker, res.stdout
    data = json.loads(marker[-1].split(" ", 1)[1])
    assert data["method"] == "BLENDED"
    assert data["rt_refract"] is True
    assert data["bfc"] is True
    assert data["thick"] == "SLAB"
    assert data["targets"] == ["CYCLES", "EEVEE"]
    assert data["c_tx"] == pytest.approx(0.82)
    assert data["e_tx"] == pytest.approx(0.0)
    assert 0.2 <= data["e_alpha"] <= 0.6
