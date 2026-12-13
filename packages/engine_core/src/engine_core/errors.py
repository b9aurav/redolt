"""Structured Stage 1 compiler errors, warnings, and source-map formatting."""

from __future__ import annotations

from dataclasses import dataclass
import difflib
import json
from typing import Any, Iterable


@dataclass(frozen=True)
class SourceLocation:
    """1-based source location pointing back to the YAML/JSON config."""

    file: str
    line: int
    column: int
    yaml_path: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "file": self.file,
            "line": self.line,
            "column": self.column,
            "yaml_path": self.yaml_path,
        }


@dataclass(frozen=True)
class Stage1Diagnostic:
    """One structured Stage 1 error or warning item."""

    code: str
    message: str
    src: SourceLocation
    hint: str | None = None
    details: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "src": self.src.to_dict(),
            "hint": self.hint,
        }
        if self.details is not None:
            payload["details"] = self.details
        return payload

    def format_human(self) -> str:
        loc = f"{self.src.file}:{self.src.line}:{self.src.column}"
        base = f"{self.code} [{loc}] ({self.src.yaml_path}): {self.message}"
        if self.hint:
            return f"{base} (hint: {self.hint})"
        return base


class Stage1Error(Exception):
    """Collection of one or more structured Stage 1 errors."""

    def __init__(self, items: list[Stage1Diagnostic]) -> None:
        if not items:
            raise ValueError("Stage1Error requires at least one diagnostic")
        self.items = items
        super().__init__("\n".join(item.format_human() for item in items))

    def to_json(self) -> str:
        if len(self.items) == 1:
            return json.dumps(self.items[0].to_dict(), sort_keys=True)
        return json.dumps({"errors": [i.to_dict() for i in self.items]}, sort_keys=True)


def suggest_near_match(value: str, candidates: Iterable[str]) -> str | None:
    """Returns a `'did you mean ...?'` hint when a close candidate exists."""
    matches = difflib.get_close_matches(value, list(candidates), n=1, cutoff=0.6)
    if matches:
        return f"did you mean '{matches[0]}'?"
    return None
