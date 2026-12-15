"""H3 tests: asset shape-key controls, material_override, sidecar compat, and Blender verification (Sections 9, 29.6, 29.11)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from engine_core.compile import compile_file
from engine_core.errors import Stage1Error
from engine_core.executor import run_blender_executor
from test_m1_executor import BLENDER_SRC, _run_blender_expr, requires_blender

REPO_ROOT = Path(__file__).resolve().parent.parent
INSPECT_SCRIPT = BLENDER_SRC / "engine_blender" / "tools" / "inspect_asset.py"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_dummy_asset_and_sidecar(
    root: Path,
    rel_asset: str = "assets/human.glb",
    shape_keys=None,
    materials=None,
) -> Path:
    asset_path = root / rel_asset
    asset_path.parent.mkdir(parents=True, exist_ok=True)
    asset_path.write_bytes(b"glTF-dummy-asset")
    sidecar = {
        "asset_id": asset_path.stem,
        "source": asset_path.name,
        "sha256": _sha256(asset_path),
        "blender_version": "5.3.0",
        "bbox": {"min": [-0.5, -0.5, 0.0], "max": [0.5, 0.5, 1.8]},
        "anchors": {"top": [0.0, 0.0, 1.8], "center": [0.0, 0.0, 0.9]},
        "segments": {"x": 16, "y": 16, "z": 32},
        "shape_keys": shape_keys if shape_keys is not None else [{"name": "smile", "min": -0.2, "max": 1.0}],
        "materials": materials if materials is not None else ["skin", "jacket"],
    }
    asset_path.with_suffix(".assetinfo.json").write_text(json.dumps(sidecar, indent=2), encoding="utf-8")
    return asset_path


# ---------------------------------------------------------------------------
# Stage 1 H3 tests: sidecar compat, validation, controls, material_override
# ---------------------------------------------------------------------------


def test_h3_shape_keys_legacy_and_object_sidecars_and_errors(tmp_path: Path) -> None:
    # Legacy string shape_keys -> treated as [0.0, 1.0]
    _write_dummy_asset_and_sidecar(tmp_path, "assets/legacy.glb", shape_keys=["smile"], materials=["skin"])
    cfg_ok = tmp_path / "legacy_ok.yaml"
    cfg_ok.write_text(
        """
video: {length: 2s, fps: 24, size: 320x240, quality: low}
objects:
  actor:
    parts:
      body:
        asset: assets/legacy.glb
        shape: {smile: 0.4}
        material_override:
          skin: {color: "#E8B49A", subsurface: 0.3, roughness: 0.5}
    controls:
      smile: {part: body, type: shape}
    states:
      neutral: {smile: 0.0}
      happy: {smile: 0.9}
story:
  - {object: actor, from: neutral, to: happy, time: 0-1s}
output: out.mp4
""",
        encoding="utf-8",
    )
    compiled = compile_file(cfg_ok, project_root=tmp_path)
    assert compiled.ir.ir_version == "0.2.0"
    assert {"shape_keys", "material_pbr2"}.issubset(set(compiled.ir.features))
    node = next(n for n in compiled.ir.objects if n.id == "actor.body")
    assert node.geometry.kind == "asset"
    assert node.geometry.shape_keys == {"smile": 0.4}
    assert node.geometry.material_overrides is not None
    assert "skin" in node.geometry.material_overrides
    assert node.geometry.material_overrides["skin"].subsurface == pytest.approx(0.3)
    assert len(compiled.ir.tracks) == 1
    assert compiled.ir.tracks[0].target.channel == "shape_key.smile"
    assert [k.value for k in compiled.ir.tracks[0].keys] == [0.0, 0.9]

    # Unknown static shape key -> E_UNKNOWN_SHAPE_KEY
    cfg_bad_sk = tmp_path / "bad_sk.yaml"
    cfg_bad_sk.write_text(
        """
video: {length: 1s, fps: 24, size: 320x240, quality: low}
objects:
  actor:
    parts: {body: {asset: assets/legacy.glb, shape: {smil: 0.5}}}
output: out.mp4
""",
        encoding="utf-8",
    )
    with pytest.raises(Stage1Error) as e_sk:
        compile_file(cfg_bad_sk, project_root=tmp_path)
    assert e_sk.value.items[0].code == "E_UNKNOWN_SHAPE_KEY"
    assert e_sk.value.items[0].hint is not None and "smile" in e_sk.value.items[0].hint

    # Out-of-range static shape key -> E_SHAPE_KEY_RANGE
    cfg_bad_range = tmp_path / "bad_range.yaml"
    cfg_bad_range.write_text(
        """
