"""T0 tests: capabilities/threejs.json, EMSH v1 export, export-web CLI, bundle budget, and Blender parity."""

from __future__ import annotations

import copy
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from engine_core.cli import main as cli_main
from engine_core.compile import compile_file, compile_text
from engine_core.errors import Stage1Error
from engine_core.web_export import emsh_filename, export_web_bundle, read_emsh, split_and_pack_emsh
from engine_geometry import build_mesh
from engine_geometry.normals import compute_corner_normals
from engine_geometry.types import MeshData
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
    """Canonical Z-up (x, y, z) -> Three.js world Y-up (x, z, -y)."""
    return (float(v[0]), float(v[2]), -float(v[1]))


def test_capabilities_threejs_allows_core_and_rejects_unsupported() -> None:
    caps_path = REPO_ROOT / "capabilities" / "threejs.json"
    caps = json.loads(caps_path.read_text(encoding="utf-8"))
    assert caps["target"] == "threejs"
    assert caps["deform_types"] == ["bend"]

    # Supported scenes (including bend deformation) compile cleanly for threejs target
    for example_name in ("stage_test.yaml", "ball_bounce.yaml", "stem_bend.yaml"):
        out = compile_file(REPO_ROOT / "tests" / "fixtures" / example_name, target="threejs")
        assert out.ir.objects

    # Curated examples compile for threejs with --approx
    for example_name in ("zen_courtyard.yaml", "rocket_launch.yaml"):
        out = compile_file(
            REPO_ROOT / "examples" / example_name,
            target="threejs",
            allow_preview_approximations=True,
        )
        assert out.ir.objects

    # Unsupported geometry kind ('text') must raise E_UNSUPPORTED_BY_TARGET
    with pytest.raises(Stage1Error) as exc_info:
        compile_file(REPO_ROOT / "tests" / "fixtures" / "titles.yaml", target="threejs")
    assert any(d.code == "E_UNSUPPORTED_BY_TARGET" for d in exc_info.value.items)

    # post.glare is unsupported in T0
    glare_yaml = """
video: {length: 2s, fps: 24, size: 1280x720, quality: low, seed: 1}
objects:
  cube:
    position: center
    parts:
      body: {shape: box, size: [0.5, 0.5, 0.5]}
scene: {background: "#202428"}
post: {glare: {type: fog_glow}}
camera: {view: front, shot: medium}
output: preview.mp4
"""
    with pytest.raises(Stage1Error) as exc_glare:
        compile_text(glare_yaml, target="threejs")
    assert any(d.code == "E_UNSUPPORTED_BY_TARGET" for d in exc_glare.value.items)
    assert any(d.hint and "--approx" in d.hint for d in exc_glare.value.items)

    # --approx degrades look/post features into loud W_PREVIEW_APPROXIMATION warnings
    approx_out = compile_text(glare_yaml, target="threejs", allow_preview_approximations=True)
    assert any(w.code == "W_PREVIEW_APPROXIMATION" for w in approx_out.warnings)

    # Structural unsupported kind ('text') still fails loudly even under allow_preview_approximations=True
    with pytest.raises(Stage1Error) as exc_text_approx:
        compile_file(
            REPO_ROOT / "tests" / "fixtures" / "titles.yaml",
            target="threejs",
            allow_preview_approximations=True,
        )
    assert any(d.code == "E_UNSUPPORTED_BY_TARGET" for d in exc_text_approx.value.items)


