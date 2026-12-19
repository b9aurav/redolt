"""Stdlib HTTP + SSE live-reload watch server for `engine export-web --watch` (Section 31.7 T2)."""

from __future__ import annotations

from functools import partial
import hashlib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import queue
import sys
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

from .errors import Stage1Error
from .web_export import WebExportResult, export_web_bundle

_WATCH_EXTENSIONS = frozenset({".yaml", ".yml", ".json", ".glb", ".gltf"})
_EDITABLE_EXTENSIONS = frozenset({".yaml", ".yml"})
_IGNORED_DIR_NAMES = frozenset({".engine_cache", ".git", "node_modules", "__pycache__", ".pytest_cache"})
_MAX_EDIT_BYTES = 2 * 1024 * 1024


def snapshot_watch_tree(project_root: Path, exclude_dirs: set[Path] | None = None) -> dict[Path, tuple[int, int]]:
    """Returns `{path: (mtime_ns, size)}` for watchable config and asset files under `project_root`."""
    root = project_root.resolve()
    excluded = {p.resolve() for p in (exclude_dirs or set())}
    snap: dict[Path, tuple[int, int]] = {}

    for dirpath, dirnames, filenames in os.walk(root):
        cur_dir = Path(dirpath).resolve()
        if cur_dir in excluded or any(cur_dir == ex or ex in cur_dir.parents for ex in excluded):
            dirnames[:] = []
            continue
        dirnames[:] = [
            d
            for d in sorted(dirnames)
            if d not in _IGNORED_DIR_NAMES and (cur_dir / d).resolve() not in excluded
        ]
        for fname in sorted(filenames):
            fpath = cur_dir / fname
            if fpath.suffix.lower() not in _WATCH_EXTENSIONS:
                continue
            try:
                st = fpath.stat()
            except OSError:
                continue
            snap[fpath] = (st.st_mtime_ns, st.st_size)
    return snap


class _SSEBroker:
    """Thread-safe fan-out queue registry for Server-Sent Events clients."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._clients: set[queue.Queue[str | None]] = set()
        self.last_event: tuple[str, dict[str, Any]] | None = None

    def subscribe(self) -> queue.Queue[str | None]:
        q: queue.Queue[str | None] = queue.Queue()
        with self._lock:
            self._clients.add(q)
            if self.last_event is not None and self.last_event[0] == "stage1_error":
                ev, payload = self.last_event
                q.put(self._format(ev, payload))
        return q

    def unsubscribe(self, q: queue.Queue[str | None]) -> None:
        with self._lock:
            self._clients.discard(q)

    @staticmethod
    def _format(event: str, payload: dict[str, Any]) -> str:
        return f"event: {event}\ndata: {json.dumps(payload, sort_keys=True)}\n\n"

    def broadcast(self, event: str, payload: dict[str, Any]) -> None:
        msg = self._format(event, payload)
        with self._lock:
            self.last_event = (event, payload)
            for q in list(self._clients):
                q.put(msg)

    def close_all(self) -> None:
        with self._lock:
            for q in list(self._clients):
                q.put(None)
            self._clients.clear()


class _PreviewHTTPHandler(SimpleHTTPRequestHandler):
    """Serves `out_dir` static assets plus `/__watch`, `/__events`, `/__files`, and `/__file`."""

    def __init__(self, *args: Any, directory: str, session: "WebPreviewWatchSession", **kwargs: Any) -> None:
        self._session = session
        self._broker = session._broker
        super().__init__(*args, directory=directory, **kwargs)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = (json.dumps(payload, sort_keys=True) + "\n").encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def guess_type(self, path: str) -> str:
        ext = Path(path).suffix.lower()
        if ext == ".js" or ext == ".mjs":
            return "application/javascript; charset=utf-8"
        if ext == ".emsh":
            return "application/octet-stream"
        if ext == ".glb":
            return "model/gltf-binary"
        if ext == ".json":
            return "application/json; charset=utf-8"
        guessed, _ = mimetypes.guess_type(path)
        return guessed or "application/octet-stream"

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        clean_path = parsed.path
        if clean_path == "/__watch":
            self._send_json(200, {"watch": True, "editor": True})
            return

        if clean_path == "/__files":
            self._send_json(200, self._session.list_editable_files())
            return

        if clean_path == "/__file":
            qs = parse_qs(parsed.query)
            rel_list = qs.get("path") or []
            if not rel_list:
                self._send_json(400, {"status": "error", "message": "Missing 'path' query parameter"})
                return
            try:
                payload = self._session.read_editable_file(rel_list[0])
            except PermissionError as exc:
                self._send_json(403, {"status": "error", "message": str(exc)})
                return
            except FileNotFoundError as exc:
                self._send_json(404, {"status": "error", "message": str(exc)})
                return
            except ValueError as exc:
                self._send_json(400, {"status": "error", "message": str(exc)})
                return
            self._send_json(200, payload)
            return

        if clean_path == "/__events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            q = self._broker.subscribe()
            try:
                self.wfile.write(b": connected\n\n")
                self.wfile.flush()
                while True:
                    try:
                        msg = q.get(timeout=5.0)
                    except queue.Empty:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                        continue
                    if msg is None:
                        break
                    self.wfile.write(msg.encode("utf-8"))
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                self._broker.unsubscribe(q)
            return

        super().do_GET()

    def do_POST(self) -> None:
        clean_path = urlparse(self.path).path
        if clean_path not in ("/__file", "/__scene"):
            self._send_json(404, {"status": "error", "message": f"Unknown endpoint '{clean_path}'"})
            return
        try:
            content_len = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json(400, {"status": "error", "message": "Invalid Content-Length"})
            return
        if content_len <= 0 or content_len > _MAX_EDIT_BYTES + 4096:
            self._send_json(400, {"status": "error", "message": "Request body size out of bounds"})
            return
        raw = self.rfile.read(content_len)
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._send_json(400, {"status": "error", "message": f"Invalid JSON body: {exc}"})
            return

        if clean_path == "/__scene":
            if not isinstance(body, dict) or not isinstance(body.get("path"), str):
                self._send_json(400, {"status": "error", "message": "Expected JSON {path: string}"})
                return
            try:
                result = self._session.switch_scene(body["path"])
            except PermissionError as exc:
                self._send_json(403, {"status": "error", "message": str(exc)})
                return
            except FileNotFoundError as exc:
                self._send_json(404, {"status": "error", "message": str(exc)})
                return
            except ValueError as exc:
                self._send_json(400, {"status": "error", "message": str(exc)})
                return
            self._send_json(200, result)
            return

        if not isinstance(body, dict) or not isinstance(body.get("path"), str) or not isinstance(body.get("content"), str):
            self._send_json(400, {"status": "error", "message": "Expected JSON {path: string, content: string}"})
            return

        try:
            result = self._session.write_and_recompile(body["path"], body["content"])
        except PermissionError as exc:
            self._send_json(403, {"status": "error", "message": str(exc)})
            return
        except FileNotFoundError as exc:
            self._send_json(404, {"status": "error", "message": str(exc)})
            return
        except ValueError as exc:
            self._send_json(400, {"status": "error", "message": str(exc)})
            return
        self._send_json(200, result)


class _QuietThreadingHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer that ignores benign client-disconnect socket errors."""

    def handle_error(self, request: Any, client_address: Any) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionAbortedError, ConnectionResetError, BrokenPipeError, TimeoutError)):
            return
        super().handle_error(request, client_address)


