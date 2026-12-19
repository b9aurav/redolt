"""T1 tests: timeline playback, pivot evaluation, camera cuts, track_to + lens_mm animation, glb export, and shape keys."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest

from engine_core.cli import main as cli_main
from engine_core.compile import compile_file, compile_text
from engine_core.errors import Stage1Error
from engine_core.web_export import export_web_bundle
from engine_ir.branding import env

REPO_ROOT = Path(__file__).resolve().parent.parent
ENGINE_THREE_DIR = REPO_ROOT / "packages" / "engine_three"
ENGINE_THREE_BUILD = ENGINE_THREE_DIR / "build"
ENGINE_THREE_DIST = ENGINE_THREE_DIR / "dist"


def _find_blender() -> str | None:
    return env("BLENDER_BIN") or shutil.which("blender")


def _find_node() -> str | None:
    return shutil.which("node")


BLENDER_BIN = _find_blender()
NODE_BIN = _find_node()
requires_blender = pytest.mark.skipif(BLENDER_BIN is None, reason="blender binary not installed")
requires_node = pytest.mark.skipif(NODE_BIN is None, reason="node binary not installed")
requires_engine_three_build = pytest.mark.skipif(
    not ENGINE_THREE_BUILD.is_dir() or not ENGINE_THREE_DIST.is_dir(),
    reason="packages/engine_three build/dist not built",
)


def _run_blender_json(script_body: str) -> dict:
    assert BLENDER_BIN is not None
    full_expr = (
        "import json, sys; "
        f"sys.path.insert(0, {str(REPO_ROOT / 'packages' / 'engine_blender' / 'src')!r}); "
        f"sys.path.insert(0, {str(REPO_ROOT / 'packages' / 'engine_geometry' / 'src')!r}); "
        + script_body
    )
    res = subprocess.run(
        [BLENDER_BIN, "--factory-startup", "-b", "--python-exit-code", "1", "--python-expr", full_expr],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"Blender failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    for line in reversed(res.stdout.splitlines()):
        if line.startswith("PARITY_JSON "):
            return json.loads(line[len("PARITY_JSON ") :])
    raise AssertionError(f"Missing PARITY_JSON line in Blender stdout:\n{res.stdout}")


def _run_node_json(script_body: str) -> dict:
    assert NODE_BIN is not None
    res = subprocess.run(
        [NODE_BIN, "--input-type=module", "-e", script_body],
        cwd=str(ENGINE_THREE_DIR),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"Node failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    for line in reversed(res.stdout.splitlines()):
        if line.startswith("PARITY_JSON "):
            return json.loads(line[len("PARITY_JSON ") :])
    raise AssertionError(f"Missing PARITY_JSON line in Node stdout:\n{res.stdout}")


def _c2w(v: list[float] | tuple[float, float, float]) -> tuple[float, float, float]:
    return (float(v[0]), float(v[2]), -float(v[1]))


@requires_blender
@requires_node
@requires_engine_three_build
def test_t1_parity_pivot_rotation_door_swing_against_blender(tmp_path: Path) -> None:
    compiled = compile_file(REPO_ROOT / "tests" / "fixtures" / "door_swing.yaml", target="threejs")
    ir_file = tmp_path / "door_swing.ir.json"
    ir_file.write_text(compiled.ir_json, encoding="utf-8")
    sample_frames = [0, 12, 24, 36, 48, 72]

    bl_data = _run_blender_json(
        f"""
import bpy
from engine_blender.build.scene_setup import build_scene_from_ir
from engine_blender.build.primitives import ir_frame_to_blender
ir = json.load(open({str(ir_file)!r}, encoding="utf-8"))
built = build_scene_from_ir(ir)
scene = built["scene"]
panel = built["objects"]["door.panel"]
out = {{}}
for f in {sample_frames!r}:
    scene.frame_set(ir_frame_to_blender(f))
    bpy.context.view_layer.update()
    m = panel.matrix_world
    out[str(f)] = {{
        "pos": [m[0][3], m[1][3], m[2][3]],
        "ax": [m[0][0], m[1][0], m[2][0]],
        "ay": [m[0][1], m[1][1], m[2][1]],
        "az": [m[0][2], m[1][2], m[2][2]],
    }}
print("PARITY_JSON " + json.dumps(out))
"""
    )

    js_data = _run_node_json(
        f"""
