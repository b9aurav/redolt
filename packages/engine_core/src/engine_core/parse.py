"""YAML 1.2 / JSON safe parser preserving 1-based line and column source maps."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq, TaggedScalar
from ruamel.yaml.constructor import DuplicateKeyError
from ruamel.yaml.error import YAMLError

from .data import get_constants
from .errors import SourceLocation, Stage1Diagnostic, Stage1Error


@dataclass(frozen=True)
class ParsedDocument:
    """Parsed plain-Python config data along with its path-indexed source map."""

    data: dict[str, Any]
    source_map: dict[str, SourceLocation]
    entry_name: str
    sha256: str


def _make_loc(file_label: str, line0: int, col0: int, yaml_path: str) -> SourceLocation:
    return SourceLocation(
        file=file_label,
        line=max(1, line0 + 1),
        column=max(1, col0 + 1),
        yaml_path=yaml_path or "<root>",
    )


def _walk_and_extract(
    node: Any,
    yaml_path: str,
    file_label: str,
    fallback_loc: SourceLocation,
    source_map: dict[str, SourceLocation],
) -> Any:
    if isinstance(node, TaggedScalar) or (hasattr(node, "tag") and getattr(node.tag, "value", None) is not None):
        tag_val = getattr(getattr(node, "tag", None), "value", str(node))
        # Allow standard YAML tags only if none were explicitly tagged as custom
        if isinstance(node, TaggedScalar) or not str(tag_val).startswith("tag:yaml.org,2002:"):
            raise Stage1Error(
                [Stage1Diagnostic("E_SCHEMA", f"YAML tags are forbidden for security reasons: {tag_val}", fallback_loc)]
            )

    if isinstance(node, CommentedMap):
        source_map[yaml_path or "<root>"] = fallback_loc
        out: dict[str, Any] = {}
        for key, val in node.items():
            if not isinstance(key, str):
                raise Stage1Error(
                    [Stage1Diagnostic("E_SCHEMA", f"Mapping keys must be strings, got {type(key).__name__}", fallback_loc)]
                )
            child_path = f"{yaml_path}.{key}" if yaml_path else key
            lc_pair = node.lc.key(key) if hasattr(node, "lc") else None
            if lc_pair is not None:
                child_loc = _make_loc(file_label, lc_pair[0], lc_pair[1], child_path)
            else:
                child_loc = SourceLocation(file_label, fallback_loc.line, fallback_loc.column, child_path)
            source_map[child_path] = child_loc
            out[key] = _walk_and_extract(val, child_path, file_label, child_loc, source_map)
        return out

    if isinstance(node, CommentedSeq):
        source_map[yaml_path or "<root>"] = fallback_loc
        out_list: list[Any] = []
        for idx, item in enumerate(node):
            child_path = f"{yaml_path}[{idx}]"
            lc_pair = node.lc.item(idx) if hasattr(node, "lc") else None
            if lc_pair is not None:
                child_loc = _make_loc(file_label, lc_pair[0], lc_pair[1], child_path)
            else:
                child_loc = SourceLocation(file_label, fallback_loc.line, fallback_loc.column, child_path)
            source_map[child_path] = child_loc
            out_list.append(_walk_and_extract(item, child_path, file_label, child_loc, source_map))
        return out_list

    return node


_ID_MAP_PARENTS = frozenset({"objects", "parts", "actions", "controls", "states"})


def _classify_duplicate_key_code(raw_text: str, line0: int, col0: int) -> str:
    """Returns `E_DUPLICATE_ID` when duplicate key sits directly under an ID mapping."""
    lines = raw_text.splitlines()
    for idx in range(min(line0 - 1, len(lines) - 1), -1, -1):
        line = lines[idx]
        stripped = line.lstrip(" ")
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(stripped)
        if indent < col0 and ":" in stripped:
            parent_key = stripped.split(":", 1)[0].strip().strip("'\"")
            if parent_key in _ID_MAP_PARENTS:
                return "E_DUPLICATE_ID"
            return "E_SCHEMA"
    return "E_SCHEMA"


def parse_config_text(raw_text: str, file_label: str = "video.yaml") -> ParsedDocument:
    """Parses YAML 1.2 or JSON text into a `ParsedDocument` with source locations."""
    raw_bytes = raw_text.encode("utf-8")
    max_bytes = int(get_constants()["limits"]["max_file_size_bytes"])
    root_loc = SourceLocation(file=file_label, line=1, column=1, yaml_path="<root>")
    if len(raw_bytes) > max_bytes:
        raise Stage1Error(
            [Stage1Diagnostic("E_LIMIT", f"Config exceeds max file size ({len(raw_bytes)} > {max_bytes} bytes)", root_loc)]
        )

    yaml = YAML(typ="rt")
    yaml.version = (1, 2)
    yaml.allow_duplicate_keys = False

    try:
        loaded = yaml.load(raw_text)
    except DuplicateKeyError as exc:
        mark = exc.problem_mark
        loc = _make_loc(file_label, mark.line, mark.column, "<root>") if mark else root_loc
        code = _classify_duplicate_key_code(raw_text, mark.line, mark.column) if mark else "E_SCHEMA"
        raise Stage1Error([Stage1Diagnostic(code, f"Duplicate key in config: {exc.problem}", loc)]) from exc
    except YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        loc = _make_loc(file_label, mark.line, mark.column, "<root>") if mark else root_loc
        raise Stage1Error([Stage1Diagnostic("E_SCHEMA", f"YAML/JSON syntax error: {exc}", loc)]) from exc

    if not isinstance(loaded, CommentedMap):
        raise Stage1Error(
            [Stage1Diagnostic("E_SCHEMA", "Top-level config document must be a mapping/object", root_loc)]
        )

    source_map: dict[str, SourceLocation] = {"<root>": root_loc}
    plain = _walk_and_extract(loaded, "", file_label, root_loc, source_map)
    sha = hashlib.sha256(raw_bytes).hexdigest()
    return ParsedDocument(data=plain, source_map=source_map, entry_name=file_label, sha256=sha)


def parse_config_file(path: str | Path, project_root: str | Path | None = None) -> ParsedDocument:
    """Reads and parses a YAML/JSON config file, enforcing file-size limits."""
    p = Path(path)
    if project_root is not None:
        try:
            label = p.resolve().relative_to(Path(project_root).resolve()).as_posix()
        except ValueError:
            label = p.name
    else:
        label = p.name

    raw_bytes = p.read_bytes()
    max_bytes = int(get_constants()["limits"]["max_file_size_bytes"])
    root_loc = SourceLocation(file=label, line=1, column=1, yaml_path="<root>")
    if len(raw_bytes) > max_bytes:
        raise Stage1Error(
            [Stage1Diagnostic("E_LIMIT", f"Config exceeds max file size ({len(raw_bytes)} > {max_bytes} bytes)", root_loc)]
        )
    return parse_config_text(raw_bytes.decode("utf-8"), file_label=label)
