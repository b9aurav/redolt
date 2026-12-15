"""M6 tests: inspect_asset.py sidecars, multi-mesh .glb/.blend import, `import`, and sandbox."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess

import pytest

from engine_core.compile import compile_file
from engine_core.errors import SourceLocation, Stage1Error
from engine_core.resolve import resolve_sandboxed_path
from test_m1_executor import BLENDER_BIN, BLENDER_SRC, WORKER_PY, _run_blender_expr, requires_blender

REPO_ROOT = Path(__file__).resolve().parent.parent
INSPECT_ASSET_PY = BLENDER_SRC / "engine_blender" / "tools" / "inspect_asset.py"


def _write_fake_sidecar(asset_path: Path, *, min_pt=(-1.0, -2.0, 0.5), max_pt=(1.0, 2.0, 2.0), segs=None, sha=None) -> Path:
    if segs is None:
        segs = {"x": 24, "y": 60, "z": 18}
    if sha is None:
        sha = hashlib.sha256(asset_path.read_bytes()).hexdigest()
    cx = 0.5 * (min_pt[0] + max_pt[0])
    cy = 0.5 * (min_pt[1] + max_pt[1])
    cz = 0.5 * (min_pt[2] + max_pt[2])
    info = {
        "asset_id": asset_path.stem,
        "source": asset_path.name,
        "sha256": sha,
        "blender_version": "5.3.0",
        "bbox": {"min": list(min_pt), "max": list(max_pt)},
        "anchors": {
            "top": [cx, cy, max_pt[2]],
            "bottom": [cx, cy, min_pt[2]],
            "left_edge": [min_pt[0], cy, cz],
            "right_edge": [max_pt[0], cy, cz],
            "front_edge": [cx, min_pt[1], cz],
            "back_edge": [cx, max_pt[1], cz],
            "center": [cx, cy, cz],
        },
        "segments": segs,
        "shape_keys": [],
        "bones": [],
        "materials": [],
    }
    sc = asset_path.with_suffix(".assetinfo.json")
    sc.write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    return sc


# ---------------------------------------------------------------------------
# Import resolution, cycles, depth limit, and sandbox escape tests
# ---------------------------------------------------------------------------


def test_import_relative_nested_and_diamond_dag(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    (root / "shared").mkdir(parents=True)
    (root / "scenes").mkdir(parents=True)

    (root / "shared" / "common.yaml").write_text(
        "actions:\n  hop:\n    steps:\n      - {at: 0%, up: 0}\n      - {at: 100%, up: 0.5}\n",
        encoding="utf-8",
    )
    (root / "scenes" / "a.yaml").write_text(
        "import: ../shared/common.yaml\nobjects:\n  box_a: {parts: {body: {shape: box, size: 1}}}\n",
        encoding="utf-8",
    )
    (root / "scenes" / "b.yaml").write_text(
        "import: [../shared/common.yaml]\nobjects:\n  box_b: {position: right, parts: {body: {shape: sphere, size: 0.5}}}\n",
        encoding="utf-8",
    )
    entry = root / "scenes" / "main.yaml"
    entry.write_text(
        "video: {length: 2s, fps: 24, size: 640x480, quality: low}\n"
        "import: [a.yaml, b.yaml]\n"
        "story: [{object: box_a, do: hop, time: 0-1s}]\n"
        "output: out.mp4\n",
        encoding="utf-8",
    )

    compiled = compile_file(entry, project_root=root)
    obj_ids = [o.id for o in compiled.ir.objects]
    assert "box_a" in obj_ids
    assert "box_b" in obj_ids
    assert compiled.ir.tracks[0].target.object == "box_a"


def test_import_cycle_and_depth_limit(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "a.yaml").write_text(
        "video: {length: 2s, fps: 24, size: 640x480, quality: low}\n"
        "import: b.yaml\n"
        "objects: {o: {parts: {p: {shape: box, size: 1}}}}\n"
        "output: out.mp4\n",
        encoding="utf-8",
    )
    (root / "b.yaml").write_text("import: a.yaml\n", encoding="utf-8")

    with pytest.raises(Stage1Error) as exc_cyc:
        compile_file(root / "a.yaml", project_root=root)
    assert exc_cyc.value.items[0].code == "E_IMPORT_CYCLE"

    # Depth 9 chain exceeds max_import_depth=8 -> E_LIMIT
    depth_dir = tmp_path / "depth"
    depth_dir.mkdir()
    for i in range(1, 10):
        (depth_dir / f"f{i}.yaml").write_text(f"import: f{i + 1}.yaml\n", encoding="utf-8")
    (depth_dir / "f10.yaml").write_text("objects: {o: {parts: {p: {shape: box, size: 1}}}}\n", encoding="utf-8")
    (depth_dir / "main.yaml").write_text(
        "video: {length: 2s, fps: 24, size: 640x480, quality: low}\nimport: f1.yaml\noutput: out.mp4\n",
        encoding="utf-8",
    )
    with pytest.raises(Stage1Error) as exc_lim:
        compile_file(depth_dir / "main.yaml", project_root=depth_dir)
    assert exc_lim.value.items[0].code == "E_LIMIT"


def test_sandbox_rejects_escapes_and_symlinks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "proj"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (outside / "secret.yaml").write_text("objects: {}\n", encoding="utf-8")
    (outside / "secret.glb").write_bytes(b"glTF")

    src = SourceLocation("main.yaml", 1, 1, "import")
    for bad in ("../outside/secret.yaml", "/etc/passwd", "C:/Windows/win.ini", "https://evil.com/x.yaml"):
        with pytest.raises(Stage1Error) as exc_info:
            resolve_sandboxed_path(bad, root, root, src)
        assert exc_info.value.items[0].code == "E_PATH_ESCAPE"

    # Symlink pointing outside project root -> E_PATH_ESCAPE
    link_path = root / "escape_link.yaml"
    try:
        os.symlink(outside / "secret.yaml", link_path)
    except OSError:
        # Unprivileged Windows without Developer Mode: simulate symlink target resolution outside root
        orig_resolve = Path.resolve

        def _fake_resolve(self: Path, *args, **kwargs):
            if self.name == "escape_link.yaml":
                return (outside / "secret.yaml").resolve(*args, **kwargs)
            return orig_resolve(self, *args, **kwargs)

        monkeypatch.setattr(Path, "resolve", _fake_resolve)

    with pytest.raises(Stage1Error) as exc_sym:
        resolve_sandboxed_path("escape_link.yaml", root, root, src)
    assert exc_sym.value.items[0].code == "E_PATH_ESCAPE"


# ---------------------------------------------------------------------------
# Asset sidecar errors, layout, pivot, bend pre_subdivide, and E_DENSITY_LOW
# ---------------------------------------------------------------------------


def test_asset_sidecar_missing_stale_and_layout_rules(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    (root / "assets").mkdir(parents=True)
    glb = root / "assets" / "car.glb"
    glb.write_bytes(b"fake-glb-v1")

    cfg_path = root / "main.yaml"
    cfg_path.write_text(
        "video: {length: 2s, fps: 24, size: 640x480, quality: low}\n"
        "objects:\n"
        "  car:\n"
        "    parts:\n"
        "      body: {asset: assets/car.glb}\n"
        "    controls:\n"
        "      turn_body: {part: body, type: rotate, axis: z}\n"
        "      bend_body: {part: body, type: bend, axis: y}\n"
        "    states:\n"
        "      s0: {turn_body: 0, bend_body: 0}\n"
        "      s1: {turn_body: 45, bend_body: 30}\n"
        "story: [{object: car, from: s0, to: s1, time: 0-1s}]\n"
        "output: out.mp4\n",
        encoding="utf-8",
    )

    # Missing sidecar -> E_ASSETINFO_MISSING with inspect command hint
    with pytest.raises(Stage1Error) as exc_miss:
        compile_file(cfg_path, project_root=root)
    assert exc_miss.value.items[0].code == "E_ASSETINFO_MISSING"
    assert "inspect_asset.py" in (exc_miss.value.items[0].hint or "")

    # Stale sidecar -> E_ASSETINFO_STALE
    _write_fake_sidecar(glb, sha="0" * 64)
    with pytest.raises(Stage1Error) as exc_stale:
        compile_file(cfg_path, project_root=root)
    assert exc_stale.value.items[0].code == "E_ASSETINFO_STALE"

    # Zero segments on bend axis -> E_DENSITY_LOW
    _write_fake_sidecar(glb, segs={"x": 10, "y": 0, "z": 10})
    with pytest.raises(Stage1Error) as exc_low:
        compile_file(cfg_path, project_root=root)
    assert exc_low.value.items[0].code == "E_DENSITY_LOW"

    # Valid sidecar with 4 rows along Y -> pre_subdivide level 2 SIMPLE, non-zero pivot, bottom-center placement
    _write_fake_sidecar(glb, min_pt=(-1.0, -2.0, 0.5), max_pt=(1.0, 2.0, 2.0), segs={"x": 10, "y": 4, "z": 10})
    compiled = compile_file(cfg_path, project_root=root)
    assert len(compiled.ir.assets) == 1
    assert compiled.ir.assets[0].path == "assets/car.glb"

    nodes = {n.id: n for n in compiled.ir.objects}
    body = nodes["car.body"]
    assert body.geometry.kind == "asset"
    assert body.material is None
    # bbox min.z = 0.5, center = (0, 0, 1.25) -> location = (0, 0, -0.5), pivot = (0, 0, 1.25)
    assert body.transform.location == pytest.approx((0.0, 0.0, -0.5), abs=1e-6)
    assert body.pivot == pytest.approx((0.0, 0.0, 1.25), abs=1e-6)
    assert body.pre_subdivide is not None
    assert body.pre_subdivide.levels == 2
    assert body.pre_subdivide.mode == "SIMPLE"
    assert body.deform.bend is not None
    assert body.deform.bend.axis == "Y"
    assert body.deform.bend.pivot == pytest.approx((0.0, 0.0, 1.25), abs=1e-6)

    # Missing asset file -> E_ASSET_MISSING
    glb.unlink()
    with pytest.raises(Stage1Error) as exc_no_file:
        compile_file(cfg_path, project_root=root)
    assert exc_no_file.value.items[0].code == "E_ASSET_MISSING"


# ---------------------------------------------------------------------------
# Headless Blender M6 end-to-end: inspect_asset.py + .glb/.blend import
# ---------------------------------------------------------------------------


@requires_blender
def test_blender_inspect_asset_and_multi_mesh_import_workflow(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    assets_dir = root / "assets"
    assets_dir.mkdir(parents=True)
    glb_path = assets_dir / "prop.glb"
    blend_path = assets_dir / "stand.blend"

    # Generate a multi-mesh .glb (2 boxes + camera + light) and a .blend (box + camera + light)
    gen_code = f"""