import fs from "node:fs";
import * as THREE from "three";
import {{ buildSceneFromIR, evaluateSceneAtFrame }} from {ENGINE_THREE_BUILD.joinpath("scene.js").as_uri()!r};
const ir = JSON.parse(fs.readFileSync({str(ir_file)!r}, "utf8"));
const built = buildSceneFromIR(ir, new Map());
const panel = built.objectsById.get("door.panel");
const out = {{}};
const p = new THREE.Vector3(), x = new THREE.Vector3(), y = new THREE.Vector3(), z = new THREE.Vector3();
for (const f of {sample_frames!r}) {{
  evaluateSceneAtFrame(built, ir, f);
  panel.matrixWorld.extractBasis(x, y, z);
  p.setFromMatrixPosition(panel.matrixWorld);
  out[String(f)] = {{ pos: p.toArray(), ax: x.toArray(), ay: y.toArray(), az: z.toArray() }};
}}
console.log("PARITY_JSON " + JSON.stringify(out));
"""
    )

    for f in sample_frames:
        k = str(f)
        assert js_data[k]["pos"] == pytest.approx(_c2w(bl_data[k]["pos"]), abs=1e-5), k
        assert js_data[k]["ax"] == pytest.approx(_c2w(bl_data[k]["ax"]), abs=1e-5), k
        assert js_data[k]["ay"] == pytest.approx(_c2w(bl_data[k]["ay"]), abs=1e-5), k
        assert js_data[k]["az"] == pytest.approx(_c2w(bl_data[k]["az"]), abs=1e-5), k


@requires_blender
@requires_node
@requires_engine_three_build
def test_t1_parity_camera_cuts_orbit_rack_zoom_and_moving_target(tmp_path: Path) -> None:
    cfg_yaml = """
video: {length: 3s, fps: 24, size: 1280x720, quality: low, seed: 1}
actions:
  hop:
    steps:
      - {at: 0%, up: 0}
      - {at: 50%, up: 0.6, ease: ease_out}
      - {at: 100%, up: 0, ease: ease_in}
objects:
  hero:
    position: center
    parts:
      body: {shape: box, size: [0.5, 0.5, 0.5]}
cameras:
  cam_a:
    view: three_quarter
    shot: medium
    look_at: hero
    lens_mm: 40
  cam_b:
    view: front
    shot: close
    look_at: hero
    lens_mm: 50
story:
  - {cut: cam_a, at: 0s}
  - {camera: cam_a, do: "orbit(-45)", time: 0-1.5s}
  - {object: hero, do: hop, time: 0-2.0s}
  - {cut: cam_b, at: 1.5s}
  - {camera: cam_b, do: "rack_zoom(80)", time: 1.5-3.0s}
scene: {background: "#202428"}
output: preview.mp4
"""
    compiled = compile_text(cfg_yaml, target="threejs")
    ir_file = tmp_path / "cuts_anim.ir.json"
    ir_file.write_text(compiled.ir_json, encoding="utf-8")
    sample_frames = [0, 18, 35, 36, 54, 72]

    bl_data = _run_blender_json(
        f"""
import math, bpy
from engine_blender.build.scene_setup import build_scene_from_ir
from engine_blender.build.primitives import ir_frame_to_blender
ir = json.load(open({str(ir_file)!r}, encoding="utf-8"))
built = build_scene_from_ir(ir)
scene = built["scene"]
scene.render.resolution_x = int(ir["video"]["width"])
scene.render.resolution_y = int(ir["video"]["height"])
scene.render.resolution_percentage = 100
markers = {{m.frame: m.camera for m in scene.timeline_markers}}
out = {{}}
for f in {sample_frames!r}:
    bf = ir_frame_to_blender(f)
    scene.frame_set(bf)
    active = built["camera"]
    for mf in sorted(markers):
        if mf <= bf:
            active = markers[mf]
    bpy.context.view_layer.update()
    m = active.matrix_world
    top_right = active.data.view_frame(scene=scene)[0]
    vfov_deg = math.degrees(2.0 * math.atan(abs(top_right.y) / abs(top_right.z)))
    out[str(f)] = {{
        "cam_id": active.name,
        "pos": [m[0][3], m[1][3], m[2][3]],
        "right": [m[0][0], m[1][0], m[2][0]],
        "up": [m[0][1], m[1][1], m[2][1]],
        "back": [m[0][2], m[1][2], m[2][2]],
        "vfov_deg": vfov_deg,
    }}
