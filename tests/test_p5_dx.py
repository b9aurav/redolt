"""P5 Batch 1 DX tests: `init`, `--resume`, `frame-strip`, and `output.final.denoise`."""

from __future__ import annotations

import json
from pathlib import Path
import time

import pytest

from engine_core.cli import main as cli_main
from engine_core.compile import compile_file, compile_text
from test_m1_executor import requires_blender


def test_p5_init_scaffolds_compilable_starter_project(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    proj_dir = tmp_path / "my_scene"
    rc = cli_main(["init", str(proj_dir), "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "ok"
    cfg_path = proj_dir / "video.yaml"
    assert cfg_path.is_file()
    assert (proj_dir / "assets").is_dir()
    assert (proj_dir / ".gitignore").is_file()

    # Starter project compiles cleanly
    compiled = compile_file(cfg_path, project_root=proj_dir)
    assert compiled.ir.ir_version == "0.2.0"

    # Re-running without --force fails cleanly
    rc_dup = cli_main(["init", str(proj_dir), "--json"])
    assert rc_dup == 1


def test_p5_output_final_denoise_compiles_cleanly() -> None:
    compiled = compile_text(
        """
video: {length: 1s, fps: 24, size: 320x180, quality: low}
objects:
  cube:
    parts: {body: {shape: box, size: 1, color: red}}
output: {path: out.mp4, format: mp4, denoise: true}
"""
    )
    assert compiled.ir.output.final.denoise is True
    assert compiled.ir.output.preview.denoise is None


@requires_blender
def test_blender_p5_resume_and_frame_strip(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cfg_path = tmp_path / "dx_scene.yaml"
    cfg_path.write_text(
        """
video: {length: 0.5s, fps: 24, size: 320x180, quality: low, seed: 2}
actions:
  hop:
    steps:
      - {at: 0%, up: 0}
      - {at: 100%, up: 0.5}
objects:
  cube:
    parts: {body: {shape: box, size: 0.6, color: red}}
story:
  - {object: cube, do: hop, time: 0-0.5s}
output: {path: frames, format: png_sequence, denoise: true}
""",
        encoding="utf-8",
    )

    out_dir = tmp_path / "render_out"
    # 1. Render frame 0
    rc0 = cli_main(["preview", str(cfg_path), "--frame", "0", "--out", str(out_dir)])
    assert rc0 == 0
    f0 = out_dir / "frames" / "frame_000000.png"
    assert f0.is_file()
    mtime_before = f0.stat().st_mtime_ns
    time.sleep(0.05)

    # 2. Render frames 0-1 with --resume -> frame 0 must NOT be overwritten, frame 1 must be created
    rc_res = cli_main(["preview", str(cfg_path), "--frames", "0-1", "--resume", "--out", str(out_dir)])
    assert rc_res == 0
    f1 = out_dir / "frames" / "frame_000001.png"
    assert f1.is_file()
    assert f0.stat().st_mtime_ns == mtime_before

    # 3. Render 3-frame contact strip
    strip_out = tmp_path / "strip.png"
    rc_strip = cli_main(["frame-strip", str(cfg_path), "--count", "3", "--out", str(strip_out), "--json"])
    assert rc_strip == 0
    assert strip_out.is_file() and strip_out.stat().st_size > 0
