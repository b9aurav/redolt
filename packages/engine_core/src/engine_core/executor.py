"""Stage 1 subprocess runner for invoking Stage 2 headless Blender executor."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
from typing import Any, Callable

from engine_ir.branding import env

from .errors import SourceLocation, Stage1Diagnostic, Stage1Error

ProgressCallback = Callable[[dict[str, Any]], None]
_ORIG_SUBPROCESS_RUN = subprocess.run


def find_blender_executable() -> str | None:
    """Locates the Blender executable via `<BRAND>_BLENDER_BIN` or `PATH`."""
    override = env("BLENDER_BIN")
    if override:
        return override
    return shutil.which("blender")


def find_worker_script() -> Path | None:
    """Locates Stage 2 `worker.py` via `<BRAND>_BLENDER_WORKER` or repository layout."""
    override = env("BLENDER_WORKER")
    if override:
        p = Path(override)
        return p if p.is_file() else None
    here = Path(__file__).resolve()
    for parent in here.parents:
        cand = parent / "packages" / "engine_blender" / "src" / "engine_blender" / "worker.py"
        if cand.is_file():
            return cand
    return None


def validate_frames_slice(frames_arg: str, frame_start: int, frame_end: int) -> str:
    """Validates `A-B` inclusive IR frame slice bounds against `[frame_start, frame_end]`."""
    loc = SourceLocation(file="<cli>", line=1, column=1, yaml_path="--frames")
    parts = frames_arg.strip().split("-")
    if len(parts) != 2:
        raise Stage1Error([Stage1Diagnostic("E_SCHEMA", f"Invalid --frames '{frames_arg}', expected A-B", loc)])
    try:
        start_f = int(parts[0])
        end_f = int(parts[1])
    except ValueError as exc:
        raise Stage1Error(
            [Stage1Diagnostic("E_SCHEMA", f"Invalid --frames integers '{frames_arg}'", loc)]
        ) from exc
    if start_f < frame_start or end_f < start_f or end_f > frame_end:
        raise Stage1Error(
            [
                Stage1Diagnostic(
                    "E_TIME_RANGE",
                    f"Frame slice {start_f}-{end_f} outside [{frame_start}, {frame_end}]",
                    loc,
                )
            ]
        )
    return f"{start_f}-{end_f}"


def parse_engine_error(stderr: str) -> dict[str, Any] | None:
    """Extracts the structured `ENGINE_ERROR` JSON payload from Stage 2 stderr."""
    for line in reversed(stderr.splitlines()):
        if line.startswith("ENGINE_ERROR "):
            try:
                return json.loads(line[len("ENGINE_ERROR ") :])
            except json.JSONDecodeError:
                return None
    return None


def parse_progress_line(line: str) -> dict[str, Any] | None:
    """Parses a single `ENGINE_PROGRESS {...}` line from Stage 2 stdout."""
    if not line.startswith("ENGINE_PROGRESS "):
        return None
    try:
        data = json.loads(line[len("ENGINE_PROGRESS ") :])
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        return None


def format_executor_error(payload: dict[str, Any], as_json: bool = False) -> str:
    """Formats a Stage 2 `ENGINE_ERROR` payload with its original YAML line or JSON."""
    if as_json:
        return json.dumps(payload, sort_keys=True)
    code = payload.get("code", "X_BUILD_FAILED")
    msg = payload.get("message", "Executor failed")
    src = payload.get("src")
    hint = payload.get("hint")
    if isinstance(src, dict) and src.get("file"):
        loc_str = f"{src['file']}:{src.get('line', 1)}:{src.get('column', 1)}"
        ypath = src.get("yaml_path", "<unknown>")
        base = f"{code} [{loc_str}] ({ypath}): {msg}"
    else:
        base = f"{code}: {msg}"
    if hint:
        base = f"{base} (hint: {hint})"
    return base


def run_blender_executor(
    ir_json: str,
    *,
    mode: str,
    out_dir: Path,
    project_root: Path,
    frames: str | None = None,
    greybox: bool = False,
    resume: bool = False,
    ir_save_path: Path | None = None,
    on_progress: ProgressCallback | None = None,
) -> tuple[int, dict[str, Any] | None, str, str]:
    """Invokes Stage 2 `worker.py` in a headless Blender subprocess (list args only)."""
    blender_bin = find_blender_executable()
    if not blender_bin:
        return (
            3,
            {"code": "X_BUILD_FAILED", "message": "Blender executable not found on PATH", "src": None, "hint": None},
            "",
            "",
        )

    worker_path = find_worker_script()
    if worker_path is None:
        return (
            3,
            {"code": "X_BUILD_FAILED", "message": "Stage 2 worker.py script not found", "src": None, "hint": None},
            "",
            "",
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    if ir_save_path is not None:
        ir_save_path.parent.mkdir(parents=True, exist_ok=True)
        ir_save_path.write_text(ir_json, encoding="utf-8", newline="\n")
        return _exec_worker(
            blender_bin, worker_path, ir_save_path, mode, out_dir, project_root, frames, greybox, resume, on_progress
        )

    with tempfile.TemporaryDirectory(prefix="engine_ir_") as tmp_dir:
        tmp_ir = Path(tmp_dir) / "scene_ir.json"
        tmp_ir.write_text(ir_json, encoding="utf-8", newline="\n")
        return _exec_worker(
            blender_bin, worker_path, tmp_ir, mode, out_dir, project_root, frames, greybox, resume, on_progress
        )


def _find_host_manifold3d() -> str | None:
    """Returns the host `manifold3d` module file path if installed, without importing it."""
    try:
        spec = importlib.util.find_spec("manifold3d")
    except (ImportError, ValueError):
        return None
    if spec is None or not spec.origin or not os.path.isfile(spec.origin):
        return None
    return spec.origin


def _exec_worker(
    blender_bin: str,
    worker_path: Path,
    ir_path: Path,
    mode: str,
    out_dir: Path,
    project_root: Path,
    frames: str | None,
    greybox: bool = False,
    resume: bool = False,
    on_progress: ProgressCallback | None = None,
) -> tuple[int, dict[str, Any] | None, str, str]:
    cmd: list[str] = [
        blender_bin,
        "--factory-startup",
        "-b",
        "-P",
        str(worker_path),
        "--",
        "--ir",
        str(ir_path),
        "--mode",
        mode,
        "--out",
        str(out_dir),
        "--root",
        str(project_root),
    ]
    if frames is not None:
        cmd.extend(["--frames", frames])
    if greybox:
        cmd.append("--greybox")
    if resume:
        cmd.append("--resume")

    manifold_override = env("MANIFOLD3D_PATH") or os.environ.get("MANIFOLD3D_PATH")
    host_manifold = manifold_override or _find_host_manifold3d()
    sub_kwargs: dict[str, Any] = {}
    if host_manifold:
        child_env = os.environ.copy()
        child_env["MANIFOLD3D_PATH"] = host_manifold
        if not manifold_override:
            child_env["MANIFOLD3D_HOST_PY"] = f"{sys.version_info.major}.{sys.version_info.minor}"
        sub_kwargs["env"] = child_env

    if on_progress is None or subprocess.run is not _ORIG_SUBPROCESS_RUN:
        proc_res = subprocess.run(cmd, capture_output=True, text=True, check=False, **sub_kwargs)
        stdout_str = proc_res.stdout or ""
        stderr_str = proc_res.stderr or ""
        if on_progress is not None:
            for line in stdout_str.splitlines():
                evt = parse_progress_line(line)
                if evt is not None:
                    on_progress(evt)
        returncode = proc_res.returncode
    else:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            **sub_kwargs,
        )

        stderr_chunks: list[str] = []

        def _drain_stderr() -> None:
            assert proc.stderr is not None
            for line in proc.stderr:
                stderr_chunks.append(line)

        t_err = threading.Thread(target=_drain_stderr, daemon=True)
        t_err.start()

        stdout_chunks: list[str] = []
        assert proc.stdout is not None
        for line in proc.stdout:
            stdout_chunks.append(line)
            evt = parse_progress_line(line)
            if evt is not None:
                on_progress(evt)

        proc.wait()
        t_err.join()

        stdout_str = "".join(stdout_chunks)
        stderr_str = "".join(stderr_chunks)
        returncode = proc.returncode

    if returncode == 0:
        return 0, None, stdout_str, stderr_str

    err_payload = parse_engine_error(stderr_str)
    if err_payload is None:
        tail = (stderr_str or stdout_str or "").strip().splitlines()[-1:] or ["unknown Blender failure"]
        err_payload = {
            "code": "X_BUILD_FAILED",
            "message": f"Blender exited with code {returncode}: {tail[0]}",
            "src": None,
            "hint": None,
        }
    return 3, err_payload, stdout_str, stderr_str
