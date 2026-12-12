"""Structured runtime errors for Stage 2 headless Blender execution."""

from __future__ import annotations

from typing import Any


class EngineBlenderError(Exception):
    """Structured Stage 2 failure mapped to an `ENGINE_ERROR` stderr line."""

    def __init__(
        self,
        code: str,
        message: str,
        src: dict[str, Any] | None = None,
        hint: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.src = src
        self.hint = hint

    def to_payload(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "src": self.src,
            "hint": self.hint,
        }
