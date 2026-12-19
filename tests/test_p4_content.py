"""P4 Content tests: 3D text/titles, audio sequencing, and MP4 render with soundtrack (Section 25)."""

from __future__ import annotations

import json
import math
from pathlib import Path
import struct
import wave

import pytest

from engine_core.cli import main as cli_main
from engine_core.compile import compile_file
from test_m1_executor import BLENDER_SRC, _run_blender_expr, requires_blender

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures"


def _write_sine_wav(path: Path, duration_s: float = 1.0, freq_hz: float = 440.0, sample_rate: int = 22050) -> None:
    """Writes a minimal valid 16-bit mono PCM WAV file using only the standard library."""
    path.parent.mkdir(parents=True, exist_ok=True)
    n_samples = int(duration_s * sample_rate)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = bytearray()
        for i in range(n_samples):
            val = int(12000 * math.sin(2.0 * math.pi * freq_hz * (i / sample_rate)))
            frames.extend(struct.pack("<h", val))
        wf.writeframes(bytes(frames))


def test_p4_titles_benchmark_compiles_with_text_feature() -> None:
    compiled = compile_file(FIXTURES_DIR / "titles.yaml", project_root=FIXTURES_DIR)
    ir = compiled.ir
    assert ir.ir_version == "0.2.0"
    assert "text" in ir.features
    assert "camera_nodes" in ir.features

    nodes = {n.id: n for n in ir.objects}
    t_node = nodes["headline.title_3d"]
    assert t_node.geometry.kind == "text"
    assert t_node.geometry.text == "REDOLT 3D"
    assert t_node.geometry.size_m == pytest.approx(0.55)
    assert t_node.geometry.extrude_m == pytest.approx(0.03)
    assert t_node.geometry.align == "center"
    assert t_node.transform.rotation_euler[0] == pytest.approx(math.pi / 2.0, abs=1e-5)


def test_p4_text_and_audio_compilation(tmp_path: Path) -> None:
    wav_path = tmp_path / "audio" / "theme.wav"
    _write_sine_wav(wav_path, duration_s=1.0)

    cfg_path = tmp_path / "title_audio.yaml"
    cfg_path.write_text(
        """
video: {length: 1s, fps: 24, size: 320x180, quality: low}
objects:
  banner:
    position: center
    parts:
      label: {text: "HELLO", size: 0.6, extrude: 0.04, align: center, color: white}
audio:
  - {asset: audio/theme.wav, at: 0s, volume: 0.8}
output: title_audio.mp4
""",
        encoding="utf-8",
    )
    compiled = compile_file(cfg_path, project_root=tmp_path)
    ir = compiled.ir
    assert set(ir.features) >= {"text", "audio"}
    assert len(ir.audio) == 1
    assert ir.audio[0].start_frame == 0
    assert ir.audio[0].volume == pytest.approx(0.8)
    assert any(a.id == ir.audio[0].asset_id and a.path == "audio/theme.wav" for a in ir.assets)


@requires_blender
def test_blender_p4_text_and_audio_render_mp4(tmp_path: Path) -> None:
    wav_path = tmp_path / "audio" / "beep.wav"
    _write_sine_wav(wav_path, duration_s=0.5)

    cfg_path = tmp_path / "p4_e2e.yaml"
    cfg_path.write_text(
        """
video: {length: 0.25s, fps: 24, size: 320x180, quality: low, seed: 11}
objects:
  stage:
    position: center
    parts:
      base: {shape: box, size: [2.0, 1.0, 0.1], color: "#22262E"}
      title: {text: "P4 OK", size: 0.5, extrude: 0.03, align: center, elevation: 0.15, color: "#FFFFFF"}
audio:
  - {asset: audio/beep.wav, at: 0s, volume: 0.75}
camera: {view: front, shot: medium, look_at: stage}
output: p4_e2e.mp4
""",
        encoding="utf-8",
    )
    compiled = compile_file(cfg_path, project_root=tmp_path)
    ir_path = tmp_path / "p4_e2e.ir.json"
    ir_path.write_text(compiled.ir_json, encoding="utf-8")

    # 1. Inspect built FONT object and VSE sound strip inside Blender
    probe = f"""
import json, sys
sys.path.insert(0, {str(BLENDER_SRC)!r})
import bpy
from engine_blender.build.scene_setup import build_scene_from_ir

with open({str(ir_path)!r}, "r", encoding="utf-8") as f:
    ir = json.load(f)

built = build_scene_from_ir(ir, project_root={str(tmp_path)!r})
scene = built["scene"]
title_obj = built["objects"]["stage.title"]
se = scene.sequence_editor
strips = getattr(se, "strips", None) or getattr(se, "sequences", [])
sound_strips = [s for s in strips if s.type == "SOUND"]

print("P4_PROBE=" + json.dumps({{
    "title_type": title_obj.type,
    "title_body": title_obj.data.body,
    "sound_count": len(sound_strips),
    "sound_volume": round(float(sound_strips[0].volume), 3) if sound_strips else 0.0,
}}))
"""
    res = _run_blender_expr(probe)
    assert res.returncode == 0, res.stderr + "\n" + res.stdout
    marker = [ln for ln in res.stdout.splitlines() if ln.startswith("P4_PROBE=")]
    assert len(marker) == 1
    info = json.loads(marker[0][len("P4_PROBE=") :])
    assert info["title_type"] == "FONT"
    assert info["title_body"] == "P4 OK"
    assert info["sound_count"] == 1
    assert info["sound_volume"] == pytest.approx(0.75)

    # 2. P4 exit criterion: scene with a 3D title and soundtrack renders to MP4
    out_dir = tmp_path / "render_out"
    rc = cli_main(["preview", str(cfg_path), "--out", str(out_dir)])
    assert rc == 0
    mp4_path = out_dir / "p4_e2e.mp4"
    assert mp4_path.is_file() and mp4_path.stat().st_size > 0
