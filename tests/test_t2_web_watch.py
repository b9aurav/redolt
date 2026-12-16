"""T2 tests: live-reload HTTP/SSE watch server, delta mesh reload, and Stage 1 error recovery."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.request

import pytest

from engine_core.web_watch import WebPreviewWatchSession

REPO_ROOT = Path(__file__).resolve().parent.parent
ENGINE_THREE_DIST = REPO_ROOT / "packages" / "engine_three" / "dist"

requires_engine_three_dist = pytest.mark.skipif(
    not ENGINE_THREE_DIST.is_dir(),
    reason="packages/engine_three/dist not built",
)


def _read_sse_event(resp, expected_event: str, timeout_s: float = 5.0) -> tuple[str, dict]:
    deadline = time.monotonic() + timeout_s
    cur_event: str | None = None
    while time.monotonic() < deadline:
        raw_line = resp.readline()
        if not raw_line:
            break
        line = raw_line.decode("utf-8").rstrip("\r\n")
        if line.startswith("event: "):
            cur_event = line[len("event: ") :]
        elif line.startswith("data: "):
            payload = json.loads(line[len("data: ") :])
            if cur_event == expected_event:
                return cur_event, payload
            cur_event = None
    raise AssertionError(f"Timed out waiting for SSE event '{expected_event}'")


@requires_engine_three_dist
def test_t2_watch_serves_http_and_reloads_on_valid_and_invalid_edits(tmp_path: Path) -> None:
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
    segments: 8
    material: {color: "#3A404A", roughness: 0.7, metallic: 0.1}
""".strip()
        + "\n",
        encoding="utf-8",
    )

    cfg_path = tmp_path / "scene.yaml"
    valid_scene = """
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
  background: "#12151A"
camera: {view: three_quarter, shot: medium, look_at: plinth}
output: preview.mp4
""".strip() + "\n"
    cfg_path.write_text(valid_scene, encoding="utf-8")

    out_dir = tmp_path / "web_out"
    session = WebPreviewWatchSession(cfg_path, out_dir, project_root=tmp_path, port=0)
    url = session.start_http()

    try:
        # 1. Verify HTTP endpoints
        with urllib.request.urlopen(f"{url}__watch", timeout=3.0) as r:
            assert json.loads(r.read().decode("utf-8")) == {"watch": True}
        with urllib.request.urlopen(f"{url}index.html", timeout=3.0) as r:
            assert b"error-overlay" in r.read()
        with urllib.request.urlopen(f"{url}scene_ir.json", timeout=3.0) as r:
            initial_ir_text = r.read().decode("utf-8")
            initial_ir = json.loads(initial_ir_text)
        initial_hashes = [
            n["geometry"]["recipe_hash"]
            for n in initial_ir["objects"]
            if n["geometry"]["kind"] == "mesh_recipe"
        ]
        assert len(initial_hashes) == 1
        with urllib.request.urlopen(f"{url}meshes/{initial_hashes[0]}.emsh", timeout=3.0) as r:
            assert r.read(4) == b"EMSH"

        # 2. Subscribe to SSE stream
        sse_resp = urllib.request.urlopen(f"{url}__events", timeout=5.0)
        try:
            # 3. Color-only edit -> reload with no changed_meshes
            time.sleep(0.02)
            cfg_path.write_text(valid_scene.replace("#D97724", "#22AAFF"), encoding="utf-8")
            assert session.poll_once() == "reload"
            ev, payload = _read_sse_event(sse_resp, "reload")
            assert ev == "reload"
            assert payload["changed_meshes"] == []

            # 4. Imported model edit -> reload with new recipe_hash in changed_meshes
            time.sleep(0.02)
            model_path.write_text(
                model_path.read_text(encoding="utf-8").replace("segments: 8", "segments: 12"),
                encoding="utf-8",
            )
            assert session.poll_once() == "reload"
            ev2, payload2 = _read_sse_event(sse_resp, "reload")
            assert ev2 == "reload"
            assert len(payload2["changed_meshes"]) == 1
            new_hash = payload2["changed_meshes"][0]
            assert new_hash != initial_hashes[0]
            with urllib.request.urlopen(f"{url}meshes/{new_hash}.emsh", timeout=3.0) as r:
                assert r.read(4) == b"EMSH"

            last_valid_ir = (out_dir / "scene_ir.json").read_text(encoding="utf-8")

            # 5. Invalid edit -> stage1_error event, last valid scene_ir.json preserved
            time.sleep(0.02)
            cfg_path.write_text(valid_scene + "bogus_key: 123\n", encoding="utf-8")
            assert session.poll_once() == "stage1_error"
            ev3, err_payload = _read_sse_event(sse_resp, "stage1_error")
            assert ev3 == "stage1_error"
            assert err_payload["errors"][0]["code"] == "E_SCHEMA"
            assert (out_dir / "scene_ir.json").read_text(encoding="utf-8") == last_valid_ir

            # 6. Recover with valid edit -> reload event
            time.sleep(0.02)
            cfg_path.write_text(valid_scene, encoding="utf-8")
            assert session.poll_once() == "reload"
            ev4, _ = _read_sse_event(sse_resp, "reload")
            assert ev4 == "reload"
        finally:
            sse_resp.close()
    finally:
        session.stop()


@requires_engine_three_dist
def test_t2_cli_export_web_watch_starts_and_prints_url(tmp_path: Path) -> None:
    cfg_path = tmp_path / "scene.yaml"
    cfg_path.write_text(
        """
video: {length: 1s, fps: 24, size: 640x360, quality: low, seed: 1}
objects:
  cube:
    position: center
    parts:
      body: {shape: box, size: [0.4, 0.4, 0.4], color: "#55AAFF"}
scene: {background: "#202428"}
camera: {view: front, shot: medium}
output: preview.mp4
""".strip()
        + "\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "web_watch"
    env_vars = os.environ.copy()
    env_vars["PYTHONPATH"] = os.pathsep.join(
        [
            str(REPO_ROOT / "packages" / "engine_ir" / "src"),
            str(REPO_ROOT / "packages" / "engine_core" / "src"),
            str(REPO_ROOT / "packages" / "engine_geometry" / "src"),
        ]
    )
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "engine_core.cli",
            "export-web",
            str(cfg_path),
            "--out",
            str(out_dir),
            "--watch",
            "--port",
            "0",
            "--json",
        ],
        cwd=str(REPO_ROOT),
        env=env_vars,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None
        line = proc.stdout.readline().strip()
        info = json.loads(line)
        assert info["status"] == "watching"
        assert info["url"].startswith("http://127.0.0.1:")
        with urllib.request.urlopen(f"{info['url']}__watch", timeout=3.0) as r:
            assert json.loads(r.read().decode("utf-8")) == {"watch": True}
    finally:
        proc.terminate()
        proc.wait(timeout=5.0)
