"""P3 Asset Ergonomics tests: height normalization, dynamic attach, `assets add`, and animation clips."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import struct

import pytest

from engine_core.cli import main as cli_main
from engine_core.compile import compile_file, compile_text
from engine_core.errors import Stage1Error
from test_m1_executor import BLENDER_SRC, _run_blender_expr, requires_blender


def _build_box_glb(out_path: Path, min_xyz: tuple[float, float, float], max_xyz: tuple[float, float, float]) -> str:
    """Writes a valid glTF 2.0 binary (.glb) box with arbitrary authoring bounds and returns its SHA-256."""
    x0, y0, z0 = min_xyz
    x1, y1, z1 = max_xyz
    verts = [
        (x0, y0, z0),
        (x1, y0, z0),
        (x1, y1, z0),
        (x0, y1, z0),
        (x0, y0, z1),
        (x1, y0, z1),
        (x1, y1, z1),
        (x0, y1, z1),
    ]
    indices = [
        0, 2, 1, 0, 3, 2,
        4, 5, 6, 4, 6, 7,
        0, 1, 5, 0, 5, 4,
        2, 3, 7, 2, 7, 6,
        0, 4, 7, 0, 7, 3,
        1, 2, 6, 1, 6, 5,
    ]
    pos_bytes = b"".join(struct.pack("<fff", *v) for v in verts)
    idx_bytes = struct.pack(f"<{len(indices)}H", *indices)
    bin_chunk = pos_bytes + idx_bytes
    while len(bin_chunk) % 4 != 0:
        bin_chunk += b"\x00"

    gltf = {
        "asset": {"version": "2.0", "generator": "p3-test"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"name": "BoxNode", "mesh": 0}],
        "meshes": [{"name": "BoxMesh", "primitives": [{"attributes": {"POSITION": 0}, "indices": 1}]}],
        "buffers": [{"byteLength": len(bin_chunk)}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(pos_bytes), "target": 34962},
            {"buffer": 0, "byteOffset": len(pos_bytes), "byteLength": len(idx_bytes), "target": 34963},
        ],
        "accessors": [
            {
                "bufferView": 0,
                "componentType": 5126,
                "count": len(verts),
                "type": "VEC3",
                "min": [x0, y0, z0],
                "max": [x1, y1, z1],
            },
            {
                "bufferView": 1,
                "componentType": 5123,
                "count": len(indices),
                "type": "SCALAR",
            },
        ],
    }
    json_bytes = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    while len(json_bytes) % 4 != 0:
        json_bytes += b" "

    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_chunk)
    glb = (
        b"glTF"
        + struct.pack("<II", 2, total_len)
        + struct.pack("<II", len(json_bytes), 0x4E4F534A)
        + json_bytes
        + struct.pack("<II", len(bin_chunk), 0x004E4942)
        + bin_chunk
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(glb)
    return hashlib.sha256(glb).hexdigest()


def test_p3_height_normalization_dynamic_attach_and_clips(tmp_path: Path) -> None:
    # Tall asset authored at height 4.0m (z in [0, 4]), normalized to 2.0m -> rest_scale = 0.5
    glb_path = tmp_path / "assets" / "totem.glb"
    sha = _build_box_glb(glb_path, (-0.5, -0.5, 0.0), (0.5, 0.5, 4.0))
    sidecar = {
        "asset_id": "totem",
        "source": "totem.glb",
        "sha256": sha,
        "blender_version": "5.3.0",
        "bbox": {"min": [-0.5, -0.5, 0.0], "max": [0.5, 0.5, 4.0]},
        "anchors": {
            "top": [0.0, 0.0, 4.0],
            "bottom": [0.0, 0.0, 0.0],
            "left_edge": [-0.5, 0.0, 2.0],
            "right_edge": [0.5, 0.0, 2.0],
            "front_edge": [0.0, -0.5, 2.0],
            "back_edge": [0.0, 0.5, 2.0],
            "center": [0.0, 0.0, 2.0],
        },
        "segments": {"x": 2, "y": 2, "z": 20},
        "triangles": 12,
        "clips": [
            {"name": "idle", "frames": 24, "fps": 24, "root_motion": False},
            {"name": "dash", "frames": 48, "fps": 24, "root_motion": True},
        ],
    }
    glb_path.with_suffix(".assetinfo.json").write_text(json.dumps(sidecar, indent=2), encoding="utf-8")

    cfg_path = tmp_path / "scene.yaml"
    cfg_path.write_text(
        """
video: {length: 4s, fps: 24, size: 640x360, quality: low}
objects:
  carrier:
    position: center
    parts:
      mast:
        asset: assets/totem.glb
        normalize: {height: 2.0}
    controls:
      grow_z: {part: mast, type: scale, axis: z}
    states:
      rest: {grow_z: 1.0}
      tall: {grow_z: 1.5}
  badge:
    attach_to: carrier.mast.top
    parts:
      puck: {shape: box, size: [0.3, 0.3, 0.1], color: red}
story:
  - {object: carrier, from: rest, to: tall, time: 0-2s}
  - {object: carrier, play: idle, time: 0-1s, loop: true}
  - {object: carrier, play: dash, time: 1-2s, speed: 2.0}
