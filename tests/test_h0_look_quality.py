"""H0 tests: studio 3-point lighting, camera clip, PBR2 materials/presets, and decals (Section 29.3 & 29.11)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import struct
import zlib

import pytest

from engine_core.cli import main as cli_main
from engine_core.compile import compile_file, compile_text
from engine_core.errors import Stage1Error
from engine_core.executor import run_blender_executor
from test_m1_executor import BLENDER_SRC, _run_blender_expr, requires_blender
from test_p0_golden_images import _decode_png_rgb
from test_p1_parity import PARITY_MEAN_LUMINANCE_TOLERANCE, _mean_rec709_luminance

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures"


def _write_png_rgba(path: Path, width: int, height: int, rgba_fn) -> None:
    """Writes an uncompressed-filter-0 8-bit RGBA PNG using only the standard library."""
    raw_rows = bytearray()
    for y in range(height):
        raw_rows.append(0)  # filter type 0
        for x in range(width):
            r, g, b, a = rgba_fn(x, y)
            raw_rows.extend((r & 0xFF, g & 0xFF, b & 0xFF, a & 0xFF))

    def chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFF_FF_FF_FF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw_rows))
    png_bytes = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png_bytes)


def _write_minimal_jpeg(path: Path, width: int, height: int) -> None:
    """Writes a minimal valid JPEG header containing SOF0 dimensions for Stage 1 header parsing."""
    sof0 = struct.pack(">BHHB", 8, height, width, 1) + b"\x11\x00"
    sof0_seg = b"\xff\xc0" + struct.pack(">H", len(sof0) + 2) + sof0
    data = b"\xff\xd8" + sof0_seg + b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00\xff\xd9"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


# ---------------------------------------------------------------------------
# Stage 1 H0 tests: studio 3-point rig, material_pbr2, presets, decals
# ---------------------------------------------------------------------------


def test_h0_studio_preset_expands_to_three_lights() -> None:
    cfg = """
video: {length: 1s, fps: 24, size: 320x240, quality: low}
objects:
  cube:
    parts: {body: {shape: box, size: 1}}
scene: {light: studio}
output: out.mp4
"""
    compiled = compile_text(cfg)
    lights = compiled.ir.lights
    assert len(lights) == 3
    assert all(lt.preset == "studio" and lt.type == "SUN" for lt in lights)
    energies = [lt.energy for lt in lights]
    assert energies[0] > energies[1]
    assert energies[2] > energies[1]


def test_h0_material_pbr2_presets_overrides_and_model_parts(tmp_path: Path) -> None:
    model_path = tmp_path / "models" / "widget.model.yaml"
    model_path.parent.mkdir(parents=True, exist_ok=True)
    model_path.write_text(
        """
model: widget
model_version: 1.0.0
params:
  coat: {type: number, default: 0.7, min: 0.0, max: 1.0}
parts:
  body:
    op: rounded_box
    size: [0.1, 0.1, 0.05]
    radius: 0.005
    material: {color: "#335588", clearcoat: $coat, clearcoat_roughness: 0.1, bump: {strength: 0.08, scale: 15}}
""",
        encoding="utf-8",
    )

    scene_path = tmp_path / "scene.yaml"
    scene_path.write_text(
        """
import: [models/widget.model.yaml]
video: {length: 1s, fps: 24, size: 320x240, quality: low, seed: 7}
objects:
  prim:
    parts:
      ti: {shape: box, size: 0.2, material: brushed_titanium}
      al: {shape: box, size: 0.2, material: anodized_aluminum, offset: [0.5, 0]}
      rb: {shape: box, size: 0.2, material: rubber, offset: [1.0, 0]}
      cl: {shape: sphere, size: 0.2, material: clay, offset: [1.5, 0]}
      pm: {shape: box, size: 0.2, material: painted_metal, anisotropy_rotation: 0.25, subsurface: 0.1, offset: [2.0, 0]}
  w:
    use: widget
    position: [0, -0.5, 0]