def test_emsh_v1_round_trip_and_corner_normal_splitting() -> None:
    # Unit cube with 8 shared vertices and 12 triangles; crease_deg=0 gives 24 distinct corner normals
    verts = (
        (-0.5, -0.5, -0.5),
        (0.5, -0.5, -0.5),
        (0.5, 0.5, -0.5),
        (-0.5, 0.5, -0.5),
        (-0.5, -0.5, 0.5),
        (0.5, -0.5, 0.5),
        (0.5, 0.5, 0.5),
        (-0.5, 0.5, 0.5),
    )
    faces = (
        (0, 2, 1), (0, 3, 2),  # -Z
        (4, 5, 6), (4, 6, 7),  # +Z
        (0, 1, 5), (0, 5, 4),  # -Y
        (2, 3, 7), (2, 7, 6),  # +Y
        (1, 2, 6), (1, 6, 5),  # +X
        (3, 0, 4), (3, 4, 7),  # -X
    )
    c_norms = compute_corner_normals(verts, faces, crease_deg=0.0)
    cube_mesh = MeshData(vertices=verts, faces=faces, corner_normals=c_norms)

    packed = split_and_pack_emsh(cube_mesh)
    assert packed[:4] == b"EMSH"
    decoded = read_emsh(packed)
    assert decoded["version"] == 1
    assert decoded["vertex_count"] == 24
    assert decoded["index_count"] == 36

    # Verify every face corner keeps its exact sharp normal after splitting
    for fi, tri in enumerate(decoded["faces"]):
        for corner_i in range(3):
            actual_n = decoded["normals"][tri[corner_i]]
            expected_n = c_norms[3 * fi + corner_i]
            assert actual_n == pytest.approx(expected_n, abs=1e-6)


def test_emsh_v1_preserves_faceted_pot_and_owl_recipes() -> None:
    yaml_cfg = """
video: {length: 1s, fps: 24, size: 1280x720, quality: low, seed: 1}
import:
  - models/potted_plant.model.yaml
  - models/lowpoly_owl.model.yaml
objects:
  plant: {use: potted_plant, position: [-0.5, 0, 0]}
  owl: {use: lowpoly_owl, position: [0.5, 0, 0]}
scene: {background: "#202428"}
camera: {view: front, shot: medium}
output: preview.mp4
"""
    model_root = (
        REPO_ROOT / "examples"
        if (REPO_ROOT / "examples" / "models" / "potted_plant.model.yaml").is_file()
        else REPO_ROOT
    )
    compiled = compile_text(yaml_cfg, project_root=model_root, target="blender")
    ir_dict = json.loads(compiled.ir_json)
    recipe_nodes = [n for n in ir_dict["objects"] if (n.get("geometry") or {}).get("kind") == "mesh_recipe"]
    assert recipe_nodes
    for node in recipe_nodes:
        geom = node["geometry"]
        mesh = build_mesh(geom["op"], geom["args"], geom.get("modifiers"))
        packed_a = split_and_pack_emsh(mesh)
        packed_b = split_and_pack_emsh(mesh)
        assert packed_a == packed_b  # deterministic
        decoded = read_emsh(packed_a)
        assert decoded["vertex_count"] >= len(mesh.vertices)
        assert decoded["index_count"] == 3 * len(mesh.faces)
        for fi, tri in enumerate(decoded["faces"]):
            for c_idx in range(3):
                assert decoded["normals"][tri[c_idx]] == pytest.approx(mesh.corner_normals[3 * fi + c_idx], abs=1e-6)
    # Specifically verify the faceted pot & owl body split corners (more split verts than raw verts)
    pot_geom = next(n["geometry"] for n in recipe_nodes if n["id"] == "plant.pot")
    pot_mesh = build_mesh(pot_geom["op"], pot_geom["args"], pot_geom.get("modifiers"))
    assert read_emsh(split_and_pack_emsh(pot_mesh))["vertex_count"] > len(pot_mesh.vertices)