print("PARITY_JSON " + json.dumps(out))
"""
    )

    js_data = _run_node_json(
        f"""
import fs from "node:fs";
import * as THREE from "three";
import {{ buildSceneFromIR, evaluateSceneAtFrame }} from {ENGINE_THREE_BUILD.joinpath("scene.js").as_uri()!r};
const ir = JSON.parse(fs.readFileSync({str(ir_file)!r}, "utf8"));
const built = buildSceneFromIR(ir, new Map());
const out = {{}};
const p = new THREE.Vector3(), r = new THREE.Vector3(), u = new THREE.Vector3(), b = new THREE.Vector3();
for (const f of {sample_frames!r}) {{
  const res = evaluateSceneAtFrame(built, ir, f);
  const cam = res.activeCamera;
  cam.matrixWorld.extractBasis(r, u, b);
  p.setFromMatrixPosition(cam.matrixWorld);
  out[String(f)] = {{
    cam_id: res.activeCameraId,
    pos: p.toArray(),
    right: r.toArray(),
    up: u.toArray(),
    back: b.toArray(),
    vfov_deg: cam.fov,
  }};
}}
console.log("PARITY_JSON " + JSON.stringify(out));
"""
    )

    for f in sample_frames:
        k = str(f)
        expected_cam = "cam_a" if f < 36 else "cam_b"
        assert js_data[k]["cam_id"] == expected_cam
        assert bl_data[k]["cam_id"] == expected_cam
        assert js_data[k]["pos"] == pytest.approx(_c2w(bl_data[k]["pos"]), abs=1e-5), k
        assert js_data[k]["right"] == pytest.approx(_c2w(bl_data[k]["right"]), abs=1e-5), k
        assert js_data[k]["up"] == pytest.approx(_c2w(bl_data[k]["up"]), abs=1e-5), k
        assert js_data[k]["back"] == pytest.approx(_c2w(bl_data[k]["back"]), abs=1e-5), k
        assert js_data[k]["vfov_deg"] == pytest.approx(bl_data[k]["vfov_deg"], abs=1e-4), k


@requires_node
@requires_engine_three_build
def test_t1_stateless_scrub_and_shape_keys_and_color_tracks(tmp_path: Path) -> None:
    ir = {
        "ir_version": "0.2.0",
        "video": {"fps": 24, "width": 1280, "height": 720, "frame_start": 0, "frame_end": 20},
        "assets": [{"id": "face_asset", "path": "assets/face.glb", "sha256": "0" * 64}],
        "objects": [
            {
                "id": "cube",
                "parent": None,
                "pivot": None,
                "geometry": {"kind": "primitive", "shape": "box", "size": [0.4, 0.4, 0.4], "segments": 1},
                "material": {"color": [0.0, 0.0, 1.0, 1.0], "roughness": 0.5, "metallic": 0.0},
                "transform": {"location": [0.0, 0.0, 0.2], "rotation_euler": [0.0, 0.0, 0.0], "rotation_order": "XYZ", "scale": [1.0, 1.0, 1.0]},
            },
            {
                "id": "face",
                "parent": None,
                "pivot": None,
                "geometry": {"kind": "asset", "asset_id": "face_asset"},
                "material": None,
                "transform": {"location": [1.0, 0.0, 0.0], "rotation_euler": [0.0, 0.0, 0.0], "rotation_order": "XYZ", "scale": [1.0, 1.0, 1.0]},
            },
        ],
        "tracks": [
            {
                "id": "t_color",
                "target": {"object": "cube", "channel": "material.color.r"},
                "keys": [{"frame": 0, "value": 0.0, "easing": "linear"}, {"frame": 20, "value": 1.0, "easing": "linear"}],
            },
            {
                "id": "t_scale",
                "target": {"object": "cube", "channel": "scale.z"},
                "keys": [{"frame": 0, "value": 1.0, "easing": "linear"}, {"frame": 20, "value": 3.0, "easing": "linear"}],
            },
            {
                "id": "t_sk",
                "target": {"object": "face", "channel": "shape_key.smile"},
                "keys": [{"frame": 0, "value": 0.0, "easing": "linear"}, {"frame": 20, "value": 0.8, "easing": "linear"}],
            },
        ],
        "camera": {"location": [0.0, -4.0, 1.0], "look_at": [0.0, 0.0, 0.2], "lens_mm": 50.0, "sensor_width_mm": 36.0},
        "lights": [],
        "environment": {"floor": None, "background": [0.1, 0.1, 0.1, 1.0]},
        "output": {"color_management": {"view_transform": "AgX", "look": "None", "exposure": 0.0}},
    }
    ir_file = tmp_path / "scrub.json"
    ir_file.write_text(json.dumps(ir), encoding="utf-8")

    js_res = _run_node_json(
        f"""