output: out.mp4
""",
        encoding="utf-8",
    )
    compiled = compile_file(scene_path, project_root=tmp_path)
    assert compiled.ir.ir_version == "0.2.0"
    assert "material_pbr2" in compiled.ir.features

    nodes = {n.id: n for n in compiled.ir.objects}

    ti = nodes["prim.ti"].material
    assert ti is not None
    assert ti.metallic == pytest.approx(0.96)
    assert ti.anisotropy == pytest.approx(0.65)
    assert ti.anisotropy_rotation == pytest.approx(0.0)

    rb = nodes["prim.rb"].material
    assert rb is not None
    assert rb.sheen == pytest.approx(0.15)
    assert rb.bump is not None
    expected_seed = int.from_bytes(hashlib.sha256(b"7:prim.rb").digest()[:4], "big")
    assert rb.bump.seed == expected_seed
    assert rb.bump.strength == pytest.approx(0.06)

    cl = nodes["prim.cl"].material
    assert cl is not None and cl.bump is not None and cl.roughness_variation is not None

    pm = nodes["prim.pm"].material
    assert pm is not None
    assert pm.clearcoat == pytest.approx(0.85)
    assert pm.clearcoat_roughness == pytest.approx(0.08)
    assert pm.anisotropy_rotation == pytest.approx(0.25)
    assert pm.subsurface == pytest.approx(0.1)

    wb = nodes["w.body"].material
    assert wb is not None
    assert wb.clearcoat == pytest.approx(0.7)
    assert wb.clearcoat_roughness == pytest.approx(0.1)
    assert wb.bump is not None and wb.bump.strength == pytest.approx(0.08)


def test_h0_decal_compilation_png_jpeg_and_verify_exempt(tmp_path: Path) -> None:
    png_path = tmp_path / "assets" / "ui.png"
    jpg_path = tmp_path / "assets" / "badge.jpg"
    _write_png_rgba(png_path, 32, 16, lambda _x, _y: (40, 180, 255, 255))
    _write_minimal_jpeg(jpg_path, 64, 64)

    model_path = tmp_path / "models" / "panel.model.yaml"
    model_path.parent.mkdir(parents=True, exist_ok=True)
    model_path.write_text(
        """
model: panel
model_version: 1.0.0
parts:
  base:
    op: rounded_box
    size: [0.1, 0.02, 0.1]
    radius: 0.002
  screen:
    op: decal
    image: ../assets/ui.png
    size: [0.08, 0.08]
    facing: -y
    offset: [0, -0.01]
    elevation: 0.05
    emission_strength: 1.5
    roughness: 0.1
  sticker:
    op: decal
    image: ../assets/badge.jpg
    size: [0.02, 0.02]
    elevation: 0.1
""",
        encoding="utf-8",
    )

    scene_path = tmp_path / "scene.yaml"
    scene_path.write_text(
        """
import: [models/panel.model.yaml]
video: {length: 1s, fps: 24, size: 320x240, quality: low}
objects:
  p: {use: panel, position: center}
