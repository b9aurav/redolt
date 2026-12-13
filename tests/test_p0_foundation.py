"""P0 Foundation tests: track joining, sub-frame steps, attach ordering, heavy assets, CLI, and greybox."""

from __future__ import annotations

import copy
import json
from pathlib import Path
import struct
import zlib

import pytest

from engine_core.cli import main as cli_main
from engine_core.compile import compile_file, compile_text
from engine_core.errors import Stage1Error
from engine_ir import IRMigrationError, migrate_ir_dict
from test_m0_ir_schema import SECTION_6_EXAMPLE_IR
from test_m1_executor import BLENDER_SRC, _read_png_dimensions, _run_blender_expr, requires_blender


def _read_png_rgba_pixels(png_path: Path) -> tuple[int, int, bytes]:
    raw = png_path.read_bytes()
    assert raw[:8] == b"\x89PNG\r\n\x1a\n"
    pos = 8
    width = height = 0
    idat_chunks: list[bytes] = []
    while pos < len(raw):
        length = struct.unpack(">I", raw[pos : pos + 4])[0]
        ctype = raw[pos + 4 : pos + 8]
        chunk_data = raw[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            width, height = struct.unpack(">II", chunk_data[:8])
        elif ctype == b"IDAT":
            idat_chunks.append(chunk_data)
        elif ctype == b"IEND":
            break
    decompressed = zlib.decompress(b"".join(idat_chunks))
    return width, height, decompressed


# ---------------------------------------------------------------------------
# Section 10 & 19: Track joining (overlapping, touching, disjoint)
# ---------------------------------------------------------------------------


def test_track_joining_overlapping_touching_and_disjoint() -> None:
    # 1. Overlapping -> E_CONFLICT
    overlap_cfg = """
video: {length: 4s, fps: 24, size: 640x480, quality: low}
actions:
  lift:
    steps:
      - {at: 0%, up: 0}
      - {at: 100%, up: 1}
objects:
  box_a:
    parts: {body: {shape: box, size: 1}}
story:
  - {object: box_a, do: lift, time: 0-2s}
  - {object: box_a, do: lift, time: 1-3s}
output: out.mp4
"""
    with pytest.raises(Stage1Error) as exc_ov:
        compile_text(overlap_cfg)
    assert exc_ov.value.items[0].code == "E_CONFLICT"

    # 2. Touching with equal values -> merged into single key with outgoing easing
    touch_ok_cfg = """
video: {length: 4s, fps: 24, size: 640x480, quality: low}
actions:
  first:
    steps:
      - {at: 0%, up: 0}
      - {at: 100%, up: 1, ease: ease_in}
  second:
    steps:
      - {at: 0%, up: 0}
      - {at: 100%, up: 1, ease: ease_out}
objects:
  box_a:
    parts: {body: {shape: box, size: 1}}
story:
  - {object: box_a, do: first, time: 0-1s}
  - {object: box_a, do: second, time: 1-2s}
output: out.mp4
"""
    compiled_touch = compile_text(touch_ok_cfg)
    assert len(compiled_touch.ir.tracks) == 1
    keys = compiled_touch.ir.tracks[0].keys
    assert [(k.frame, k.value, k.easing) for k in keys] == [
        (0, 0.0, "ease_in"),
        (24, 1.0, "ease_out"),
        (48, 2.0, "linear"),
    ]

    # 3. Touching with unequal values -> E_CONFLICT
    touch_bad_cfg = """
video: {length: 4s, fps: 24, size: 640x480, quality: low}
objects:
  door:
    parts: {panel: {shape: box, size: [1, 0.1, 2]}}
    controls: {swing: {part: panel, type: rotate, axis: z}}
    states:
      s0: {swing: 0}
      s1: {swing: 45}
      s2: {swing: 90}
story:
  - {object: door, from: s0, to: s1, time: 0-1s}
  - {object: door, from: s2, to: s0, time: 1-2s}
output: out.mp4
"""
    with pytest.raises(Stage1Error) as exc_tb:
        compile_text(touch_bad_cfg)
    assert exc_tb.value.items[0].code == "E_CONFLICT"

    # 4. Disjoint -> merged into one F-curve with 'step' hold across idle gap
    disjoint_cfg = """
video: {length: 4s, fps: 24, size: 640x480, quality: low}
actions:
  step_up:
    steps:
      - {at: 0%, up: 0}
      - {at: 100%, up: 1}
objects:
  box_a:
    parts: {body: {shape: box, size: 1}}
story:
  - {object: box_a, do: step_up, time: 0-1s}
  - {object: box_a, do: step_up, time: 2-3s}
output: out.mp4
"""
    compiled_disjoint = compile_text(disjoint_cfg)
    assert len(compiled_disjoint.ir.tracks) == 1
    assert [(k.frame, k.value, k.easing) for k in compiled_disjoint.ir.tracks[0].keys] == [
        (0, 0.0, "linear"),
        (24, 1.0, "step"),
        (48, 1.0, "linear"),
        (72, 2.0, "linear"),
    ]


# ---------------------------------------------------------------------------
# Section 5.4: Sub-frame steps error
# ---------------------------------------------------------------------------


def test_sub_frame_steps_raise_time_range() -> None:
    cfg = """
video: {length: 2s, fps: 10, size: 640x480, quality: low}
actions:
  fast_pulse:
    repeat: 10
    steps:
      - {at: 0%, up: 0}
      - {at: 50%, up: 0.5}
      - {at: 100%, up: 0}
objects:
  ball:
    parts: {body: {shape: sphere, size: 0.2}}
story:
  - {object: ball, do: fast_pulse, time: 0-1s}
output: out.mp4
"""
    with pytest.raises(Stage1Error) as exc_info:
        compile_text(cfg)
    diag = exc_info.value.items[0]
    assert diag.code == "E_TIME_RANGE"
    assert diag.hint is not None and "repeat length" in diag.hint


# ---------------------------------------------------------------------------
# Section 7.2: Topological ordering and E_ATTACH_CYCLE
# ---------------------------------------------------------------------------


def test_topological_ordering_and_attach_cycles() -> None:
    # Child declared before parent in YAML -> sorted parents-first in IR
    cfg = """
video: {length: 2s, fps: 24, size: 640x480, quality: low}
objects:
  cup:
    on_top_of: table
    parts:
      handle: {shape: box, size: [0.05, 0.05, 0.1], attach_to: body.right_edge}
      body: {shape: cylinder, size: [0.1, 0.1, 0.15]}
  table:
    parts:
      top: {shape: box, size: [1.0, 1.0, 0.1], elevation: 0.8}
output: out.mp4
"""
    compiled = compile_text(cfg)
    ids = [n.id for n in compiled.ir.objects]
    assert ids.index("table") < ids.index("cup")
    assert ids.index("cup.body") < ids.index("cup.handle")

    # Self-cycle on on_top_of -> E_ATTACH_CYCLE
    cyc_obj_cfg = """
video: {length: 2s, fps: 24, size: 640x480, quality: low}
objects:
  a:
    on_top_of: b
    parts: {p: {shape: box, size: 1}}
  b:
    on_top_of: a
    parts: {p: {shape: box, size: 1}}
output: out.mp4
"""
    with pytest.raises(Stage1Error) as exc_obj:
        compile_text(cyc_obj_cfg)
    assert exc_obj.value.items[0].code == "E_ATTACH_CYCLE"

    # Cycle on part attach_to -> E_ATTACH_CYCLE
    cyc_part_cfg = """
video: {length: 2s, fps: 24, size: 640x480, quality: low}
objects:
  a:
    parts:
      p1: {shape: box, size: 1, attach_to: p2.top}
      p2: {shape: box, size: 1, attach_to: p1.top}
output: out.mp4
"""
    with pytest.raises(Stage1Error) as exc_part:
        compile_text(cyc_part_cfg)
    assert exc_part.value.items[0].code == "E_ATTACH_CYCLE"


# ---------------------------------------------------------------------------
# Section 24.2: Heavy asset warnings (W_HEAVY_ASSET)
# ---------------------------------------------------------------------------


def test_heavy_asset_warnings_and_json_check(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    import hashlib

    glb_path = tmp_path / "hero.glb"
    glb_path.write_bytes(b"glTF-dummy-payload")
    sha = hashlib.sha256(glb_path.read_bytes()).hexdigest()

    # 50,000 triangles * 4^1 (pre_subdivide level 1 for 8 segments) = 200,000 > 150,000 -> W_HEAVY_ASSET
    sidecar = {
        "asset_id": "hero",
        "source": "hero.glb",
        "sha256": sha,
        "blender_version": "5.2.0",
        "bbox": {"min": [-0.5, -0.5, 0.0], "max": [0.5, 0.5, 1.0]},
        "anchors": {"top": [0.0, 0.0, 1.0]},
        "segments": {"x": 8, "y": 8, "z": 8},
        "triangles": 50000,
    }
    (tmp_path / "hero.assetinfo.json").write_text(json.dumps(sidecar), encoding="utf-8")

    cfg_path = tmp_path / "heavy.yaml"
    cfg_path.write_text(
        """
video: {length: 2s, fps: 24, size: 640x480, quality: low}
objects:
  actor:
    parts:
      mesh: {asset: hero.glb}
    controls:
      b: {part: mesh, type: bend, axis: x}
output: out.mp4
""",
        encoding="utf-8",
    )
    compiled = compile_file(cfg_path, project_root=tmp_path)
    assert any(w.code == "W_HEAVY_ASSET" for w in compiled.warnings)
    assert compiled.triangle_totals["scene_triangles"] == 200000

    rc = cli_main(["check", str(cfg_path), "--json"])
    assert rc == 0
    out_json = json.loads(capsys.readouterr().out)
    assert out_json["triangles"]["scene_triangles"] == 200000
    assert out_json["warnings"][0]["code"] == "W_HEAVY_ASSET"

    # Legacy sidecar without `triangles` stays valid with zero warnings
    del sidecar["triangles"]
    (tmp_path / "hero.assetinfo.json").write_text(json.dumps(sidecar), encoding="utf-8")
    compiled_legacy = compile_file(cfg_path, project_root=tmp_path)
    assert compiled_legacy.warnings == []


# ---------------------------------------------------------------------------
# Section 20.1 & 27: CLI --frame N, --greybox validation, and migrate-ir
# ---------------------------------------------------------------------------


def test_cli_frame_greybox_and_migrate_ir(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cfg_path = tmp_path / "scene.yaml"
    cfg_path.write_text(
        """
video: {length: 2s, fps: 24, size: 320x240, quality: low}
objects:
  cube:
    parts: {body: {shape: box, size: 1, color: red}}
output: video.mp4
""",
        encoding="utf-8",
    )

    # render --greybox must fail with exit code 1
    rc = cli_main(["render", str(cfg_path), "--greybox", "--json"])
    assert rc == 1
    err = json.loads(capsys.readouterr().err)
    assert err["code"] == "E_SCHEMA"

    # migrate-ir CLI upgrades 0.1.0 IR to 0.2.0
    ir_v1_path = tmp_path / "v1.ir.json"
    ir_v1_path.write_text(json.dumps(SECTION_6_EXAMPLE_IR), encoding="utf-8")
    ir_v2_path = tmp_path / "v2.ir.json"
    rc_mig = cli_main(["migrate-ir", str(ir_v1_path), "-o", str(ir_v2_path), "--json"])
    assert rc_mig == 0
    mig_res = json.loads(capsys.readouterr().out)
    assert mig_res["ir_version"] == "0.2.0"

    migrated = json.loads(ir_v2_path.read_text(encoding="utf-8"))
    assert migrated["ir_version"] == "0.2.0"
    assert "camera" not in migrated
    assert migrated["features"] == ["camera_nodes", "camera_cuts"]
    assert migrated["cuts"] == [{"frame": 0, "camera": "main"}]
    node_ids = [n["id"] for n in migrated["objects"]]
    assert "main" in node_ids and "main.target" in node_ids

    with pytest.raises(IRMigrationError):
        migrate_ir_dict({"ir_version": "1.0.0"})


# ---------------------------------------------------------------------------
# Section 11 & 27.2: Headless Blender startup checks & --greybox preview
# ---------------------------------------------------------------------------


@requires_blender
def test_blender_startup_checks_and_greybox_preview(tmp_path: Path) -> None:
    # 1. Startup checks: X_IR_FEATURE and X_BLENDER_VERSION
    bad_feat_ir = copy.deepcopy(SECTION_6_EXAMPLE_IR)
    bad_feat_ir["features"] = ["nonexistent_future_feature"]
    bad_feat_path = tmp_path / "bad_feat.ir.json"
    bad_feat_path.write_text(json.dumps(bad_feat_ir), encoding="utf-8")

    probe = f"""
import json, sys
sys.path.insert(0, {str(BLENDER_SRC)!r})
from engine_blender.build.errors import EngineBlenderError
from engine_blender.build.scene_setup import validate_ir_envelope
from engine_blender.compat import check_blender_version

out = {{}}
try:
    check_blender_version((4, 5, 0))
except EngineBlenderError as exc:
    out["ver_code"] = exc.code

with open({str(bad_feat_path)!r}, "r", encoding="utf-8") as f:
    ir = json.load(f)
try:
    validate_ir_envelope(ir)
except EngineBlenderError as exc:
    out["feat_code"] = exc.code
    out["feat_msg"] = exc.message

print("P0_CHECK=" + json.dumps(out))
"""
    res = _run_blender_expr(probe)
    assert res.returncode == 0, res.stderr + "\n" + res.stdout
    marker = [ln for ln in res.stdout.splitlines() if ln.startswith("P0_CHECK=")]
    assert len(marker) == 1
    info = json.loads(marker[0][len("P0_CHECK=") :])
    assert info["ver_code"] == "X_BLENDER_VERSION"
    assert info["feat_code"] == "X_IR_FEATURE"
    assert "nonexistent_future_feature" in info["feat_msg"]

    # 2. Greybox preview --frame 0 renders valid PNG with neutral gray shading
    cfg_path = tmp_path / "gb_scene.yaml"
    cfg_path.write_text(
        """
video: {length: 1s, fps: 24, size: 320x240, quality: low}
objects:
  hero:
    parts:
      box_part: {shape: box, size: [1.0, 1.0, 1.0], color: red}
scene: {background: soft_blue, light: sunset}
output: gb_out.mp4
""",
        encoding="utf-8",
    )
    out_normal = tmp_path / "normal"
    out_grey = tmp_path / "grey"
    assert cli_main(["preview", str(cfg_path), "--frame", "0", "--out", str(out_normal)]) == 0
    assert cli_main(["preview", str(cfg_path), "--frame", "0", "--greybox", "--out", str(out_grey)]) == 0

    normal_png = out_normal / "gb_out" / "frame_000000.png"
    grey_png = out_grey / "gb_out" / "frame_000000.png"
    assert normal_png.is_file()
    assert grey_png.is_file()
    assert _read_png_dimensions(normal_png) == _read_png_dimensions(grey_png) == (160, 120)
    _, _, grey_bytes = _read_png_rgba_pixels(grey_png)
    assert len(set(grey_bytes)) > 4
