"""P1 Batch 1 tests: static layout lock (Section 27.1) and diagnostic views / contact sheet (Section 27.3)."""

from __future__ import annotations

import json
from pathlib import Path
import struct
import zlib

import pytest

from engine_core.cli import main as cli_main
from engine_core.views import DEFAULT_DIAGNOSTIC_VIEWS, build_contact_sheet, parse_views_arg
from test_m1_executor import _read_png_dimensions, requires_blender


def _write_solid_png(path: Path, width: int, height: int, rgb: tuple[int, int, int]) -> None:
    """Writes a minimal valid 8-bit RGB PNG using only the standard library."""
    raw_rows = bytearray()
    row_bytes = bytes(rgb) * width
    for _ in range(height):
        raw_rows.append(0)  # filter 0 (None)
        raw_rows.extend(row_bytes)

    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(raw_rows))
    png_bytes = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png_bytes)


# ---------------------------------------------------------------------------
# Section 27.1: Layout lock tests (no Blender required)
# ---------------------------------------------------------------------------


def test_layout_lock_ignores_lookdev_and_catches_geometry_changes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg_path = tmp_path / "scene.yaml"
    lock_path = tmp_path / "layout.lock.json"

    base_yaml = """
video: {length: 2s, fps: 24, size: 640x480, quality: low}
actions:
  bob:
    steps:
      - {at: 0%, up: 0}
      - {at: 100%, up: 0.5}
objects:
  plinth:
    parts:
      base: {shape: box, size: [2.0, 2.0, 0.2], color: gray}
  hero:
    on_top_of: plinth
    parts:
      body: {shape: box, size: [0.5, 0.5, 0.5], color: red}
story:
  - {object: hero, do: bob, time: 0-1s}
scene: {floor: {color: gray}, background: soft_blue, light: morning}
camera: {view: front, shot: medium, look_at: plinth}
output: video.mp4
"""
    cfg_path.write_text(base_yaml, encoding="utf-8")

    # 1. Write lock
    rc_write = cli_main(["check", str(cfg_path), "--write-lock", str(lock_path), "--json"])
    assert rc_write == 0
    write_out = json.loads(capsys.readouterr().out)
    assert write_out["status"] == "ok"
    assert len(write_out["digest"]) == 64

    lock_doc = json.loads(lock_path.read_text(encoding="utf-8"))
    assert lock_doc["lock_version"] == 1
    assert set(lock_doc["nodes"].keys()) == {"plinth", "plinth.base", "hero", "hero.body"}
    assert "tracks" not in lock_doc

    # 2. Look-dev edits (colors, lights, camera, line shifts) MUST pass --lock
    lookdev_yaml = """
# Added comments shifting YAML line numbers
video: {length: 2s, fps: 24, size: 640x480, quality: high}
actions:
  bob:
    steps:
      - {at: 0%, up: 0}
      - {at: 100%, up: 0.5}
objects:
  plinth:
    parts:
      base: {shape: box, size: [2.0, 2.0, 0.2], color: "#111318"}
  hero:
    on_top_of: plinth
    parts:
      body: {shape: box, size: [0.5, 0.5, 0.5], color: "#00AAFF"}
story:
  - {object: hero, do: bob, time: 0-1s}
scene: {floor: {color: "#090A0D"}, background: "#050608", light: sunset}
camera: {view: three_quarter, shot: close, look_at: hero}
output: final_lookdev.mp4
"""
    cfg_path.write_text(lookdev_yaml, encoding="utf-8")
    rc_lookdev = cli_main(["check", str(cfg_path), "--lock", str(lock_path), "--json"])
    assert rc_lookdev == 0
    _ = capsys.readouterr()

    # 3. Changing a part's size MUST fail with E_LAYOUT_CHANGED and name the node & fields
    moved_yaml = lookdev_yaml.replace("size: [0.5, 0.5, 0.5]", "size: [0.8, 0.5, 0.5]")
    cfg_path.write_text(moved_yaml, encoding="utf-8")
    rc_fail = cli_main(["check", str(cfg_path), "--lock", str(lock_path), "--json"])
    assert rc_fail == 1
    err_payload = json.loads(capsys.readouterr().err)
    assert err_payload["code"] == "E_LAYOUT_CHANGED"
    assert "hero.body" in err_payload["message"]
    assert err_payload["details"]["changed"]["hero.body"] == ["geometry.size"]