output: out.mp4
""",
        encoding="utf-8",
    )
    compiled = compile_file(scene_path, project_root=tmp_path)
    assert compiled.ir.ir_version == "0.2.0"
    assert "decal" in compiled.ir.features
    assert len(compiled.ir.assets) == 2

    nodes = {n.id: n for n in compiled.ir.objects}
    scr = nodes["p.screen"]
    assert scr.material is None and scr.shading is None
    assert scr.geometry.kind == "decal"
    assert scr.geometry.facing == "-y"
    assert scr.geometry.size == (0.08, 0.08)
    assert scr.geometry.emission_strength == pytest.approx(1.5)
    assert scr.geometry.roughness == pytest.approx(0.1)

    stk = nodes["p.sticker"]
    assert stk.geometry.kind == "decal"
    assert stk.geometry.facing == "+z"

    # CLI `check --verify-geometry` skips decal parts cleanly without failing
    rc = cli_main(["check", str(scene_path), "--verify-geometry"])
    assert rc == 0


def test_h0_decal_negative_validation(tmp_path: Path) -> None:
    def _run_model(decal_block: str) -> Stage1Error:
        mp = tmp_path / "models" / "bad.model.yaml"
        mp.parent.mkdir(parents=True, exist_ok=True)
        mp.write_text(f"model: bad\nmodel_version: 1.0.0\nparts:\n{decal_block}\n", encoding="utf-8")
        sp = tmp_path / "bad.yaml"
        sp.write_text(
            "import: [models/bad.model.yaml]\n"
            "video: {length: 1s, fps: 24, size: 320x240, quality: low}\n"
            "objects: {o: {use: bad}}\n"
            "output: out.mp4\n",
            encoding="utf-8",
        )
        with pytest.raises(Stage1Error) as exc_info:
            compile_file(sp, project_root=tmp_path)
        return exc_info.value

    # Missing image -> E_ASSET_MISSING
    err_missing = _run_model("  d:\n    op: decal\n    image: ../assets/does_not_exist.png\n    size: [0.1, 0.1]")
    assert err_missing.items[0].code == "E_ASSET_MISSING"

    # Path escape -> E_PATH_ESCAPE
    err_escape = _run_model("  d:\n    op: decal\n    image: ../../outside.png\n    size: [0.1, 0.1]")
    assert err_escape.items[0].code == "E_PATH_ESCAPE"

    # Oversized image (> 4096) -> E_LIMIT
    big_jpg = tmp_path / "assets" / "too_big.jpg"
    _write_minimal_jpeg(big_jpg, 5000, 100)
    err_big = _run_model("  d:\n    op: decal\n    image: ../assets/too_big.jpg\n    size: [0.1, 0.1]")
    assert err_big.items[0].code == "E_LIMIT"

    # > 16 decals -> E_LIMIT
    ok_jpg = tmp_path / "assets" / "ok.jpg"
    _write_minimal_jpeg(ok_jpg, 32, 32)
    many = "\n".join(
        f"  d{i}:\n    op: decal\n    image: ../assets/ok.jpg\n    size: [0.05, 0.05]" for i in range(17)
    )
    err_count = _run_model(many)
    assert err_count.items[0].code == "E_LIMIT"


# ---------------------------------------------------------------------------
# Blender Stage 2 H0 tests (acceptance per Section 29.11)
# ---------------------------------------------------------------------------


@requires_blender
def test_h0_camera_clip_close_small_object_renders_without_near_clip(tmp_path: Path) -> None:
    # 0.15 m object with close shot (~0.3 m framing distance) would clip under Blender's 0.1 m default near clip
    cfg = """
video: {length: 1s, fps: 24, size: 160x120, quality: low, seed: 1}
objects:
  tiny:
    parts:
      body: {shape: box, size: [0.07, 0.01, 0.15], color: "#FF4422"}
camera: {view: front, shot: close, look_at: tiny}
scene: {background: "#050608", light: studio}
output: out.mp4
"""
    compiled = compile_text(cfg)
    assert compiled.ir.camera is not None
    assert compiled.ir.camera.clip_start_m is not None
    assert compiled.ir.camera.clip_start_m < 0.02

    out_dir = tmp_path / "clip_render"
    rc, err, _, _ = run_blender_executor(
        compiled.ir_json,
        mode="preview",
        out_dir=out_dir,
        project_root=tmp_path,
        frames="0-0",
    )
    assert rc == 0, f"Close clip render failed: {err}"
    pngs = sorted(out_dir.rglob("frame_000000.png"))
    assert len(pngs) == 1
    w, h, rgb = _decode_png_rgb(pngs[0])
    assert (w, h) == (80, 60)
    # Center pixel should hit the bright red/orange box rather than background
    center_idx = ((h // 2) * w + (w // 2)) * 3
    assert rgb[center_idx] > 80


@requires_blender
def test_h0_material_pbr2_shader_nodes_and_renders(tmp_path: Path) -> None:
    cfg = """