@requires_node
@requires_engine_three_build
def test_node_decode_emsh_matches_python(tmp_path: Path) -> None:
    mesh = build_mesh("cylinder", {"radius": 0.4, "height": 1.0, "segments": 12, "crease_deg": 0.0})
    emsh_bytes = split_and_pack_emsh(mesh)
    emsh_file = tmp_path / "test.emsh"
    emsh_file.write_bytes(emsh_bytes)
    py_decoded = read_emsh(emsh_bytes)

    js = f"""
import fs from "node:fs";
import {{ decodeEmsh }} from {ENGINE_THREE_BUILD.joinpath("emsh.js").as_uri()!r};
const buf = fs.readFileSync({str(emsh_file)!r});
const ab = buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.byteLength);
const d = decodeEmsh(ab);
console.log("PARITY_JSON " + JSON.stringify({{
  version: d.version,
  vertexCount: d.vertexCount,
  indexCount: d.indexCount,
  pos0: Array.from(d.positions.slice(0, 6)),
  norm0: Array.from(d.normals.slice(0, 6)),
  idx0: Array.from(d.indices.slice(0, 6)),
}}));
"""
    js_decoded = _run_node_json(js)
    assert js_decoded["version"] == 1
    assert js_decoded["vertexCount"] == py_decoded["vertex_count"]
    assert js_decoded["indexCount"] == py_decoded["index_count"]
    assert js_decoded["pos0"] == pytest.approx(
        [c for v in py_decoded["positions"][:2] for c in v], abs=1e-6
    )
    assert js_decoded["norm0"] == pytest.approx(
        [c for n in py_decoded["normals"][:2] for c in n], abs=1e-6
    )
    assert js_decoded["idx0"] == [i for f in py_decoded["faces"][:2] for i in f]