import fs from "node:fs";
import * as THREE from "three";
import {{ buildSceneFromIR, evaluateSceneAtFrame }} from {ENGINE_THREE_BUILD.joinpath("scene.js").as_uri()!r};
const ir = JSON.parse(fs.readFileSync({str(ir_file)!r}, "utf8"));
const mockAsset = new THREE.Group();
const morphMesh = new THREE.Mesh(new THREE.BoxGeometry(1, 1, 1), new THREE.MeshStandardMaterial());
morphMesh.morphTargetDictionary = {{ smile: 0 }};
morphMesh.morphTargetInfluences = [0.0];
mockAsset.add(morphMesh);
const built = buildSceneFromIR(ir, new Map(), new Map([["face_asset", mockAsset]]));
const cube = built.objectsById.get("cube");
const faceMesh = built.morphMeshesByNode.get("face")[0];

// Scrub forward to 20, then backward to 10, then back to 0
evaluateSceneAtFrame(built, ir, 20);
const at20 = {{ r: cube.material.color.r, sz: cube.scale.z, sk: faceMesh.morphTargetInfluences[0] }};
evaluateSceneAtFrame(built, ir, 10);
const at10 = {{ r: cube.material.color.r, sz: cube.scale.z, sk: faceMesh.morphTargetInfluences[0] }};
evaluateSceneAtFrame(built, ir, 0);
const at0 = {{ r: cube.material.color.r, sz: cube.scale.z, sk: faceMesh.morphTargetInfluences[0] }};
console.log("PARITY_JSON " + JSON.stringify({{ at20, at10, at0 }}));
"""
    )

    assert js_res["at20"] == pytest.approx({"r": 1.0, "sz": 3.0, "sk": 0.8}, abs=1e-6)
    assert js_res["at10"] == pytest.approx({"r": 0.5, "sz": 2.0, "sk": 0.4}, abs=1e-6)
    assert js_res["at0"] == pytest.approx({"r": 0.0, "sz": 1.0, "sk": 0.0}, abs=1e-6)


@requires_engine_three_build
def test_t1_export_web_copies_glb_and_rejects_blend(tmp_path: Path) -> None:
    out_dir = tmp_path / "glb_web"
    res = export_web_bundle(
        REPO_ROOT / "tests" / "fixtures" / "glb_test.yaml",
        out_dir,
        project_root=REPO_ROOT / "tests" / "fixtures",
        target="threejs",
    )
    assert (out_dir / "scene_ir.json").is_file()
    assert (out_dir / "assets" / "benchmark_prop.glb").is_file()
    assert res.ir_path.is_file()

    # .blend asset must fail loudly with E_UNSUPPORTED_BY_TARGET
    blend_file = tmp_path / "prop.blend"
    blend_file.write_bytes(b"BLENDER_FAKE")
    sidecar = tmp_path / "prop.assetinfo.json"
    sidecar.write_text(
        json.dumps(
            {
                "asset_id": "prop",
                "sha256": __import__("hashlib").sha256(b"BLENDER_FAKE").hexdigest(),
                "bbox": {"min": [-0.5, -0.5, 0.0], "max": [0.5, 0.5, 1.0]},
                "anchors": {
                    "center": [0.0, 0.0, 0.5],
                    "top": [0.0, 0.0, 1.0],
                    "bottom": [0.0, 0.0, 0.0],
                    "left_edge": [-0.5, 0.0, 0.5],
                    "right_edge": [0.5, 0.0, 0.5],
                    "front_edge": [0.0, -0.5, 0.5],
                    "back_edge": [0.0, 0.5, 0.5],
                },
                "segments": {"x": 2, "y": 2, "z": 2},
                "bones": [],
                "materials": [],
            }
        ),
        encoding="utf-8",
    )
    blend_yaml = tmp_path / "blend_scene.yaml"
    blend_yaml.write_text(
        """