import bpy, bmesh

def add_box(name, size, loc):
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    bmesh.ops.scale(bm, vec=size, verts=bm.verts)
    me = bpy.data.meshes.new(name + "_me")
    bm.to_mesh(me); bm.free()
    obj = bpy.data.objects.new(name, me)
    obj.location = loc
    bpy.context.scene.collection.objects.link(obj)
    return obj

# Export GLB with two meshes spanning x=[-0.5, 0.5], y=[-0.5, 0.5], z=[0.2, 1.2] + camera/light
for o in list(bpy.context.scene.objects):
    bpy.data.objects.remove(o, do_unlink=True)
add_box("lower", (1.0, 1.0, 0.4), (0.0, 0.0, 0.4))
add_box("upper", (0.5, 0.5, 0.6), (0.0, 0.0, 0.9))
cam = bpy.data.objects.new("extra_cam", bpy.data.cameras.new("extra_cam"))
bpy.context.scene.collection.objects.link(cam)
bpy.ops.export_scene.gltf(filepath={str(glb_path)!r}, export_format="GLB")

# Save .blend with a 2x2x0.5 pedestal shifted to z=[0.0, 0.5] + extra light
for o in list(bpy.context.scene.objects):
    bpy.data.objects.remove(o, do_unlink=True)
add_box("pedestal", (2.0, 2.0, 0.5), (0.0, 0.0, 0.25))
lgt = bpy.data.objects.new("extra_light", bpy.data.lights.new("extra_light", "POINT"))
bpy.context.scene.collection.objects.link(lgt)
bpy.ops.wm.save_as_mainfile(filepath={str(blend_path)!r})
"""
    gen_res = _run_blender_expr(gen_code)
    assert gen_res.returncode == 0, gen_res.stderr + "\n" + gen_res.stdout

    # Run inspect_asset.py on both assets
    assert BLENDER_BIN is not None
    for ap in (glb_path, blend_path):
        insp = subprocess.run(
            [BLENDER_BIN, "--factory-startup", "-b", "-P", str(INSPECT_ASSET_PY), "--", str(ap)],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        assert insp.returncode == 0, insp.stderr + "\n" + insp.stdout

    glb_info = json.loads(glb_path.with_suffix(".assetinfo.json").read_text(encoding="utf-8"))
    assert glb_info["bbox"]["min"] == pytest.approx([-0.5, -0.5, 0.2], abs=1e-4)
    assert glb_info["bbox"]["max"] == pytest.approx([0.5, 0.5, 1.2], abs=1e-4)

    blend_info = json.loads(blend_path.with_suffix(".assetinfo.json").read_text(encoding="utf-8"))
    assert blend_info["bbox"]["min"] == pytest.approx([-1.0, -1.0, 0.0], abs=1e-4)
    assert blend_info["bbox"]["max"] == pytest.approx([1.0, 1.0, 0.5], abs=1e-4)

    # Compile config placing prop.glb on_top_of stand.blend
    cfg_path = root / "scene.yaml"
    cfg_path.write_text(
        "video: {length: 1s, fps: 24, size: 320x240, quality: low}\n"
        "objects:\n"
        "  stand:\n"
        "    parts:\n"
        "      base: {asset: assets/stand.blend}\n"
        "  prop:\n"
        "    on_top_of: stand\n"
        "    parts:\n"
        "      body: {asset: assets/prop.glb}\n"
        "output: out.mp4\n",
        encoding="utf-8",
    )
    compiled = compile_file(cfg_path, project_root=root)
    ir_path = root / "scene.ir.json"
    ir_path.write_text(compiled.ir_json, encoding="utf-8")

    # Verify Stage 2 builds scene cleanly (skips imported cameras/lights, parents meshes under 1 Empty per part)
    verify_code = f"""