video: {length: 1s, fps: 24, size: 160x120, quality: low, seed: 5}
objects:
  samples:
    parts:
      a: {shape: box, size: 0.4, material: brushed_titanium, offset: [-0.5, 0]}
      b: {shape: sphere, size: 0.4, material: clay, offset: [0.0, 0]}
      c: {shape: box, size: 0.4, material: painted_metal, subsurface: 0.2, offset: [0.5, 0]}
scene: {light: studio}
output: out.mp4
"""
    compiled = compile_text(cfg)
    ir_dict = json.loads(compiled.ir_json)
    ir_dict["output"]["preview"]["samples"] = 4
    ir_dict["output"]["final"]["samples"] = 8
    ir_json = json.dumps(ir_dict, sort_keys=True)

    for mode in ("preview", "final"):
        out_dir = tmp_path / mode
        rc, err, _, _ = run_blender_executor(ir_json, mode=mode, out_dir=out_dir, project_root=tmp_path, frames="0-0")
        assert rc == 0, f"PBR2 {mode} render failed: {err}"
        assert len(sorted(out_dir.rglob("frame_000000.png"))) == 1

    # Also verify Blender node tree wiring directly
    expr = f"""
import sys
sys.path.insert(0, {str(BLENDER_SRC)!r})
import bpy
from engine_blender.build.materials import create_material
mat = create_material('test_pbr2', {{
    'color': [0.5, 0.5, 0.5, 1.0],
    'roughness': 0.3,
    'metallic': 0.8,
    'anisotropy': 0.6,
    'anisotropy_rotation': 0.2,
    'clearcoat': 0.9,
    'clearcoat_roughness': 0.05,
    'sheen': 0.3,
    'subsurface': 0.1,
    'bump': {{'strength': 0.15, 'scale': 20.0, 'seed': 9}}
}})
nodes = mat.node_tree.nodes
bsdf = next(n for n in nodes if n.type == 'BSDF_PRINCIPLED')
assert abs(bsdf.inputs['Anisotropic'].default_value - 0.6) < 1e-5
assert abs(bsdf.inputs['Coat Weight'].default_value - 0.9) < 1e-5
assert abs(bsdf.inputs['Sheen Weight'].default_value - 0.3) < 1e-5
assert abs(bsdf.inputs['Subsurface Weight'].default_value - 0.1) < 1e-5
assert any(n.type == 'BUMP' for n in nodes)
"""
    proc = _run_blender_expr(expr)
    assert proc.returncode == 0, proc.stderr + proc.stdout


@requires_blender
def test_h0_decal_render_with_transparency_and_sha_error(tmp_path: Path) -> None:
    # Alpha-transparent PNG: bright green center square, alpha=0 border
    png_path = tmp_path / "assets" / "label.png"

    def _px(x: int, y: int) -> tuple[int, int, int, int]:
        if 8 <= x < 24 and 8 <= y < 24:
            return (30, 230, 80, 255)
        return (255, 0, 0, 0)

    _write_png_rgba(png_path, 32, 32, _px)

    model_path = tmp_path / "models" / "plate.model.yaml"
    model_path.parent.mkdir(parents=True, exist_ok=True)
    model_path.write_text(
        """
model: plate
model_version: 1.0.0
parts:
  backing:
    op: rounded_box
    size: [0.4, 0.02, 0.4]
    radius: 0.002
    elevation: 0
    material: {color: "#1a2040", roughness: 0.4}
  logo:
    op: decal
    image: ../assets/label.png
    size: [0.36, 0.36]
    facing: -y
    offset: [0, -0.01]
    elevation: 0.2
    emission_strength: 1.0