def test_layout_lock_with_tracks_and_added_removed_nodes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg_path = tmp_path / "scene.yaml"
    lock_path = tmp_path / "tracks.lock.json"

    cfg_path.write_text(
        """
video: {length: 2s, fps: 24, size: 320x240, quality: low}
actions:
  lift:
    steps:
      - {at: 0%, up: 0}
      - {at: 100%, up: 1}
objects:
  box_a:
    parts: {body: {shape: box, size: 1}}
story:
  - {object: box_a, do: lift, time: 0-1s}
output: video.mp4
""",
        encoding="utf-8",
    )
    assert cli_main(["check", str(cfg_path), "--write-lock", str(lock_path), "--lock-tracks"]) == 0
    _ = capsys.readouterr()

    # Modifying animation distance with --lock-tracks fails with E_LAYOUT_CHANGED
    cfg_path.write_text(
        """
video: {length: 2s, fps: 24, size: 320x240, quality: low}
actions:
  lift:
    steps:
      - {at: 0%, up: 0}
      - {at: 100%, up: 2}
objects:
  box_a:
    parts: {body: {shape: box, size: 1}}
story:
  - {object: box_a, do: lift, time: 0-1s}
output: video.mp4
""",
        encoding="utf-8",
    )
    rc_trk = cli_main(["check", str(cfg_path), "--lock", str(lock_path), "--lock-tracks", "--json"])
    assert rc_trk == 1
    err_trk = json.loads(capsys.readouterr().err)
    assert err_trk["code"] == "E_LAYOUT_CHANGED"
    assert err_trk["details"]["tracks_changed"] is True

    # Adding a new object fails and lists it in `added`
    cfg_path.write_text(
        """
video: {length: 2s, fps: 24, size: 320x240, quality: low}
actions:
  lift:
    steps:
      - {at: 0%, up: 0}
      - {at: 100%, up: 1}
objects:
  box_a:
    parts: {body: {shape: box, size: 1}}
  extra_prop:
    position: left
    parts: {sphere_p: {shape: sphere, size: 0.3}}
story:
  - {object: box_a, do: lift, time: 0-1s}
output: video.mp4
""",
        encoding="utf-8",
    )
    rc_add = cli_main(["check", str(cfg_path), "--lock", str(lock_path), "--json"])
    assert rc_add == 1
    err_add = json.loads(capsys.readouterr().err)
    assert err_add["code"] == "E_LAYOUT_CHANGED"
    assert "extra_prop" in err_add["details"]["added"]
    assert "extra_prop.sphere_p" in err_add["details"]["added"]


# ---------------------------------------------------------------------------
# Section 27.3: Diagnostic views & contact sheet unit tests
# ---------------------------------------------------------------------------


def test_parse_views_and_contact_sheet_order(tmp_path: Path) -> None:
    assert parse_views_arg(None) == list(DEFAULT_DIAGNOSTIC_VIEWS)
    assert parse_views_arg("three_quarter,front,top") == ["three_quarter", "front", "top"]

    pytest.importorskip("PIL")
    from PIL import Image

    ordered_views = [
        ("top", (220, 40, 40)),
        ("front", (40, 220, 40)),
        ("left", (40, 40, 220)),
        ("three_quarter", (220, 220, 40)),
    ]
    view_pairs: list[tuple[str, Path]] = []
    for vname, rgb in ordered_views:
        p = tmp_path / "views" / vname / "frame_000000.png"
        _write_solid_png(p, 80, 60, rgb)
        view_pairs.append((vname, p))

    sheet_path = tmp_path / "views" / "contact_sheet_frame_000000.png"
    build_contact_sheet(view_pairs, sheet_path)
    assert sheet_path.is_file()

    # 4 views -> 3 cols x 2 rows; cell_w = 80 + 24 = 104, cell_h = 60 + 28 + 24 = 112
    assert _read_png_dimensions(sheet_path) == (312, 224)
    with Image.open(sheet_path) as sheet_im:
        # Sample center of each tile in reading order to verify view placement order
        expected_centers = [
            ((0 * 104) + 12 + 40, (0 * 112) + 12 + 30, (220, 40, 40)),
            ((1 * 104) + 12 + 40, (0 * 112) + 12 + 30, (40, 220, 40)),
            ((2 * 104) + 12 + 40, (0 * 112) + 12 + 30, (40, 40, 220)),
            ((0 * 104) + 12 + 40, (1 * 112) + 12 + 30, (220, 220, 40)),
        ]
        for cx, cy, expected_rgb in expected_centers:
            assert sheet_im.getpixel((cx, cy)) == expected_rgb


# ---------------------------------------------------------------------------
# Section 27.3: End-to-end Blender diagnostic views & contact sheet
# ---------------------------------------------------------------------------


@requires_blender
def test_blender_diagnostic_views_and_contact_sheet(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pytest.importorskip("PIL")
    from PIL import Image

    cfg_path = tmp_path / "diag.yaml"
    cfg_path.write_text(
        """
video: {length: 1s, fps: 24, size: 320x240, quality: low, seed: 7}
objects:
  pedestal:
    parts:
      base: {shape: box, size: [1.2, 0.8, 0.3], color: red}
      peg: {shape: cylinder, size: [0.2, 0.2, 0.4], attach_to: base.top, color: blue}
scene: {floor: {color: gray}, background: soft_blue, light: studio}
camera: {view: front, shot: medium, look_at: pedestal}
output: diag.mp4
""",
        encoding="utf-8",
    )

    out_a = tmp_path / "run_a"
    out_b = tmp_path / "run_b"
    rc_a = cli_main(
        [
            "preview",
            str(cfg_path),
            "--views",
            "front,top,three_quarter",
            "--frame",
            "0",
            "--contact-sheet",
            "--out",
            str(out_a),
            "--json",
        ]
    )
    assert rc_a == 0
    res_a = json.loads(capsys.readouterr().out)
    assert res_a["views"] == ["front", "top", "three_quarter"]
    sheet_a = Path(res_a["contact_sheet"])
    assert sheet_a.is_file()

    for v in ("front", "top", "three_quarter"):
        frame_png = out_a / "views" / v / "frame_000000.png"
        assert frame_png.is_file()
        assert _read_png_dimensions(frame_png) == (160, 120)

    # Re-running with same config and seed produces pixel-identical view images
    rc_b = cli_main(
        [
            "preview",
            str(cfg_path),
            "--views",
            "front,top,three_quarter",
            "--frame",
            "0",
            "--out",
            str(out_b),
        ]
    )
    assert rc_b == 0
    for v in ("front", "top", "three_quarter"):
        with Image.open(out_a / "views" / v / "frame_000000.png") as im_a, Image.open(
            out_b / "views" / v / "frame_000000.png"
        ) as im_b:
            assert im_a.size == im_b.size == (160, 120)
            assert im_a.tobytes() == im_b.tobytes()