video: {length: 1s, fps: 24, size: 320x240, quality: low}
objects:
  actor:
    parts: {body: {asset: assets/legacy.glb, shape: {smile: 1.5}}}
output: out.mp4
""",
        encoding="utf-8",
    )
    with pytest.raises(Stage1Error) as e_rng:
        compile_file(cfg_bad_range, project_root=tmp_path)
    assert e_rng.value.items[0].code == "E_SHAPE_KEY_RANGE"

    # Object sidecar with custom [-0.2, 1.0] range + state transition out of range -> E_SHAPE_KEY_RANGE
    _write_dummy_asset_and_sidecar(
        tmp_path,
        "assets/custom.glb",
        shape_keys=[{"name": "SmileKey", "min": -0.2, "max": 1.0}],
        materials=["skin", "coat"],
    )
    cfg_state_range = tmp_path / "bad_state_range.yaml"
    cfg_state_range.write_text(
        """
video: {length: 1s, fps: 24, size: 320x240, quality: low}
objects:
  actor:
    parts: {body: {asset: assets/custom.glb}}
    controls: {grin: {part: body, type: shape, key: SmileKey}}
    states: {over: {grin: -0.5}}
story:
  - {object: actor, to: over, time: 0-1s}
output: out.mp4
""",
        encoding="utf-8",
    )
    with pytest.raises(Stage1Error) as e_sr:
        compile_file(cfg_state_range, project_root=tmp_path)
    assert e_sr.value.items[0].code == "E_SHAPE_KEY_RANGE"

    # Unknown material_override slot -> E_UNKNOWN_MATERIAL_SLOT
    cfg_bad_slot = tmp_path / "bad_slot.yaml"
    cfg_bad_slot.write_text(
        """
video: {length: 1s, fps: 24, size: 320x240, quality: low}
objects:
  actor:
    parts:
      body:
        asset: assets/custom.glb
        material_override: {skni: rubber}
output: out.mp4
""",
        encoding="utf-8",
    )
    with pytest.raises(Stage1Error) as e_ms:
        compile_file(cfg_bad_slot, project_root=tmp_path)
    assert e_ms.value.items[0].code == "E_UNKNOWN_MATERIAL_SLOT"
    assert e_ms.value.items[0].hint is not None and "skin" in e_ms.value.items[0].hint


# ---------------------------------------------------------------------------
# Blender Stage 2 H3 tests: inspect_asset sidecar, keyframing, overrides, X_*
# ---------------------------------------------------------------------------


@requires_blender
def test_h3_blender_shape_keys_material_override_and_mismatch_errors(tmp_path: Path) -> None:
    import subprocess
    from test_m1_executor import BLENDER_BIN

    root = tmp_path / "proj"
    assets_dir = root / "assets"
    assets_dir.mkdir(parents=True)
    glb_path = assets_dir / "face.glb"

    # Create a .glb with 2 material slots ("skin", "visor") and 2 shape keys ("jaw_open", "smile")
    gen_code = f"""
import bpy, bmesh

for o in list(bpy.context.scene.objects):
    bpy.data.objects.remove(o, do_unlink=True)

bm = bmesh.new()
bmesh.ops.create_cube(bm, size=1.0)
me = bpy.data.meshes.new("face_me")
bm.to_mesh(me)
bm.free()

mat_skin = bpy.data.materials.new("skin")
mat_visor = bpy.data.materials.new("visor")
me.materials.append(mat_skin)
me.materials.append(mat_visor)
for idx, poly in enumerate(me.polygons):
    poly.material_index = 0 if idx < 4 else 1

obj = bpy.data.objects.new("face", me)
bpy.context.scene.collection.objects.link(obj)
obj.location = (0.0, 0.0, 0.5)

sk_basis = obj.shape_key_add(name="Basis", from_mix=False)
sk_jaw = obj.shape_key_add(name="jaw_open", from_mix=False)
sk_jaw.slider_min = 0.0
sk_jaw.slider_max = 1.0
for v in sk_jaw.data:
    v.co.z -= 0.1

sk_smile = obj.shape_key_add(name="smile", from_mix=False)
sk_smile.slider_min = 0.0
sk_smile.slider_max = 1.0
for v in sk_smile.data:
    v.co.x *= 1.2