output: out.mp4
""",
        encoding="utf-8",
    )

    compiled = compile_file(cfg_path, project_root=tmp_path)
    ir = compiled.ir
    assert "rest_scale" in ir.features
    assert "clips" in ir.features

    nodes = {n.id: n for n in ir.objects}
    # Height normalized from 4.0m to 2.0m -> scale = 0.5
    assert nodes["carrier.mast"].transform.scale == pytest.approx((0.5, 0.5, 0.5))

    # Dynamic object attachment to carrier.mast.top (scaled height = 2.0m -> z = 2.0)
    assert nodes["badge"].parent == "carrier.mast"
    assert nodes["badge"].attach is not None
    assert nodes["badge"].attach.to == "carrier.mast"
    assert nodes["badge"].attach.anchor == "top"
    assert nodes["badge"].transform.location[2] == pytest.approx(2.0)

    # `scale_to: 1.5` multiplied by rest_scale 0.5 -> 0.75
    s_trk = next(t for t in ir.tracks if t.target.object == "carrier.mast" and t.target.channel == "scale.z")
    assert s_trk.keys[-1].value == pytest.approx(0.75)

    # Clips compiled into IR clips list; dash (48 frames @ speed 2.0 -> 24 frames in 24-frame window) emits W_ROOT_MOTION
    assert ir.clips is not None and len(ir.clips) == 2
    assert ir.clips[0].clip == "idle" and ir.clips[0].repeat == 1
    assert ir.clips[1].clip == "dash" and ir.clips[1].duration_frames == 24
    warn_codes = {w.code for w in compiled.warnings}
    assert "W_ROOT_MOTION" in warn_codes


def test_p3_unknown_clip_raises_e_unknown_clip(tmp_path: Path) -> None:
    glb_path = tmp_path / "assets" / "rig.glb"
    sha = _build_box_glb(glb_path, (-0.5, -0.5, 0.0), (0.5, 0.5, 1.0))
    sidecar = {
        "asset_id": "rig",
        "source": "rig.glb",
        "sha256": sha,
        "blender_version": "5.3.0",
        "bbox": {"min": [-0.5, -0.5, 0.0], "max": [0.5, 0.5, 1.0]},
        "anchors": {"top": [0.0, 0.0, 1.0], "bottom": [0.0, 0.0, 0.0], "center": [0.0, 0.0, 0.5]},
        "segments": {"x": 2, "y": 2, "z": 2},
        "clips": [{"name": "wave", "frames": 24, "fps": 24, "root_motion": False}],
    }
    glb_path.with_suffix(".assetinfo.json").write_text(json.dumps(sidecar), encoding="utf-8")

    with pytest.raises(Stage1Error) as exc_info:
        compile_text(
            """
video: {length: 2s, fps: 24, size: 320x240, quality: low}
objects:
  bot:
    parts: {body: {asset: assets/rig.glb}}
story:
  - {object: bot, play: nonexistent_clip, time: 0-1s}
output: out.mp4
""",
            project_root=tmp_path,
        )
    assert exc_info.value.items[0].code == "E_UNKNOWN_CLIP"


# ---------------------------------------------------------------------------
# Headless Blender P3 test: `assets add` + NLA clip placement + X_CLIP_NOT_FOUND
# ---------------------------------------------------------------------------


@requires_blender
def test_blender_p3_assets_add_and_clip_playback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    glb_path = tmp_path / "assets" / "walker.glb"
    sha = _build_box_glb(glb_path, (-0.4, 0.0, -0.4), (0.4, 1.6, 0.4))

    blender_exe = _run_blender_expr("print('OK')").args[0]
    rc_add = cli_main(["assets", "add", str(glb_path), "--blender-bin", blender_exe, "--json"])
    assert rc_add == 0
    sidecar_path = glb_path.with_suffix(".assetinfo.json")
    assert sidecar_path.is_file()
    sidecar_data = json.loads(sidecar_path.read_text(encoding="utf-8"))
    assert sidecar_data["sha256"] == sha

    # Inject a clip into the sidecar and verify NLA strip creation in Blender
    sidecar_data["clips"] = [{"name": "walk_cycle", "frames": 24, "fps": 24, "root_motion": False}]
    sidecar_path.write_text(json.dumps(sidecar_data, indent=2), encoding="utf-8")

    cfg_path = tmp_path / "walk.yaml"
    cfg_path.write_text(
        """
video: {length: 1s, fps: 24, size: 320x240, quality: low}
objects:
  actor:
    parts:
      mesh_part: {asset: assets/walker.glb, normalize: {height: 1.0}}
story:
  - {object: actor, play: walk_cycle, time: 0-1s}
output: walk.mp4
""",
        encoding="utf-8",
    )
    compiled = compile_file(cfg_path, project_root=tmp_path)
    ir_path = tmp_path / "walk.ir.json"
    ir_path.write_text(compiled.ir_json, encoding="utf-8")

    probe = f"""
import json, sys
sys.path.insert(0, {str(BLENDER_SRC)!r})
import bpy
from engine_blender.build.scene_setup import build_scene_from_ir

with open({str(ir_path)!r}, "r", encoding="utf-8") as f:
    ir = json.load(f)

# Create an action named walk_cycle so NLA strip placement can be inspected
act = bpy.data.actions.new("walk_cycle")
built = build_scene_from_ir(ir, project_root={str(tmp_path)!r})
mesh_obj = built["objects"]["actor.mesh_part"].children[0]
strips = [s.name for trk in mesh_obj.animation_data.nla_tracks for s in trk.strips]
print("P3_PROBE=" + json.dumps({{"scale_z": round(float(built["objects"]["actor.mesh_part"].scale.z), 4), "strips": strips}}))
"""
    res = _run_blender_expr(probe)
    assert res.returncode == 0, res.stderr + "\n" + res.stdout
    marker = [ln for ln in res.stdout.splitlines() if ln.startswith("P3_PROBE=")]
    assert len(marker) == 1
    info = json.loads(marker[0][len("P3_PROBE=") :])
    assert info["scale_z"] == pytest.approx(0.625)
    assert info["strips"] == ["walk_cycle"]