""",
        encoding="utf-8",
    )

    scene_path = tmp_path / "decal_scene.yaml"
    scene_path.write_text(
        """
import: [models/plate.model.yaml]
video: {length: 1s, fps: 24, size: 160x160, quality: low, seed: 1}
objects:
  pl: {use: plate, position: center}
camera: {view: front, shot: close, look_at: pl}
scene: {background: "#050505", light: studio}
output: out.mp4
""",
        encoding="utf-8",
    )
    compiled = compile_file(scene_path, project_root=tmp_path)
    ir_dict = json.loads(compiled.ir_json)
    ir_dict["output"]["preview"]["samples"] = 4
    ir_dict["output"]["final"]["samples"] = 8

    for mode in ("preview", "final"):
        out_dir = tmp_path / mode
        rc, err, _, _ = run_blender_executor(
            json.dumps(ir_dict, sort_keys=True),
            mode=mode,
            out_dir=out_dir,
            project_root=tmp_path,
            frames="0-0",
        )
        assert rc == 0, f"Decal {mode} render failed: {err}"
        pngs = sorted(out_dir.rglob("frame_000000.png"))
        assert len(pngs) == 1
        w, h, rgb = _decode_png_rgb(pngs[0])
        # Center of image hits opaque green square; near edge hits blue backing through alpha=0
        c_idx = ((h // 2) * w + (w // 2)) * 3
        assert rgb[c_idx + 1] > rgb[c_idx] and rgb[c_idx + 1] > 80

    # Tampered SHA-256 triggers X_DECAL_FAILED
    bad_ir = json.loads(compiled.ir_json)
    bad_ir["assets"][0]["sha256"] = "0" * 64
    rc_bad, err_bad, _, _ = run_blender_executor(
        json.dumps(bad_ir, sort_keys=True),
        mode="preview",
        out_dir=tmp_path / "bad_out",
        project_root=tmp_path,
        frames="0-0",
    )
    assert rc_bad != 0
    assert err_bad is not None and err_bad["code"] == "X_DECAL_FAILED"


@requires_blender
def test_h0_iphone_demo_luminance_acceptance(tmp_path: Path) -> None:
    yaml_path = FIXTURES_DIR / "iphone.yaml"
    compiled = compile_file(yaml_path, project_root=FIXTURES_DIR)
    assert len(compiled.ir.lights) == 3

    ir_dict = json.loads(compiled.ir_json)
    ir_dict["output"]["preview"]["width"] = 320
    ir_dict["output"]["preview"]["height"] = 180
    ir_dict["output"]["preview"]["samples"] = 8
    ir_dict["output"]["final"]["width"] = 320
    ir_dict["output"]["final"]["height"] = 180
    ir_dict["output"]["final"]["samples"] = 16
    test_ir_json = json.dumps(ir_dict, sort_keys=True)

    eevee_dir = tmp_path / "eevee"
    cycles_dir = tmp_path / "cycles"
    rc_p, err_p, _, _ = run_blender_executor(
        test_ir_json, mode="preview", out_dir=eevee_dir, project_root=FIXTURES_DIR, frames="0-0"
    )
    assert rc_p == 0, f"iphone preview failed: {err_p}"

    rc_f, err_f, _, _ = run_blender_executor(
        test_ir_json, mode="final", out_dir=cycles_dir, project_root=FIXTURES_DIR, frames="0-0"
    )
    assert rc_f == 0, f"iphone final failed: {err_f}"

    _, _, eluma = _mean_rec709_luminance(sorted(eevee_dir.rglob("frame_000000.png"))[0])
    _, _, cluma = _mean_rec709_luminance(sorted(cycles_dir.rglob("frame_000000.png"))[0])
    assert eluma > 0.02 and cluma > 0.02
    assert abs(eluma - cluma) <= PARITY_MEAN_LUMINANCE_TOLERANCE
