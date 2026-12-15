"""P1 Batch 2 tests: PBR materials, presets, roughness noise, bevel/smooth shading, sky, AgX, and glare."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from engine_core.cli import main as cli_main
from engine_core.compile import compile_file, compile_text
from engine_core.errors import Stage1Error
from test_m1_executor import BLENDER_SRC, _read_png_dimensions, _run_blender_expr, requires_blender


def _write_minimal_radiance_hdr(path: Path, width: int = 8, height: int = 4) -> None:
    """Writes a tiny valid Radiance RGBE (.hdr) file for HDRI sky testing."""
    header = (
        b"#?RADIANCE\n"
        b"FORMAT=32-bit_rle_rgbe\n\n"
        + f"-Y {height} +X {width}\n".encode("ascii")
    )
    pixel = bytes([128, 140, 160, 128])
    body = pixel * (width * height)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header + body)


# ---------------------------------------------------------------------------
# Stage 1 P1 tests: material presets, PBR fields, shading, sky, AgX, glare
# ---------------------------------------------------------------------------


def test_p1_material_presets_and_overrides() -> None:
    cfg = """
video: {length: 2s, fps: 24, size: 640x480, quality: low, seed: 42}
objects:
  showcase:
    parts:
      metal_base: {shape: box, size: [1.0, 1.0, 0.2], material: brushed_metal}
      tinted_metal: {shape: box, size: [0.4, 0.4, 0.2], material: brushed_metal, color: "#D97724", roughness: 0.15, bevel: none}
      glass_dome: {shape: sphere, size: 0.4, material: glass}
      lamp: {shape: cylinder, size: [0.1, 0.1, 0.3], material: glow, smooth: false}
      pool: {shape: box, size: [2.0, 2.0, 0.05], material: water}
      rock: {shape: cone, size: [0.3, 0.3, 0.4], material: matte_stone}
output: out.mp4
"""
    compiled = compile_text(cfg)
    assert compiled.ir.ir_version == "0.2.0"
    assert set(compiled.ir.features) == {
        "camera_clip",
        "material_noise",
        "material_pbr",
        "shading_bevel",
    }

    nodes = {n.id: n for n in compiled.ir.objects}

    # brushed_metal defaults + SHA-256 derived seed + box default micro-bevel (Section 22.1, 22.2, 22.5)
    mb = nodes["showcase.metal_base"]
    assert mb.material is not None
    assert mb.material.metallic == pytest.approx(0.92)
    assert mb.material.roughness == pytest.approx(0.25)
    assert mb.material.roughness_variation is not None
    expected_seed = int.from_bytes(hashlib.sha256(b"42:showcase.metal_base").digest()[:4], "big")
    assert mb.material.roughness_variation.seed == expected_seed
    assert mb.shading is not None
    assert mb.shading.smooth is False
    assert mb.shading.bevel is not None
    assert mb.shading.bevel.width_m == pytest.approx(0.008)

    # tinted_metal overrides color + roughness + bevel: none
    tm = nodes["showcase.tinted_metal"]
    assert tm.material is not None
    assert tm.material.roughness == pytest.approx(0.15)
    assert tm.material.metallic == pytest.approx(0.92)
    assert tm.material.color[0] > tm.material.color[2]
    assert tm.shading is not None
    assert tm.shading.bevel is None

    # glass_dome -> transmission 1.0 + ior 1.45 + smooth default True
    gd = nodes["showcase.glass_dome"]
    assert gd.material is not None
    assert gd.material.transmission == pytest.approx(1.0)
    assert gd.material.ior == pytest.approx(1.45)
    assert gd.shading is not None and gd.shading.smooth is True

    # lamp -> emission + explicit smooth: false override
    lp = nodes["showcase.lamp"]
    assert lp.material is not None and lp.material.emission is not None
    assert lp.material.emission.strength == pytest.approx(4.0)
    assert lp.shading is not None and lp.shading.smooth is False

    # Unknown preset raises E_UNKNOWN_PRESET with suggestion
    with pytest.raises(Stage1Error) as exc_info:
        compile_text(
            """
video: {length: 1s, fps: 24, size: 320x240, quality: low}
objects:
  a:
    parts: {p: {shape: box, size: 1, material: brushed_metl}}
output: out.mp4
"""
        )
    assert exc_info.value.items[0].code == "E_UNKNOWN_PRESET"
    assert exc_info.value.items[0].hint is not None and "brushed_metal" in exc_info.value.items[0].hint


def test_p1_sky_color_management_and_glare_compilation(tmp_path: Path) -> None:
    hdr_path = tmp_path / "assets" / "studio.hdr"
    _write_minimal_radiance_hdr(hdr_path)

    cfg_hdri = tmp_path / "hdri_scene.yaml"
    cfg_hdri.write_text(
        """
video: {length: 1s, fps: 24, size: 320x240, quality: low}
objects:
  cube:
    parts: {body: {shape: box, size: 1, color: white}}
scene:
  sky: {type: hdri, asset: assets/studio.hdr, rotation: 90, strength: 1.5}
  color_management: {view_transform: AgX, look: "AgX - Medium High Contrast", exposure: 0.25}
post:
  glare: {type: fog_glow, threshold: 1.2, strength: 0.8, size: 8}
