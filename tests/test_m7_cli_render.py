"""M7 tests: check/preview/render CLI, frame slicing, final render, and built-in MP4."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from engine_ir.branding import BRAND
from engine_core.cli import main as cli_main
from engine_core.executor import validate_frames_slice
from test_m1_executor import BLENDER_BIN, _read_png_dimensions, requires_blender

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures"


# ---------------------------------------------------------------------------
# CLI unit & error-forwarding tests (no Blender required)
# ---------------------------------------------------------------------------


def test_cli_frames_validation_and_check_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cfg = tmp_path / "warn.yaml"
    cfg.write_text(
        "video: {length: 2s, fps: 10, size: 640x480, quality: low}\n"
        "objects:\n"
        "  plant:\n"
        "    parts:\n"
        "      stem: {shape: cylinder, size: [0.1, 0.1, 1.0]}\n"
        "      leaf: {shape: box, size: [0.2, 0.1, 0.05], attach_to: stem.top}\n"
        "    controls: {b: {part: stem, type: bend, axis: x}}\n"
        "    states: {s0: {b: 0}, s1: {b: 30}}\n"
        "story: [{object: plant, from: s0, to: s1, time: 0-1s}]\n"
        "output: out.mp4\n",
        encoding="utf-8",
    )
    assert cli_main(["check", str(cfg), "--json"]) == 0
    out_data = json.loads(capsys.readouterr().out)
    assert out_data["status"] == "ok"
    assert out_data["warnings"][0]["code"] == "W_RIGID_ON_DEFORM"

    # Bad --frames slice -> exit code 1
    assert cli_main(["preview", str(cfg), "--frames", "10-5"]) == 1
    assert cli_main(["preview", str(cfg), "--frames", "0-999"]) == 1
    assert cli_main(["preview", str(cfg), "--frames", "bad"]) == 1
    assert validate_frames_slice("0-20", 0, 20) == "0-20"


def test_cli_missing_blender_and_stage2_error_forwarding(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import engine_core.executor as exec_mod

    monkeypatch.setattr(exec_mod, "find_blender_executable", lambda: None)
    rc = cli_main(["preview", str(FIXTURES_DIR / "ball_bounce.yaml"), "--out", str(tmp_path)])
    assert rc == 3
    err_txt = capsys.readouterr().err
    assert "X_BUILD_FAILED" in err_txt

    # Simulate Stage 2 returning ENGINE_ERROR with original YAML source location
    monkeypatch.setattr(exec_mod, "find_blender_executable", lambda: "fake-blender")

    def _fake_subproc_run(*_args, **_kwargs):
        payload = {
            "code": "X_KEYFRAME_MISMATCH",
            "message": "Track 't1' expected 7 keyframes, got 6",
            "src": {"file": "ball_bounce.yaml", "line": 24, "column": 5, "yaml_path": "story[0]"},
            "hint": None,
        }
        return subprocess.CompletedProcess(
            args=[],
            returncode=3,
            stdout="",
            stderr=f"ENGINE_ERROR {json.dumps(payload, sort_keys=True)}\n",
        )

    monkeypatch.setattr(subprocess, "run", _fake_subproc_run)
    rc2 = cli_main(["render", str(FIXTURES_DIR / "ball_bounce.yaml"), "--out", str(tmp_path)])
    assert rc2 == 3
    err2 = capsys.readouterr().err
    assert "X_KEYFRAME_MISMATCH" in err2
    assert "ball_bounce.yaml:24:5" in err2

    rc3 = cli_main(["render", str(FIXTURES_DIR / "ball_bounce.yaml"), "--out", str(tmp_path), "--json"])
    assert rc3 == 3
    err3 = json.loads(capsys.readouterr().err)
    assert err3["code"] == "X_KEYFRAME_MISMATCH"
    assert err3["src"]["line"] == 24


# ---------------------------------------------------------------------------
# End-to-end Blender M7 tests: preview, final render, slicing, built-in MP4
# ---------------------------------------------------------------------------


@requires_blender
def test_cli_preview_and_final_frame_slicing_on_ball_bounce(tmp_path: Path) -> None:
    prev_out = tmp_path / "prev"
    rc_prev = cli_main(
        [
            "preview",
            str(FIXTURES_DIR / "ball_bounce.yaml"),
            "--out",
            str(prev_out),
            "--frames",
            "40-41",
        ]
    )
    assert rc_prev == 0
    p40 = prev_out / "video" / "frame_000040.png"
    p41 = prev_out / "video" / "frame_000041.png"
    assert p40.is_file() and p41.is_file()
    assert _read_png_dimensions(p40) == (960, 540)
    assert _read_png_dimensions(p41) == (960, 540)

    final_out = tmp_path / "final"
    rc_fin = cli_main(
        [
            "render",
            str(FIXTURES_DIR / "ball_bounce.yaml"),
            "--out",
            str(final_out),
            "--frames",
            "40-40",
        ]
    )
    assert rc_fin == 0
    f40 = final_out / "video" / "frame_000040.png"
    assert f40.is_file()
    assert _read_png_dimensions(f40) == (1920, 1080)


@requires_blender
def test_cli_full_render_both_modes_mp4_without_external_ffmpeg(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Strip PATH so no external `ffmpeg` binary can be invoked by accident
    assert BLENDER_BIN is not None
    monkeypatch.setenv(f"{BRAND.env_prefix}_BLENDER_BIN", BLENDER_BIN)
    monkeypatch.setenv("PATH", "")

    cfg = tmp_path / "mini_bounce.yaml"
    cfg.write_text(
        "video: {length: 1s, fps: 12, size: 320x180, quality: low, seed: 1}\n"
        "actions:\n"
        "  hop:\n"
        "    steps:\n"
        "      - {at: 0%, up: 0}\n"
        "      - {at: 50%, up: 0.5, ease: ease_out}\n"
        "      - {at: 100%, up: 0, ease: ease_in}\n"
        "objects:\n"
        "  pad: {parts: {top: {shape: box, size: [1.0, 1.0, 0.1], color: gray}}}\n"
        "  ball: {on_top_of: pad, parts: {body: {shape: sphere, size: 0.25, color: red}}}\n"
        "story: [{object: ball, do: hop, time: 0-1s}]\n"
        "scene: {floor: {color: gray}, background: soft_blue, light: morning}\n"
        "output: anim.mp4\n",
        encoding="utf-8",
    )

    prev_dir = tmp_path / "out_preview"
    assert cli_main(["preview", str(cfg), "--out", str(prev_dir)]) == 0
    prev_mp4 = prev_dir / "anim.mp4"
    assert prev_mp4.is_file()
    prev_bytes = prev_mp4.read_bytes()
    assert len(prev_bytes) > 1000
    assert b"ftyp" in prev_bytes[:32]

    final_dir = tmp_path / "out_final"
    assert cli_main(["render", str(cfg), "--out", str(final_dir)]) == 0
    final_mp4 = final_dir / "anim.mp4"
    assert final_mp4.is_file()
    final_bytes = final_mp4.read_bytes()
    assert len(final_bytes) > 1000
    assert b"ftyp" in final_bytes[:32]


@requires_blender
def test_cli_png_sequence_output_format(tmp_path: Path) -> None:
    cfg = tmp_path / "seq.yaml"
    cfg.write_text(
        "video: {length: 0.5s, fps: 8, size: 160x120, quality: low}\n"
        "objects: {box_a: {parts: {body: {shape: box, size: 0.5, color: blue}}}}\n"
        "output: {path: frames_out, format: png_sequence}\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "seq_out"
    assert cli_main(["preview", str(cfg), "--out", str(out_dir)]) == 0
    seq_folder = out_dir / "frames_out"
    assert [p.name for p in sorted(seq_folder.glob("*.png"))] == [
        "frame_000000.png",
        "frame_000001.png",
        "frame_000002.png",
        "frame_000003.png",
        "frame_000004.png",
    ]