video: {length: 1s, fps: 24, size: 640x360, quality: low, seed: 1}
objects:
  prop:
    position: center
    parts:
      mesh: {asset: prop.blend}
scene: {background: "#202020"}
camera: {view: front, shot: medium}
output: out.mp4
""".strip()
        + "\n",
        encoding="utf-8",
    )
    with pytest.raises(Stage1Error) as exc_info:
        export_web_bundle(blend_yaml, tmp_path / "blend_out", project_root=tmp_path, target="threejs")
    assert any(d.code == "E_UNSUPPORTED_BY_TARGET" for d in exc_info.value.items)


@requires_node
@requires_engine_three_build
def test_t1_export_web_supports_decal_and_builds_threejs_quad(tmp_path: Path) -> None:
    import struct
    import zlib

    def _chunk(ctype: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF)

    raw_png = b"\x00\xff\x00\x00\xff\x00\xff\x00\xff\x00\x00\xff\x00\xff\x00\xff\xff\xff"
    png_bytes = (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 6, 0, 0, 0))
        + _chunk(b"IDAT", zlib.compress(raw_png))
        + _chunk(b"IEND", b"")
    )
    proj = tmp_path / "proj"
    (proj / "assets").mkdir(parents=True)
    (proj / "models").mkdir(parents=True)
    (proj / "assets" / "screen.png").write_bytes(png_bytes)
    model_path = proj / "models" / "phone.model.yaml"
    model_path.write_text(
        "model: phone\n"
        "model_version: 1.0.0\n"
        "parts:\n"
        "  body: {op: rounded_box, size: [0.07, 0.14, 0.008], radius: 0.002}\n"
        "  screen_decal:\n"
        "    op: decal\n"
        "    image: ../assets/screen.png\n"
        "    size: [0.06, 0.13]\n"
        "    facing: +z\n"
        "    elevation: 0.0082\n"
        "    emission_strength: 0.85\n"
        "    roughness: 0.04\n",
        encoding="utf-8",
    )

    out_dir = tmp_path / "decal_web"
    res = export_web_bundle(
        model_path,
        out_dir,
        project_root=proj,
        target="threejs",
        approx=False,
    )
    decal_copy = out_dir / "assets" / "screen.png"
    assert decal_copy.is_file()
    assert res.ir_path.is_file()

    ir_data = json.loads(res.ir_path.read_text(encoding="utf-8"))
    decal_node = next(n for n in ir_data["objects"] if n["geometry"]["kind"] == "decal")
    asset_id = decal_node["geometry"]["asset_id"]
    meshes_dir = out_dir / "meshes"

    js_res = _run_node_json(
        f"""
import fs from "node:fs";
import path from "node:path";
import * as THREE from "three";
import {{ buildSceneFromIR }} from {ENGINE_THREE_BUILD.joinpath("scene.js").as_uri()!r};

const ir = JSON.parse(fs.readFileSync({str(res.ir_path)!r}, "utf8"));
const meshes = new Map();
for (const node of ir.objects) {{
  if (node.geometry.kind === "mesh_recipe") {{
    const h = node.geometry.recipe_hash;
    if (!meshes.has(h)) {{
      const fname = h.replace(/[:/\\\\]/g, "_") + ".emsh";
      const buf = fs.readFileSync(path.join({str(meshes_dir)!r}, fname));
      meshes.set(h, buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.byteLength));
    }}
  }}
}}
const mockTex = new THREE.Texture();
const built = buildSceneFromIR(ir, meshes, new Map(), new Map([[{asset_id!r}, mockTex]]));
const decalObj = built.objectsById.get({decal_node["id"]!r});
const posAttr = decalObj.geometry.getAttribute("position");
const normAttr = decalObj.geometry.getAttribute("normal");
const uvAttr = decalObj.geometry.getAttribute("uv");
console.log("PARITY_JSON " + JSON.stringify({{
  isMesh: decalObj instanceof THREE.Mesh,
  vertCount: posAttr.count,
  indexCount: decalObj.geometry.getIndex().count,
  uv: Array.from(uvAttr.array),
  n0: [normAttr.getX(0), normAttr.getY(0), normAttr.getZ(0)],
  hasMap: decalObj.material.map === mockTex,
  hasEmissiveMap: decalObj.material.emissiveMap === mockTex,
  emissiveIntensity: decalObj.material.emissiveIntensity,
  transparent: decalObj.material.transparent,
}}));
"""
    )

    assert js_res["isMesh"] is True
    assert js_res["vertCount"] == 4
    assert js_res["indexCount"] == 6
    assert js_res["uv"] == pytest.approx([0, 0, 1, 0, 1, 1, 0, 1], abs=1e-6)
    assert js_res["n0"] == pytest.approx([0, 0, 1], abs=1e-6)
    assert js_res["hasMap"] is True
    assert js_res["hasEmissiveMap"] is True
    assert js_res["emissiveIntensity"] == pytest.approx(0.85, abs=1e-6)
    assert js_res["transparent"] is True

    # Ensure built dist/vendor-three.js exports TextureLoader for runtime decal loading
    vendor_js = REPO_ROOT / "packages" / "engine_three" / "dist" / "vendor-three.js"
    vendor_res = _run_node_json(
        f"""
