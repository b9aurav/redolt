"""Aesthetic, stdlib-only terminal UI helpers for CLI commands."""

from __future__ import annotations

import os
import sys
import time
from typing import Any


def _enable_windows_ansi() -> None:
    """Enables VT100 ANSI escape processing on Windows consoles when available."""
    if os.name != "nt":
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        for handle_id in (-11, -12):  # STD_OUTPUT_HANDLE, STD_ERROR_HANDLE
            handle = kernel32.GetStdHandle(handle_id)
            mode = ctypes.c_uint32()
            if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                kernel32.SetConsoleMode(handle, mode.value | 0x0004)
    except Exception:
        pass


def _supports_unicode(stream: Any) -> bool:
    enc = getattr(stream, "encoding", None) or "utf-8"
    try:
        "✓━─▲›".encode(enc)
        return True
    except Exception:
        return False


def _supports_color(stream: Any) -> bool:
    if os.environ.get("NO_COLOR") is not None:
        return False
    if os.environ.get("FORCE_COLOR") not in (None, "", "0"):
        return True
    return bool(getattr(stream, "isatty", lambda: False)())


class Theme:
    """Minimal monochrome-slate + vermilion/emerald/amber ANSI palette."""

    def __init__(self, stream: Any = None) -> None:
        _enable_windows_ansi()
        self.stream = stream if stream is not None else sys.stdout
        self.color = _supports_color(self.stream)
        self.unicode = _supports_unicode(self.stream)

        self.ok_icon = "✓" if self.unicode else "OK"
        self.err_icon = "✗" if self.unicode else "ERR"
        self.warn_icon = "▲" if self.unicode else "WARN"
        self.arrow = "→" if self.unicode else "->"
        self.bullet = "›" if self.unicode else ">"
        self.dot = "·" if self.unicode else "|"
        self.bar_full = "━" if self.unicode else "#"
        self.bar_empty = "─" if self.unicode else "-"

    def _wrap(self, code: str, text: str) -> str:
        if not self.color:
            return text
        return f"\033[{code}m{text}\033[0m"

    def bold(self, text: str) -> str:
        return self._wrap("1", text)

    def dim(self, text: str) -> str:
        return self._wrap("2", text)

    def slate(self, text: str) -> str:
        return self._wrap("38;5;245", text)

    def cyan(self, text: str) -> str:
        return self._wrap("36", text)

    def green(self, text: str) -> str:
        return self._wrap("32", text)

    def amber(self, text: str) -> str:
        return self._wrap("33", text)

    def red(self, text: str) -> str:
        return self._wrap("31", text)

    def accent(self, text: str) -> str:
        # Signal vermilion / coral accent
        return self._wrap("38;5;203", text)

    def badge_ok(self, label: str = "OK") -> str:
        return self.green(self.bold(f"{self.ok_icon} {label}"))

    def badge_warn(self, label: str = "WARN") -> str:
        return self.amber(self.bold(f"{self.warn_icon} {label}"))

    def badge_err(self, label: str = "ERR") -> str:
        return self.red(self.bold(f"{self.err_icon} {label}"))


def print_kv_block(
    title: str,
    rows: list[tuple[str, str]],
    *,
    status: str = "ok",
    stream: Any = None,
) -> None:
    """Prints a clean, aligned key-value summary block."""
    out = stream if stream is not None else sys.stdout
    t = Theme(out)
    if status == "ok":
        lead = t.green(t.bold(t.ok_icon))
    elif status == "warn":
        lead = t.amber(t.bold(t.warn_icon))
    else:
        lead = t.red(t.bold(t.err_icon))

    print(f"{lead} {t.bold(title)}", file=out)
    if not rows:
        return
    pad = max(len(k) for k, _ in rows)
    for k, v in rows:
        print(f"  {t.slate(k.ljust(pad))}  {v}", file=out)


def print_warnings(warnings: list[Any], *, stream: Any = None) -> None:
    """Prints Stage 1 warnings with consistent amber styling."""
    if not warnings:
        return
    err = stream if stream is not None else sys.stderr
    t = Theme(err)
    for w in warnings:
        print(f"{t.badge_warn(w.code)} {w.format_human()}", file=err)


