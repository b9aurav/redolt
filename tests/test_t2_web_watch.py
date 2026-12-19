"""T2 tests: live-reload HTTP/SSE watch server, delta mesh reload, and Stage 1 error recovery."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest

from engine_core.web_export import emsh_filename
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
            assert json.loads(r.read().decode("utf-8")) == {"watch": True, "editor": True}
        with urllib.request.urlopen(f"{url}index.html", timeout=3.0) as r:
            html = r.read()
            assert b"error-overlay" in html
            assert b"yaml-editor" in html
            assert b"auto-btn" in html
            assert b"save-btn" in html
        with urllib.request.urlopen(f"{url}scene_ir.json", timeout=3.0) as r:
            initial_ir_text = r.read().decode("utf-8")
            initial_ir = json.loads(initial_ir_text)
        initial_hashes = [
            n["geometry"]["recipe_hash"]
            for n in initial_ir["objects"]
            if n["geometry"]["kind"] == "mesh_recipe"
        ]
        assert len(initial_hashes) == 1
        with urllib.request.urlopen(f"{url}meshes/{emsh_filename(initial_hashes[0])}", timeout=3.0) as r:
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
            with urllib.request.urlopen(f"{url}meshes/{emsh_filename(new_hash)}", timeout=3.0) as r:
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
            assert json.loads(r.read().decode("utf-8")) == {"watch": True, "editor": True}
    finally:
        proc.terminate()
        proc.wait(timeout=5.0)


@requires_engine_three_dist
def test_t2_split_editor_file_endpoints_save_and_sandbox(tmp_path: Path) -> None:
    model_dir = tmp_path / "models"
    model_dir.mkdir()
    model_path = model_dir / "plinth.model.yaml"
    model_path.write_text(
        """
model: plinth_model
model_version: 1.0.0
crease_deg: 0
parts:
  base:
    op: cylinder
    radius: 0.4
    height: 0.1
    segments: 8
    material: {color: "#3A404A", roughness: 0.7, metallic: 0.1}
""".strip()
        + "\n",
        encoding="utf-8",
    )

    cfg_path = tmp_path / "scene.yaml"
    valid_scene = """
video: {length: 1s, fps: 24, size: 640x360, quality: low, seed: 1}
import:
  - models/plinth.model.yaml
objects:
  plinth:
    use: plinth_model
    position: center
scene:
  background: "#12151A"
camera: {view: three_quarter, shot: medium, look_at: plinth}
output: preview.mp4
""".strip() + "\n"
    cfg_path.write_text(valid_scene, encoding="utf-8")

    # Outside file to test sandbox rejection
    outside_yaml = tmp_path.parent / "outside_secret.yaml"
    outside_yaml.write_text("secret: true\n", encoding="utf-8")

    out_dir = tmp_path / "web_out"
    session = WebPreviewWatchSession(cfg_path, out_dir, project_root=tmp_path, port=0)
    url = session.start_http()
    try:
        # 1. List editable files
        with urllib.request.urlopen(f"{url}__files", timeout=3.0) as r:
            files_info = json.loads(r.read().decode("utf-8"))
        assert files_info["entry"] == "scene.yaml"
        assert files_info["files"] == ["scene.yaml", "models/plinth.model.yaml"]

        # 2. Read entry and imported model YAML
        with urllib.request.urlopen(f"{url}__file?path=models/plinth.model.yaml", timeout=3.0) as r:
            model_payload = json.loads(r.read().decode("utf-8"))
        assert model_payload["path"] == "models/plinth.model.yaml"
        assert "segments: 8" in model_payload["content"]

        # 3. POST valid edit to imported model -> writes disk, recompiles, emits SSE reload
        sse_resp = urllib.request.urlopen(f"{url}__events", timeout=5.0)
        try:
            updated_model = model_payload["content"].replace("segments: 8", "segments: 12")
            req = urllib.request.Request(
                f"{url}__file",
                data=json.dumps({"path": "models/plinth.model.yaml", "content": updated_model}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5.0) as r:
                save_res = json.loads(r.read().decode("utf-8"))
            assert save_res["status"] == "ok"
            assert len(save_res["changed_meshes"]) == 1
            assert "segments: 12" in model_path.read_text(encoding="utf-8")
            ev, ev_data = _read_sse_event(sse_resp, "reload")
            assert ev == "reload"
            assert ev_data["changed_meshes"] == save_res["changed_meshes"]

            # 4. POST invalid YAML -> returns stage1_error without crashing server
            last_valid_ir = (out_dir / "scene_ir.json").read_text(encoding="utf-8")
            bad_req = urllib.request.Request(
                f"{url}__file",
                data=json.dumps({"path": "scene.yaml", "content": valid_scene + "bad_key: 1\n"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(bad_req, timeout=5.0) as r:
                err_res = json.loads(r.read().decode("utf-8"))
            assert err_res["status"] == "stage1_error"
            assert err_res["errors"][0]["code"] == "E_SCHEMA"
            assert (out_dir / "scene_ir.json").read_text(encoding="utf-8") == last_valid_ir
        finally:
            sse_resp.close()

        # 5. Sandbox & extension checks
        for bad_path, expected_code in (
            ("../outside_secret.yaml", 403),
            ("missing.yaml", 404),
            ("web_out/scene_ir.json", 400),
        ):
            q = urllib.parse.quote(bad_path, safe="")
            with pytest.raises(urllib.error.HTTPError) as exc_get:
                urllib.request.urlopen(f"{url}__file?path={q}", timeout=3.0)
            assert exc_get.value.code == expected_code

            post_req = urllib.request.Request(
                f"{url}__file",
                data=json.dumps({"path": bad_path, "content": "x: 1\n"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with pytest.raises(urllib.error.HTTPError) as exc_post:
                urllib.request.urlopen(post_req, timeout=3.0)
            assert exc_post.value.code == expected_code
    finally:
        session.stop()
        if outside_yaml.exists():
            outside_yaml.unlink()


@requires_engine_three_dist
def test_t2_switch_scene_and_standalone_model_and_directory_watch(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    (proj / "models").mkdir(parents=True)
    (proj / "models" / "pot.model.yaml").write_text(
        """
