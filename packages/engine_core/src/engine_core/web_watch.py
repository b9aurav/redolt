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
import threading
import time
from typing import Any

from .errors import Stage1Error
from .web_export import WebExportResult, export_web_bundle

_WATCH_EXTENSIONS = frozenset({".yaml", ".yml", ".json", ".glb", ".gltf"})
_IGNORED_DIR_NAMES = frozenset({".engine_cache", ".git", "node_modules", "__pycache__", ".pytest_cache"})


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
    """Serves `out_dir` static assets plus `/__watch` and `/__events` SSE stream."""

    def __init__(self, *args: Any, directory: str, broker: _SSEBroker, **kwargs: Any) -> None:
        self._broker = broker
        super().__init__(*args, directory=directory, **kwargs)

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
        clean_path = self.path.split("?", 1)[0]
        if clean_path == "/__watch":
            body = b'{"watch":true}\n'
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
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

        handler_cls = partial(_PreviewHTTPHandler, directory=str(self.out_dir), broker=self._broker)
        self._httpd = ThreadingHTTPServer((host, int(port)), handler_cls)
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

    def poll_once(self) -> str | None:
        """Checks for file changes; recompiles and broadcasts `reload` or `stage1_error` if changed."""
        current = snapshot_watch_tree(self.project_root, exclude_dirs={self.out_dir})
        if current == self._snapshot:
            return None
        self._snapshot = current

        try:
            res = self._run_export(copy_player=False)
        except Stage1Error as exc:
            self._broker.broadcast("stage1_error", {"errors": [d.to_dict() for d in exc.items]})
            return "stage1_error"

        ir_sha = hashlib.sha256(res.compiled.ir_json.encode("utf-8")).hexdigest()
        new_hashes = set(res.mesh_files.keys())
        changed_meshes = sorted(new_hashes - self._known_hashes)
        self._known_hashes.update(new_hashes)
        self._last_ir_sha256 = ir_sha
        self._broker.broadcast("reload", {"ir_sha256": ir_sha, "changed_meshes": changed_meshes})
        return "reload"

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