class ProgressDisplay:
    """Aesthetic, stdlib-only terminal progress bar & status line rendered to stderr."""

    SPINNER_FRAMES_UNI = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")
    SPINNER_FRAMES_ASCII = ("|", "/", "-", "\\")

    def __init__(self, label: str, enabled: bool = True, stream: Any = None) -> None:
        self.label = label
        self.enabled = enabled
        self.stream = stream if stream is not None else sys.stderr
        self.theme = Theme(self.stream)
        self.is_tty = bool(getattr(self.stream, "isatty", lambda: False)())
        self.start_time = time.monotonic()
        self._last_len = 0
        self._active = False
        self._tick = 0

    def _spin_char(self) -> str:
        frames = self.SPINNER_FRAMES_UNI if self.theme.unicode else self.SPINNER_FRAMES_ASCII
        ch = frames[self._tick % len(frames)]
        self._tick += 1
        return self.theme.accent(ch)

    def _write_line(self, visible_text: str, raw_text: str | None = None) -> None:
        if not self.enabled:
            return
        rendered = raw_text if raw_text is not None else visible_text
        if self.is_tty:
            pad = max(0, self._last_len - len(visible_text))
            self.stream.write(f"\r{rendered}{' ' * pad}")
            self.stream.flush()
            self._last_len = len(visible_text)
            self._active = True
        else:
            self.stream.write(f"{visible_text}\n")
            self.stream.flush()

    def status(self, message: str) -> None:
        """Displays a live status message with spinner and elapsed time."""
        if not self.enabled:
            return
        elapsed = time.monotonic() - self.start_time
        vis = f"{self.label}: {message} ({elapsed:.1f}s)"
        raw = f"{self._spin_char()} {self.theme.bold(self.label)} {self.theme.dim(message)} {self.theme.slate(f'({elapsed:.1f}s)')}"
        self._write_line(vis, raw)

    def step(self, current: int, total: int, detail: str = "") -> None:
        """Displays a deterministic step progress bar (used by frame-strip & multi-view renders)."""
        if not self.enabled:
            return
        tot = max(1, int(total))
        cur = max(0, min(int(current), tot))
        pct = int((cur / tot) * 100)
        elapsed = time.monotonic() - self.start_time
        bar_w = 24
        filled = int(bar_w * cur / tot)
        bar_vis = ("#" * filled) + ("-" * (bar_w - filled))
        bar_col = self.theme.accent(self.theme.bar_full * filled) + self.theme.slate(
            self.theme.bar_empty * (bar_w - filled)
        )
        det = f" | {detail}" if detail else ""
        vis = f"{self.label} [{bar_vis}] {cur}/{tot} ({pct:3d}%){det} | {elapsed:.1f}s"
        raw = (
            f"{self._spin_char()} {self.theme.bold(self.label)} "
            f"{bar_col} {self.theme.bold(f'{cur}/{tot}')} {self.theme.cyan(f'({pct:3d}%)')}"
            f"{self.theme.dim(det)} {self.theme.slate(f'{elapsed:.1f}s')}"
        )
        self._write_line(vis, raw)

    def on_event(self, evt: dict[str, Any]) -> None:
        if not self.enabled:
            return
        phase = evt.get("phase")
        if phase == "build":
            self.status("building scene...")
        elif phase == "render_start":
            w = evt.get("width", "?")
            h = evt.get("height", "?")
            total = evt.get("total", "?")
            summary = evt.get("summary")
            if summary:
                self.status(f"rendering {total} frame(s) @ {w}x{h} ({summary})...")
            else:
                self.status(f"rendering {total} frame(s) @ {w}x{h}...")
        elif phase == "render":
            cur = int(evt.get("current", 0))
            tot = max(1, int(evt.get("total", 1)))
            fr = evt.get("frame", cur)
            suffix = " (cached)" if evt.get("skipped") else ""
            self.step(cur, tot, detail=f"frame {fr}{suffix}")

    def finish(self) -> float:
        elapsed = time.monotonic() - self.start_time
        if self.enabled and self.is_tty and self._active:
            self.stream.write("\r" + (" " * (self._last_len + 4)) + "\r")
            self.stream.flush()
            self._active = False
        return elapsed