model: solo_pot
model_version: 1.0.0
crease_deg: 0
parts:
  body:
    op: revolve
    profile: [[0, 0], [0.25, 0], [0.3, 0.2], [0, 0.2]]
    segments: 8
    material: {color: "#B56A46", roughness: 0.8, metallic: 0.0}
""".strip()
        + "\n",
        encoding="utf-8",
    )
    (proj / "alpha.yaml").write_text(
        """
video: {length: 1s, fps: 24, size: 640x360, quality: low, seed: 1}
objects:
  box_a:
    position: center
    parts:
      body: {shape: box, size: [0.5, 0.5, 0.5], color: "#FF5533"}
scene: {background: "#12151A"}
camera: {view: front, shot: medium}
output: alpha.mp4
""".strip()
        + "\n",
        encoding="utf-8",
    )
    (proj / "beta.yaml").write_text(
        """
video: {length: 1s, fps: 24, size: 640x360, quality: low, seed: 1}
objects:
  cyl_b:
    position: center
    parts:
      body: {shape: cylinder, size: [0.4, 0.4, 0.9], color: "#33AAFF"}
scene: {background: "#182028"}
camera: {view: three_quarter, shot: medium}
output: beta.mp4
""".strip()
        + "\n",
        encoding="utf-8",
    )

    out_dir = tmp_path / "web_dir_out"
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
            str(proj),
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
        info = json.loads(proc.stdout.readline().strip())
        assert info["status"] == "watching"
        url = info["url"]

        with urllib.request.urlopen(f"{url}__files", timeout=3.0) as r:
            files_info = json.loads(r.read().decode("utf-8"))
        assert files_info["entry"] == "alpha.yaml"
        assert files_info["scenes"] == ["alpha.yaml", "beta.yaml"]
        assert files_info["models"] == ["models/pot.model.yaml"]

        # Switch to beta.yaml
        req_beta = urllib.request.Request(
            f"{url}__scene",
            data=json.dumps({"path": "beta.yaml"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_beta, timeout=5.0) as r:
            res_beta = json.loads(r.read().decode("utf-8"))
        assert res_beta["status"] == "ok"
        assert res_beta["entry"] == "beta.yaml"
        assert res_beta["reset_view"] is True
        with urllib.request.urlopen(f"{url}scene_ir.json", timeout=3.0) as r:
            ir_beta = json.loads(r.read().decode("utf-8"))
        assert any(o["id"] == "cyl_b" for o in ir_beta["objects"])

        # Switch to standalone models/pot.model.yaml
        req_pot = urllib.request.Request(
            f"{url}__scene",
            data=json.dumps({"path": "models/pot.model.yaml"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_pot, timeout=5.0) as r:
            res_pot = json.loads(r.read().decode("utf-8"))
        assert res_pot["status"] == "ok"
        assert len(res_pot["changed_meshes"]) == 1
        mesh_url = f"{url}meshes/{emsh_filename(res_pot['changed_meshes'][0])}"
        with urllib.request.urlopen(mesh_url, timeout=3.0) as r:
            assert r.read(4) == b"EMSH"
    finally:
        proc.terminate()
        proc.wait(timeout=5.0)


def test_t2_quiet_http_server_suppresses_benign_disconnects(capsys: pytest.CaptureFixture[str]) -> None:
    from http.server import BaseHTTPRequestHandler
    from engine_core.web_watch import _QuietThreadingHTTPServer

    srv = _QuietThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    try:
        try:
            raise ConnectionAbortedError(10053, "aborted by host software")
        except ConnectionAbortedError:
            srv.handle_error(None, ("127.0.0.1", 12345))
        captured = capsys.readouterr()
        assert captured.err == ""

        try:
            raise RuntimeError("unexpected failure")
        except RuntimeError:
            srv.handle_error(None, ("127.0.0.1", 12345))
        captured2 = capsys.readouterr()
        assert "RuntimeError: unexpected failure" in captured2.err
    finally:
        srv.server_close()