output: out.mp4
""",
        encoding="utf-8",
    )
    compiled_hdri = compile_file(cfg_hdri, project_root=tmp_path)
    assert compiled_hdri.ir.ir_version == "0.2.0"
    assert set(compiled_hdri.ir.features) == {
        "camera_clip",
        "color_management",
        "post_glare",
        "shading_bevel",
        "sky_hdri",
    }
    assert len(compiled_hdri.ir.assets) == 1
    assert compiled_hdri.ir.environment.sky is not None
    assert compiled_hdri.ir.environment.sky.type == "hdri"
    assert compiled_hdri.ir.environment.sky.strength == pytest.approx(1.5)
    assert compiled_hdri.ir.output.color_management is not None
    assert compiled_hdri.ir.output.color_management.view_transform == "AgX"
    assert compiled_hdri.ir.output.color_management.exposure == pytest.approx(0.25)
    assert compiled_hdri.ir.post is not None and compiled_hdri.ir.post.glare is not None
    assert compiled_hdri.ir.post.glare.type == "fog_glow"
    assert compiled_hdri.ir.post.glare.strength == pytest.approx(0.8)

    # Nishita sky compilation -> feature `sky_nishita`
    compiled_nishita = compile_text(
        """
video: {length: 1s, fps: 24, size: 320x240, quality: low}
objects:
  cube:
    parts: {body: {shape: box, size: 1, color: white}}
scene:
  sky: {type: nishita, sun_elevation: 35, sun_rotation: 120, air: 1.2, dust: 0.9}
output: out.mp4
"""
    )
    assert "sky_nishita" in compiled_nishita.ir.features
    assert compiled_nishita.ir.environment.sky is not None
    assert compiled_nishita.ir.environment.sky.type == "nishita"
    assert compiled_nishita.ir.environment.sky.air == pytest.approx(1.2)
    assert compiled_nishita.ir.environment.sky.dust == pytest.approx(0.9)


# ---------------------------------------------------------------------------
# Headless Blender P1 tests: PBR shader nodes, bevel/smooth, Nishita/HDRI, AgX, Glare
# ---------------------------------------------------------------------------


@requires_blender
def test_blender_p1_pbr_shading_sky_agx_and_glare(tmp_path: Path) -> None:
    hdr_path = tmp_path / "assets" / "studio.hdr"
    _write_minimal_radiance_hdr(hdr_path)

    cfg_path = tmp_path / "lookdev_full.yaml"
    cfg_path.write_text(
        """
video: {length: 1s, fps: 24, size: 320x240, quality: low, seed: 19}
objects:
  stage:
    parts:
      plinth: {shape: box, size: [1.5, 1.5, 0.2], material: brushed_metal}
      orb: {shape: sphere, size: 0.35, attach_to: plinth.top, material: glass}
      beacon: {shape: cylinder, size: [0.1, 0.1, 0.3], elevation: 0.2, offset: [0.4, 0.0], material: glow}
scene:
  floor: {color: "#1B1E24"}
  sky: {type: hdri, asset: assets/studio.hdr, rotation: 45, strength: 1.2}
  color_management: {view_transform: AgX, look: "None", exposure: 0.15}
post:
  glare: {type: fog_glow, threshold: 1.0, strength: 0.7, size: 7}
camera: {view: three_quarter, shot: medium, look_at: stage}
output: lookdev.mp4
""",
        encoding="utf-8",
    )
    compiled = compile_file(cfg_path, project_root=tmp_path)
    ir_path = tmp_path / "lookdev_full.ir.json"
    ir_path.write_text(compiled.ir_json, encoding="utf-8")

    probe = f"""
import json, sys
sys.path.insert(0, {str(BLENDER_SRC)!r})
import bpy
from engine_blender.build.scene_setup import build_scene_from_ir

with open({str(ir_path)!r}, "r", encoding="utf-8") as f:
    ir = json.load(f)

built = build_scene_from_ir(ir, project_root={str(tmp_path)!r})
scene = built["scene"]
plinth = built["objects"]["stage.plinth"]
orb = built["objects"]["stage.orb"]

plinth_mat = plinth.data.materials[0]
plinth_node_types = sorted(n.type for n in plinth_mat.node_tree.nodes)
orb_smooth = all(p.use_smooth for p in orb.data.polygons)
plinth_mods = [m.type for m in plinth.modifiers]

world_node_types = sorted(n.type for n in scene.world.node_tree.nodes)
comp_group = getattr(scene, "compositing_node_group", None)
comp_node_types = sorted(n.type for n in comp_group.nodes) if comp_group is not None else []

result = {{
    "plinth_node_types": plinth_node_types,
    "plinth_mods": plinth_mods,
    "orb_smooth": orb_smooth,
    "world_node_types": world_node_types,
    "view_transform": scene.view_settings.view_transform,
    "exposure": round(float(scene.view_settings.exposure), 4),
    "has_comp_group": comp_group is not None,
    "comp_node_types": comp_node_types,
}}
print("P1_PROBE=" + json.dumps(result))
"""
    res = _run_blender_expr(probe)
    assert res.returncode == 0, res.stderr + "\n" + res.stdout
    marker = [ln for ln in res.stdout.splitlines() if ln.startswith("P1_PROBE=")]
    assert len(marker) == 1
    info = json.loads(marker[0][len("P1_PROBE=") :])

    assert "TEX_NOISE" in info["plinth_node_types"]
    assert "MAP_RANGE" in info["plinth_node_types"]
    assert info["plinth_mods"] == ["BEVEL"]
    assert info["orb_smooth"] is True
    assert "TEX_ENVIRONMENT" in info["world_node_types"]
    assert info["view_transform"] == "AgX"
    assert info["exposure"] == pytest.approx(0.15)
    assert info["has_comp_group"] is True
    assert "GLARE" in info["comp_node_types"]

    # End-to-end single-frame render with AgX + Glare + HDRI + PBR succeeds
    out_dir = tmp_path / "render_out"
    rc = cli_main(["preview", str(cfg_path), "--frame", "0", "--out", str(out_dir)])
    assert rc == 0
    rendered_png = out_dir / "lookdev" / "frame_000000.png"
    assert rendered_png.is_file()
    assert _read_png_dimensions(rendered_png) == (160, 120)