import * as vendor from {vendor_js.as_uri()!r};
console.log("PARITY_JSON " + JSON.stringify({{
  hasTextureLoader: typeof vendor.TextureLoader === "function",
  hasNoToneMapping: typeof vendor.NoToneMapping === "number",
}}));
"""
    )
    assert vendor_res["hasTextureLoader"] is True
    assert vendor_res["hasNoToneMapping"] is True


@requires_blender
@requires_node
@requires_engine_three_build
def test_t1_parity_bend_deform_against_blender(tmp_path: Path) -> None:
    compiled = compile_file(REPO_ROOT / "tests" / "fixtures" / "stem_bend.yaml", target="threejs")
    ir_file = tmp_path / "stem_bend.ir.json"
    ir_file.write_text(compiled.ir_json, encoding="utf-8")

    bl_data = _run_blender_json(
        f"""
import bpy
from engine_blender.build.scene_setup import build_scene_from_ir
from engine_blender.build.primitives import ir_frame_to_blender
ir = json.load(open({str(ir_file)!r}, encoding="utf-8"))
built = build_scene_from_ir(ir)
scene = built["scene"]
stem = built["objects"]["plant.stem"]
out = {{}}
for f in (0, 18, 36):
    scene.frame_set(ir_frame_to_blender(f))
    bpy.context.view_layer.update()
    ev = stem.evaluated_get(bpy.context.evaluated_depsgraph_get()).to_mesh()
    ys = [v.co.y for v in ev.vertices]
    zs = [v.co.z for v in ev.vertices]
    out[str(f)] = {{"y_min": min(ys), "y_max": max(ys), "z_min": min(zs), "z_max": max(zs)}}
print("PARITY_JSON " + json.dumps(out))
"""
    )

    js_data = _run_node_json(
        f"""
import fs from "node:fs";
import {{ buildSceneFromIR, evaluateSceneAtFrame }} from {ENGINE_THREE_BUILD.joinpath("scene.js").as_uri()!r};
const ir = JSON.parse(fs.readFileSync({str(ir_file)!r}, "utf8"));
const built = buildSceneFromIR(ir, new Map());
const stem = built.objectsById.get("plant.stem");
const out = {{}};
for (const f of [0, 18, 36]) {{
  evaluateSceneAtFrame(built, ir, f);
  const pos = stem.geometry.getAttribute("position");
  let yMin = Infinity, yMax = -Infinity, zMin = Infinity, zMax = -Infinity;
  for (let i = 0; i < pos.count; i++) {{
    const y = pos.getY(i), z = pos.getZ(i);
    if (y < yMin) yMin = y;
    if (y > yMax) yMax = y;
    if (z < zMin) zMin = z;
    if (z > zMax) zMax = z;
  }}
  out[String(f)] = {{ y_min: yMin, y_max: yMax, z_min: zMin, z_max: zMax }};
}}
console.log("PARITY_JSON " + JSON.stringify(out));
"""
    )

    for f in ("0", "18", "36"):
        for k in ("y_min", "y_max", "z_min", "z_max"):
            assert js_data[f][k] == pytest.approx(bl_data[f][k], abs=5e-3)