@requires_engine_three_build
def test_export_web_cli_and_bundle_size_budget(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    model_path = tmp_path / "plinth.model.yaml"
    model_path.write_text(
        """
model: plinth_model
model_version: 1.0.0
crease_deg: 0
parts:
  base:
    op: revolve
    profile: [[0, 0], [0.4, 0], [0.35, 0.1], [0, 0.1]]
    segments: 10
    material: {color: "#3A404A", roughness: 0.7, metallic: 0.1}
""".strip()
        + "\n",
        encoding="utf-8",
    )
    cfg_path = tmp_path / "scene.yaml"
    cfg_path.write_text(
        """
video: {length: 2s, fps: 24, size: 1280x720, quality: low, seed: 1}
import:
  - plinth.model.yaml
objects:
  plinth:
    use: plinth_model
    position: center
  cube:
    on_top_of: plinth
    parts:
      body: {shape: box, size: [0.2, 0.2, 0.2], color: "#D97724"}
scene:
  floor: {color: "#1B1E24"}
  background: "#12151A"
  light: studio_soft
camera: {view: three_quarter, shot: medium, fit: box, look_at: plinth}
output: preview.mp4
""".strip()
        + "\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "web_out"
    rc = cli_main(["export-web", str(cfg_path), "--out", str(out_dir), "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "ok"
    assert len(payload["meshes"]) == 1
    assert (out_dir / "index.html").is_file()
    assert (out_dir / "player.js").is_file()
    assert (out_dir / "vendor-three.js").is_file()
    assert (out_dir / "scene_ir.json").is_file()
    mesh_hash = payload["meshes"][0]
    mesh_file = out_dir / "meshes" / emsh_filename(mesh_hash)
    assert ":" not in mesh_file.name
    assert mesh_file.is_file()
    assert mesh_file.stat().st_size > 16

    # Verify player bundle gzip budget (< 30 KB) tracked separately from three vendor bundle
    report = json.loads((ENGINE_THREE_DIST / "bundle-report.json").read_text(encoding="utf-8"))
    assert report["player_gzip_bytes"] < 30 * 1024
    assert report["vendor_three_gzip_bytes"] > 0


@requires_blender
@requires_node
@requires_engine_three_build
def test_parity_all_six_rotation_orders_against_blender(tmp_path: Path) -> None:
    orders = ["XYZ", "XZY", "YXZ", "YZX", "ZXY", "ZYX"]
    ir = {
        "ir_version": "0.1.0",
        "producer": {"name": "engine-core", "version": "0.1.0"},
        "source": {"entry": "parity_rot.yaml", "sha256": "0" * 64},
        "canonical": {"up": "Z", "handedness": "right", "unit": "m", "angle": "rad", "rotation_order": "XYZ", "frame_base": 0},
        "seed": 1,
        "video": {"fps": 24, "width": 1280, "height": 720, "frame_start": 0, "frame_end": 24},
        "features": [],
        "assets": [],
        "objects": [
            {
                "id": f"obj_{order.lower()}",
                "parent": None,
                "attach": None,
                "pivot": None,
                "geometry": {"kind": "primitive", "shape": "box", "size": [0.4, 0.3, 0.2], "segments": 1},
                "material": {"color": [0.8, 0.2, 0.2, 1.0], "roughness": 0.5, "metallic": 0.0},
                "deform": {},
                "transform": {
                    "location": [0.25 * idx, -0.35, 0.5],
                    "rotation_euler": [0.41, -0.73, 1.17],
                    "rotation_order": order,
                    "scale": [1.0, 1.0, 1.0],
                },
            }
            for idx, order in enumerate(orders)
        ],
        "tracks": [],
        "camera": {"location": [0.0, -5.0, 2.0], "look_at": [0.0, 0.0, 0.5], "lens_mm": 50.0, "sensor_width_mm": 36.0},
        "lights": [{"preset": "noon", "type": "SUN", "color": [1.0, 1.0, 1.0], "energy": 3.0, "rotation_euler": [0.3, 0.0, 0.2]}],
        "environment": {"floor": None, "background": [0.1, 0.1, 0.1, 1.0]},
        "audio": [],
        "output": {
            "path": "out.mp4",
            "format": "mp4",
            "frame_start": 0,
            "frame_end": 24,
            "preview": {"engine": "fast", "width": 640, "height": 360, "samples": 4},
            "final": {"engine": "quality", "width": 1280, "height": 720, "samples": 16},
        },
    }
    ir_file = tmp_path / "rot_ir.json"
    ir_file.write_text(json.dumps(ir), encoding="utf-8")

    bl_data = _run_blender_json(
        f"""
from engine_blender.build.scene_setup import build_scene_from_ir
import bpy
ir = json.load(open({str(ir_file)!r}, encoding="utf-8"))
built = build_scene_from_ir(ir)
bpy.context.view_layer.update()
out = {{}}
for oid, obj in built["objects"].items():
    m = obj.matrix_world
    out[oid] = {{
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
import {{ buildSceneFromIR }} from {ENGINE_THREE_BUILD.joinpath("scene.js").as_uri()!r};
const ir = JSON.parse(fs.readFileSync({str(ir_file)!r}, "utf8"));
const built = buildSceneFromIR(ir, new Map());
const out = {{}};
const p = new THREE.Vector3(), x = new THREE.Vector3(), y = new THREE.Vector3(), z = new THREE.Vector3();
for (const [oid, obj] of built.objectsById.entries()) {{
  obj.matrixWorld.extractBasis(x, y, z);
  p.setFromMatrixPosition(obj.matrixWorld);
  out[oid] = {{ pos: p.toArray(), ax: x.toArray(), ay: y.toArray(), az: z.toArray() }};
}}
console.log("PARITY_JSON " + JSON.stringify(out));
"""
    )

    for order in orders:
        oid = f"obj_{order.lower()}"
        assert js_data[oid]["pos"] == pytest.approx(_c2w(bl_data[oid]["pos"]), abs=1e-5)
        assert js_data[oid]["ax"] == pytest.approx(_c2w(bl_data[oid]["ax"]), abs=1e-5)
        assert js_data[oid]["ay"] == pytest.approx(_c2w(bl_data[oid]["ay"]), abs=1e-5)
        assert js_data[oid]["az"] == pytest.approx(_c2w(bl_data[oid]["az"]), abs=1e-5)


@requires_blender
@requires_node
@requires_engine_three_build
def test_parity_camera_lookat_up_vectors_and_fov_against_blender(tmp_path: Path) -> None:
    # 1) track_to camera node
    track_cam_yaml = """
video: {length: 2s, fps: 24, size: 1280x720, quality: low, seed: 1}
objects:
  target_box:
    position: [1.2, 0.8, 0.0]
    parts:
      body: {shape: box, size: [0.6, 0.6, 0.9]}
cameras:
  hero_cam:
    view: three_quarter
    shot: medium
    look_at: target_box
    lens_mm: 35
scene: {background: "#202020"}
output: out.mp4
"""
    track_ir = json.loads(compile_text(track_cam_yaml, target="threejs").ir_json)

    # 2) static top camera
    top_cam_yaml = """
video: {length: 2s, fps: 24, size: 1280x720, quality: low, seed: 1}
objects:
  target_box:
    position: [0.3, -0.2, 0.0]
    parts:
      body: {shape: box, size: [0.8, 0.4, 0.3]}
scene: {background: "#202020"}
camera: {view: top, shot: medium, look_at: target_box, lens_mm: 50}
output: out.mp4
"""
    top_ir = json.loads(compile_text(top_cam_yaml, target="threejs").ir_json)

    # 3) static three_quarter camera
    tq_cam_yaml = """
video: {length: 2s, fps: 24, size: 1280x720, quality: low, seed: 1}
objects:
  target_box:
    position: center
    parts:
      body: {shape: box, size: [0.8, 0.4, 0.5]}
scene: {background: "#202020"}
camera: {view: three_quarter, shot: medium, look_at: target_box, lens_mm: 42}
output: out.mp4
"""
    tq_ir = json.loads(compile_text(tq_cam_yaml, target="threejs").ir_json)

    for label, ir in (("track_to", track_ir), ("top", top_ir), ("three_quarter", tq_ir)):
        ir_file = tmp_path / f"cam_{label}.json"
        ir_file.write_text(json.dumps(ir), encoding="utf-8")

        bl_cam = _run_blender_json(
            f"""
import math, bpy
from engine_blender.build.scene_setup import build_scene_from_ir
ir = json.load(open({str(ir_file)!r}, encoding="utf-8"))
built = build_scene_from_ir(ir)
scene = built["scene"]
scene.render.resolution_x = int(ir["video"]["width"])
scene.render.resolution_y = int(ir["video"]["height"])
scene.render.resolution_percentage = 100
bpy.context.view_layer.update()
cam = built["camera"]
m = cam.matrix_world
top_right = cam.data.view_frame(scene=scene)[0]
vfov_deg = math.degrees(2.0 * math.atan(abs(top_right.y) / abs(top_right.z)))
print("PARITY_JSON " + json.dumps({{
    "pos": [m[0][3], m[1][3], m[2][3]],
    "right": [m[0][0], m[1][0], m[2][0]],
    "up": [m[0][1], m[1][1], m[2][1]],
    "back": [m[0][2], m[1][2], m[2][2]],
    "vfov_deg": vfov_deg,
}}))
"""
        )

        js_cam = _run_node_json(
            f"""
import fs from "node:fs";
import * as THREE from "three";
import {{ buildSceneFromIR }} from {ENGINE_THREE_BUILD.joinpath("scene.js").as_uri()!r};
const ir = JSON.parse(fs.readFileSync({str(ir_file)!r}, "utf8"));
const built = buildSceneFromIR(ir, new Map());
const cam = built.activeCamera;
const p = new THREE.Vector3(), r = new THREE.Vector3(), u = new THREE.Vector3(), b = new THREE.Vector3();
cam.matrixWorld.extractBasis(r, u, b);
p.setFromMatrixPosition(cam.matrixWorld);
console.log("PARITY_JSON " + JSON.stringify({{
  pos: p.toArray(),
  right: r.toArray(),
  up: u.toArray(),
  back: b.toArray(),
  vfov_deg: cam.fov,
}}));
"""
        )

        assert js_cam["pos"] == pytest.approx(_c2w(bl_cam["pos"]), abs=1e-5), label
        assert js_cam["right"] == pytest.approx(_c2w(bl_cam["right"]), abs=1e-5), label
        assert js_cam["up"] == pytest.approx(_c2w(bl_cam["up"]), abs=1e-5), label
        assert js_cam["back"] == pytest.approx(_c2w(bl_cam["back"]), abs=1e-5), label
        assert js_cam["vfov_deg"] == pytest.approx(bl_cam["vfov_deg"], abs=1e-4), label


@requires_blender
@requires_node
@requires_engine_three_build
def test_parity_easings_sampled_against_blender_fcurves(tmp_path: Path) -> None:
    easings = ["linear", "step", "ease_in", "ease_out", "ease_in_out"]
    ir = {
        "ir_version": "0.1.0",
        "producer": {"name": "engine-core", "version": "0.1.0"},
        "source": {"entry": "parity_ease.yaml", "sha256": "0" * 64},
        "canonical": {"up": "Z", "handedness": "right", "unit": "m", "angle": "rad", "rotation_order": "XYZ", "frame_base": 0},
        "seed": 1,
        "video": {"fps": 24, "width": 1280, "height": 720, "frame_start": 0, "frame_end": 40},
        "features": [],
        "assets": [],
        "objects": [
            {
                "id": f"box_{e}",
                "parent": None,
                "attach": None,
                "pivot": None,
                "geometry": {"kind": "primitive", "shape": "box", "size": [0.2, 0.2, 0.2], "segments": 1},
                "material": {"color": [0.5, 0.5, 0.5, 1.0], "roughness": 0.5, "metallic": 0.0},
                "deform": {},
                "transform": {"location": [0.0, 0.0, 0.0], "rotation_euler": [0.0, 0.0, 0.0], "rotation_order": "XYZ", "scale": [1.0, 1.0, 1.0]},
            }
            for e in easings
        ],
        "tracks": [
            {
                "id": f"trk_{e}",
                "src": {"file": "parity_ease.yaml", "line": 1, "column": 1, "yaml_path": f"tracks.{e}"},
                "target": {"object": f"box_{e}", "channel": "location.z"},
                "keys": [
                    {"frame": 0, "value": 1.0, "easing": e},
                    {"frame": 40, "value": 5.0, "easing": "linear"},
                ],
            }
            for e in easings
        ],
        "camera": {"location": [0.0, -5.0, 2.0], "look_at": [0.0, 0.0, 1.0], "lens_mm": 50.0, "sensor_width_mm": 36.0},
        "lights": [{"preset": "noon", "type": "SUN", "color": [1.0, 1.0, 1.0], "energy": 3.0, "rotation_euler": [0.3, 0.0, 0.2]}],
        "environment": {"floor": None, "background": [0.1, 0.1, 0.1, 1.0]},
        "audio": [],
        "output": {
            "path": "out.mp4",
            "format": "mp4",
            "frame_start": 0,
            "frame_end": 40,
            "preview": {"engine": "fast", "width": 640, "height": 360, "samples": 4},
            "final": {"engine": "quality", "width": 1280, "height": 720, "samples": 16},
        },
    }
    ir_file = tmp_path / "ease_ir.json"
    ir_file.write_text(json.dumps(ir), encoding="utf-8")
    sample_frames = [0, 10, 20, 30, 40]  # 0%, 25%, 50%, 75%, 100%

    bl_samples = _run_blender_json(
        f"""
from engine_blender.build.scene_setup import build_scene_from_ir
from engine_blender.build.tracks import find_fcurve
from engine_blender.build.primitives import ir_frame_to_blender
ir = json.load(open({str(ir_file)!r}, encoding="utf-8"))
built = build_scene_from_ir(ir)
easings = {easings!r}
frames = {sample_frames!r}
out = {{}}
for e in easings:
    obj = built["objects"][f"box_{{e}}"]
    fc = find_fcurve(obj.animation_data, "location", 2)
    assert fc is not None
    out[e] = [fc.evaluate(ir_frame_to_blender(f)) for f in frames]
print("PARITY_JSON " + json.dumps(out))
"""
    )

    js_samples = _run_node_json(
        f"""
import fs from "node:fs";
import {{ evaluateTrack }} from {ENGINE_THREE_BUILD.joinpath("math.js").as_uri()!r};
const ir = JSON.parse(fs.readFileSync({str(ir_file)!r}, "utf8"));
const frames = {sample_frames!r};
const out = {{}};
for (const trk of ir.tracks) {{
  const e = trk.id.replace("trk_", "");
  out[e] = frames.map((f) => evaluateTrack(trk.keys, f));
}}
console.log("PARITY_JSON " + JSON.stringify(out));
"""
    )

    for e in easings:
        assert js_samples[e] == pytest.approx(bl_samples[e], abs=1e-5), e
