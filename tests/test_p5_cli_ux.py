"""Tests for live CLI progress streaming and aesthetic terminal UX across all commands."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from engine_core.cli import _ProgressDisplay, main as cli_main
from engine_core.executor import parse_progress_line
from test_m1_executor import requires_blender


def test_parse_progress_line_and_display_formatting() -> None:
    evt = parse_progress_line('ENGINE_PROGRESS {"current": 5, "frame": 4, "phase": "render", "skipped": false, "total": 10}\n')
    assert evt == {"current": 5, "frame": 4, "phase": "render", "skipped": False, "total": 10}
    assert parse_progress_line("Fra:1 Mem:12.00M") is None

    buf = io.StringIO()
    disp = _ProgressDisplay("preview", enabled=True, stream=buf)
    disp.on_event({"phase": "build"})
    disp.on_event({"phase": "render_start", "width": 320, "height": 180, "total": 10})
    disp.on_event(evt)
    disp.finish()

    out = buf.getvalue()
    assert "building scene" in out
    assert "320x180" in out
    assert "5/10 ( 50%)" in out
    assert "frame 4" in out


def test_cli_ux_human_summaries_for_init_check_compile_and_migrate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    proj = tmp_path / "demo"
    assert cli_main(["init", str(proj)]) == 0
    init_out = capsys.readouterr().out
    assert "Initialized starter project" in init_out
    assert "next" in init_out

    cfg = proj / "video.yaml"
    assert cli_main(["check", str(cfg)]) == 0
    chk_out = capsys.readouterr().out
    assert "Check passed" in chk_out
    assert "ir_version" in chk_out

    ir_out = tmp_path / "demo.ir.json"
    assert cli_main(["compile", str(cfg), "-o", str(ir_out)]) == 0
    comp_out = capsys.readouterr().out
    assert "Compiled ->" in comp_out
    assert "features" in comp_out

    assert cli_main(["migrate-ir", str(ir_out), "--to", "0.2.0"]) == 0
    mig_out = capsys.readouterr().out
    assert "Migrated IR ->" in mig_out


@requires_blender
def test_blender_cli_streams_progress_on_stderr_and_stays_clean_in_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = tmp_path / "ux.yaml"
    cfg.write_text(
        """
video: {length: 0.1s, fps: 24, size: 160x90, quality: low}
objects:
  cube:
    parts: {body: {shape: box, size: 1, color: red}}
output: ux.mp4
""",
        encoding="utf-8",
    )

    out_dir = tmp_path / "out_human"
    rc = cli_main(["preview", str(cfg), "--frame", "0", "--out", str(out_dir)])
    assert rc == 0
    captured = capsys.readouterr()
    assert "Rendered (preview) ->" in captured.out
    assert "resolution" in captured.out
    assert "building scene" in captured.err
    assert "1/1 (100%)" in captured.err

    # --json mode must keep stdout valid JSON and not emit progress bar noise
    out_dir_j = tmp_path / "out_json"
    rc_j = cli_main(["preview", str(cfg), "--frame", "0", "--out", str(out_dir_j), "--json"])
    assert rc_j == 0
    cap_j = capsys.readouterr()
    payload = json.loads(cap_j.out)
    assert payload["status"] == "ok"
    assert "elapsed_s" in payload
    assert "building scene" not in cap_j.err