import json, sys
sys.path.insert(0, {str(BLENDER_SRC)!r})
import bpy
from engine_blender.build.scene_setup import build_scene_from_ir

with open({str(ir_path)!r}, "r", encoding="utf-8") as f:
    ir = json.load(f)

built = build_scene_from_ir(ir, project_root={str(root)!r})
scene = built["scene"]
bpy.context.view_layer.update()

prop_empty = built["objects"]["prop.body"]
stand_empty = built["objects"]["stand.base"]
prop_meshes = [o for o in scene.objects if o.type == "MESH" and o.parent == prop_empty]
stand_meshes = [o for o in scene.objects if o.type == "MESH" and o.parent == stand_empty]

prop_zs = [(o.matrix_world @ v.co).z for o in prop_meshes for v in o.data.vertices]
stand_zs = [(o.matrix_world @ v.co).z for o in stand_meshes for v in o.data.vertices]
cameras = [o.name for o in scene.objects if o.type == "CAMERA"]
lights = [o.name for o in scene.objects if o.type == "LIGHT"]

print("M6_JSON=" + json.dumps({{
    "prop_empty_type": prop_empty.type,
    "prop_mesh_count": len(prop_meshes),
    "stand_mesh_count": len(stand_meshes),
    "stand_z": [min(stand_zs), max(stand_zs)],
    "prop_z": [min(prop_zs), max(prop_zs)],
    "cameras": cameras,
    "lights": lights,
}}))
"""
    v_res = _run_blender_expr(verify_code)
    assert v_res.returncode == 0, v_res.stderr + "\n" + v_res.stdout
    marker = [ln for ln in v_res.stdout.splitlines() if ln.startswith("M6_JSON=")]
    assert len(marker) == 1, v_res.stdout
    data = json.loads(marker[0][len("M6_JSON=") :])

    assert data["prop_empty_type"] == "EMPTY"
    assert data["prop_mesh_count"] == 2
    assert data["stand_mesh_count"] == 1
    assert data["stand_z"] == pytest.approx([0.0, 0.5], abs=1e-4)
    # prop.glb sits flush on top of stand (z = 0.5 -> 1.5)!
    assert data["prop_z"] == pytest.approx([0.5, 1.5], abs=1e-4)
    # Extra camera/light inside .glb and .blend were skipped!
    assert data["cameras"] == ["engine_camera"]
    assert len(data["lights"]) == 3
    assert all("extra_light" not in name and "_studio" in name for name in data["lights"])

    # Smoke render 1 frame via worker.py with --root
    w_res = subprocess.run(
        [
            BLENDER_BIN,
            "--factory-startup",
            "-b",
            "-P",
            str(WORKER_PY),
            "--",
            "--ir",
            str(ir_path),
            "--mode",
            "preview",
            "--out",
            str(root),
            "--root",
            str(root),
            "--frames",
            "0-0",
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert w_res.returncode == 0, w_res.stderr + "\n" + w_res.stdout
    assert (root / "out" / "frame_000000.png").is_file()