class WebPreviewWatchSession:
    """Manages initial export, HTTP+SSE server, and file polling for live reload."""

    def __init__(
        self,
        config_path: str | Path,
        out_dir: str | Path,
        *,
        project_root: str | Path | None = None,
        port: int = 8765,
        host: str = "127.0.0.1",
        player_dist_dir: Path | None = None,
        include_player: bool = True,
        approx: bool = False,
    ) -> None:
        self.config_path = Path(config_path).resolve()
        self.project_root = Path(project_root).resolve() if project_root is not None else self.config_path.parent
        self.out_dir = Path(out_dir).resolve()
        self.player_dist_dir = player_dist_dir
        self.include_player = include_player
        self.approx = approx

        self._broker = _SSEBroker()
        self._compile_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._known_hashes: set[str] = set()
        self._last_ir_sha256: str | None = None
        self._snapshot: dict[Path, tuple[int, int]] = {}

        # Perform initial export (raises Stage1Error immediately if initial config is invalid)
        initial = self._run_export(copy_player=True)
        self.initial_warnings = initial.compiled.warnings
        self._known_hashes = set(initial.mesh_files.keys())
        self._last_ir_sha256 = hashlib.sha256(initial.compiled.ir_json.encode("utf-8")).hexdigest()
        self._snapshot = snapshot_watch_tree(self.project_root, exclude_dirs={self.out_dir})
        self._broker.broadcast(
            "reload",
            {"ir_sha256": self._last_ir_sha256, "changed_meshes": sorted(self._known_hashes)},
        )

        handler_cls = partial(_PreviewHTTPHandler, directory=str(self.out_dir), session=self)
        self._httpd = _QuietThreadingHTTPServer((host, int(port)), handler_cls)
        self._httpd.daemon_threads = True
        self.url = f"http://{host}:{self._httpd.server_address[1]}/"
        self._server_thread: threading.Thread | None = None

    def _run_export(self, *, copy_player: bool) -> WebExportResult:
        return export_web_bundle(
            self.config_path,
            self.out_dir,
            project_root=self.project_root,
            target="threejs",
            player_dist_dir=self.player_dist_dir,
            include_player=self.include_player and copy_player,
            approx=self.approx,
        )

    def start_http(self) -> str:
        if self._server_thread is None:
            self._server_thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
            self._server_thread.start()
        return self.url

    def _resolve_editable_yaml(self, rel_path: str) -> tuple[Path, str]:
        if not rel_path or os.path.isabs(rel_path) or "\\" in rel_path or ".." in rel_path.split("/"):
            raise PermissionError(f"Invalid relative path '{rel_path}'")
        root_real = os.path.realpath(str(self.project_root))
        target_real = os.path.realpath(os.path.join(root_real, rel_path))
        if os.path.commonpath([root_real, target_real]) != root_real or target_real == root_real:
            raise PermissionError(f"Path escapes project root: '{rel_path}'")
        target = Path(target_real)
        if target.suffix.lower() not in _EDITABLE_EXTENSIONS:
            raise ValueError(f"Only .yaml/.yml files are editable: '{rel_path}'")
        if not target.is_file():
            raise FileNotFoundError(f"File not found: '{rel_path}'")
        norm_rel = target.relative_to(Path(root_real)).as_posix()
        return target, norm_rel

    def list_editable_files(self) -> dict[str, Any]:
        snap = snapshot_watch_tree(self.project_root, exclude_dirs={self.out_dir})
        root_real = Path(os.path.realpath(str(self.project_root)))
        rels: list[str] = []
        for p in snap:
            if p.suffix.lower() in _EDITABLE_EXTENSIONS:
                try:
                    rels.append(Path(os.path.realpath(str(p))).relative_to(root_real).as_posix())
                except ValueError:
                    continue
        try:
            entry_rel = Path(os.path.realpath(str(self.config_path))).relative_to(root_real).as_posix()
        except ValueError:
            entry_rel = self.config_path.name
        scenes = sorted(r for r in rels if not (r.lower().endswith(".model.yaml") or r.lower().endswith(".model.yml")))
        models = sorted(r for r in rels if (r.lower().endswith(".model.yaml") or r.lower().endswith(".model.yml")))
        ordered = [entry_rel] + [r for r in scenes if r != entry_rel] + [r for r in models if r != entry_rel]
        return {"entry": entry_rel, "scenes": scenes, "models": models, "files": ordered}

    def switch_scene(self, rel_path: str) -> dict[str, Any]:
        target, norm_rel = self._resolve_editable_yaml(rel_path)
        with self._compile_lock:
            self.config_path = target
            self._snapshot = snapshot_watch_tree(self.project_root, exclude_dirs={self.out_dir})
            res = self._recompile_and_broadcast(source_file=norm_rel, reset_view=True)
            res["entry"] = norm_rel
            return res

    def read_editable_file(self, rel_path: str) -> dict[str, Any]:
        target, norm_rel = self._resolve_editable_yaml(rel_path)
        text = target.read_text(encoding="utf-8")
        return {
            "path": norm_rel,
            "content": text,
            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        }

    def write_and_recompile(self, rel_path: str, content: str) -> dict[str, Any]:
        encoded = content.encode("utf-8")
        if len(encoded) > _MAX_EDIT_BYTES:
            raise ValueError(f"File content exceeds 2 MB limit ({len(encoded)} bytes)")
        target, norm_rel = self._resolve_editable_yaml(rel_path)
        with self._compile_lock:
            target.write_text(content, encoding="utf-8", newline="\n")
            self._snapshot = snapshot_watch_tree(self.project_root, exclude_dirs={self.out_dir})
            return self._recompile_and_broadcast(source_file=norm_rel)

    def _recompile_and_broadcast(
        self,
        source_file: str | None = None,
        *,
        reset_view: bool = False,
    ) -> dict[str, Any]:
        try:
            res = self._run_export(copy_player=False)
        except Stage1Error as exc:
            errors = [d.to_dict() for d in exc.items]
            self._broker.broadcast("stage1_error", {"errors": errors})
            return {"status": "stage1_error", "errors": errors, "file": source_file}

        ir_sha = hashlib.sha256(res.compiled.ir_json.encode("utf-8")).hexdigest()
        new_hashes = set(res.mesh_files.keys())
        changed_meshes = sorted(new_hashes - self._known_hashes)
        self._known_hashes.update(new_hashes)
        self._last_ir_sha256 = ir_sha
        payload: dict[str, Any] = {
            "ir_sha256": ir_sha,
            "changed_meshes": changed_meshes,
            "reset_view": reset_view,
        }
        self._broker.broadcast("reload", payload)
        return {
            "status": "ok",
            "file": source_file,
            "ir_sha256": ir_sha,
            "changed_meshes": changed_meshes,
            "reset_view": reset_view,
            "warnings": [w.to_dict() for w in res.compiled.warnings],
        }

    def poll_once(self) -> str | None:
        """Checks for file changes; recompiles and broadcasts `reload` or `stage1_error` if changed."""
        with self._compile_lock:
            current = snapshot_watch_tree(self.project_root, exclude_dirs={self.out_dir})
            if current == self._snapshot:
                return None
            self._snapshot = current
            outcome = self._recompile_and_broadcast()
            return "reload" if outcome["status"] == "ok" else "stage1_error"

    def watch_loop(self, poll_interval_s: float = 0.25) -> None:
        """Polls until `stop()` or `KeyboardInterrupt`."""
        while not self._stop_event.wait(timeout=poll_interval_s):
            self.poll_once()

    def stop(self) -> None:
        self._stop_event.set()
        self._broker.close_all()
        self._httpd.shutdown()
        self._httpd.server_close()
        if self._server_thread is not None:
            self._server_thread.join(timeout=2.0)