bpy.ops.export_scene.gltf(filepath={str(glb_path)!r}, export_format="GLB", export_apply=False)
"""
    gen_res = _run_blender_expr(gen_code)
    assert gen_res.returncode == 0, gen_res.stderr + "\n" + gen_res.stdout

    assert BLENDER_BIN is not None
    insp = subprocess.run(
        [BLENDER_BIN, "--factory-startup", "-b", "-P", str(INSPECT_SCRIPT), "--", str(glb_path)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert insp.returncode == 0, insp.stderr + "\n" + insp.stdout
    sidecar = json.loads(glb_path.with_suffix(".assetinfo.json").read_text(encoding="utf-8"))
    sk_names = {entry["name"] for entry in sidecar["shape_keys"]}
    assert {"jaw_open", "smile"}.issubset(sk_names)
    assert set(sidecar["materials"]) >= {"skin", "visor"}

    scene_path = root / "scene.yaml"
    scene_path.write_text(
        """
video: {length: 1s, fps: 24, size: 160x120, quality: low, seed: 3}
objects:
  hero:
    parts:
      head:
        asset: assets/face.glb
        shape: {jaw_open: 0.25}
        material_override:
          skin: {color: "#E0A890", subsurface: 0.35, roughness: 0.45}
          visor: painted_metal
    controls:
      smile: {part: head, type: shape}
    states:
      rest: {smile: 0.0}
      grin: {smile: 0.8}
story:
  - {object: hero, from: rest, to: grin, time: 0-1s}
scene: {light: studio}
output: out.mp4
""",
        encoding="utf-8",
    )
    compiled = compile_file(scene_path, project_root=root)
    ir_path = root / "scene.ir.json"
    ir_path.write_text(compiled.ir_json, encoding="utf-8")

    verify_code = f"""
import json, sys
sys.path.insert(0, {str(BLENDER_SRC)!r})
import bpy
from engine_blender.build.scene_setup import build_scene_from_ir

with open({str(ir_path)!r}, "r", encoding="utf-8") as f:
    ir = json.load(f)

built = build_scene_from_ir(ir, project_root={str(root)!r})
scene = built["scene"]
head_root = built["objects"]["hero.head"]
meshes = [o for o in scene.objects if o.type == "MESH" and o.parent == head_root]
assert len(meshes) >= 1
me = meshes[0].data
sk = me.shape_keys

scene.frame_set(1)
v_start = sk.key_blocks["smile"].value
v_jaw = sk.key_blocks["jaw_open"].value
scene.frame_set(25)
v_end = sk.key_blocks["smile"].value

slot_mats = [s.material.name for s in meshes[0].material_slots if s.material is not None]
print("H3_JSON=" + json.dumps({{
    "jaw_open": v_jaw,
    "smile_start": v_start,
    "smile_end": v_end,
    "slot_mats": slot_mats,
}}))
"""
    vres = _run_blender_expr(verify_code)
    assert vres.returncode == 0, vres.stderr + "\n" + vres.stdout
    marker = [ln for ln in vres.stdout.splitlines() if ln.startswith("H3_JSON=")]
    assert len(marker) == 1, vres.stdout
    data = json.loads(marker[0][len("H3_JSON=") :])
    assert data["jaw_open"] == pytest.approx(0.25, abs=1e-4)
    assert data["smile_start"] == pytest.approx(0.0, abs=1e-4)
    assert data["smile_end"] == pytest.approx(0.8, abs=1e-4)
    assert any("hero.head_skin_mat" in m for m in data["slot_mats"])
    assert any("hero.head_visor_mat" in m for m in data["slot_mats"])

    # Stage 2 X_SHAPE_KEY_NOT_FOUND
    bad_sk_ir = json.loads(compiled.ir_json)
    bad_sk_ir["objects"][1]["geometry"]["shape_keys"] = {"nonexistent_key": 0.5}
    rc1, err1, _, _ = run_blender_executor(
        json.dumps(bad_sk_ir, sort_keys=True),
        mode="preview",
        out_dir=tmp_path / "err_sk",
        project_root=root,
        frames="0-0",
    )
    assert rc1 != 0 and err1 is not None and err1["code"] == "X_SHAPE_KEY_NOT_FOUND"

    # Stage 2 X_MATERIAL_SLOT_NOT_FOUND
    bad_mat_ir = json.loads(compiled.ir_json)
    bad_mat_ir["objects"][1]["geometry"]["material_overrides"] = {
        "missing_slot": {"color": [0.5, 0.5, 0.5, 1.0], "roughness": 0.5, "metallic": 0.0}
    }
    rc2, err2, _, _ = run_blender_executor(
        json.dumps(bad_mat_ir, sort_keys=True),
        mode="preview",
        out_dir=tmp_path / "err_mat",
        project_root=root,
        frames="0-0",
    )
    assert rc2 != 0 and err2 is not None and err2["code"] == "X_MATERIAL_SLOT_NOT_FOUND"
