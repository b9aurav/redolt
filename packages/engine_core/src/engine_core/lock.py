"""Static geometry layout lock writer and verifier (Section 27.1)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from engine_ir import SceneIR

from .errors import SourceLocation, Stage1Diagnostic, Stage1Error

LOCK_VERSION = 1


def _extract_locked_nodes(ir_dict: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Extracts the static structural fields for every IR object node."""
    nodes_out: dict[str, dict[str, Any]] = {}
    for node in ir_dict.get("objects", []):
        nid = node["id"]
        nodes_out[nid] = {
            "id": nid,
            "parent": node.get("parent"),
            "attach": node.get("attach"),
            "pivot": node.get("pivot"),
            "geometry": node.get("geometry"),
            "transform": node.get("transform"),
        }
    return nodes_out


def _extract_locked_tracks(ir_dict: dict[str, Any]) -> list[dict[str, Any]]:
    """Extracts deterministic track identity, channel, and keyframe data."""
    tracks_out: list[dict[str, Any]] = []
    for trk in ir_dict.get("tracks", []):
        tracks_out.append(
            {
                "id": trk["id"],
                "target": trk["target"],
                "keys": trk["keys"],
            }
        )
    return tracks_out


def _compute_digest(nodes: dict[str, Any], tracks: list[dict[str, Any]] | None = None) -> str:
    payload: Any = nodes if tracks is None else {"nodes": nodes, "tracks": tracks}
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_lock_payload(ir: SceneIR, lock_tracks: bool = False) -> dict[str, Any]:
    """Builds a deterministic layout lock dictionary from a compiled `SceneIR`."""
    ir_dict = ir.model_dump(mode="json")
    nodes = _extract_locked_nodes(ir_dict)
    tracks = _extract_locked_tracks(ir_dict) if lock_tracks else None
    payload: dict[str, Any] = {
        "lock_version": LOCK_VERSION,
        "ir_version": ir_dict["ir_version"],
        "nodes": nodes,
        "digest": _compute_digest(nodes, tracks=tracks),
    }
    if tracks is not None:
        payload["tracks"] = tracks
    return payload


def write_layout_lock(ir: SceneIR, lock_path: Path, lock_tracks: bool = False) -> dict[str, Any]:
    """Serializes `layout.lock.json` to disk and returns the written payload."""
    payload = build_lock_payload(ir, lock_tracks=lock_tracks)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_text(json.dumps(payload, sort_keys=True, indent=2) + "\n", encoding="utf-8", newline="\n")
    return payload


def _diff_node_fields(expected: dict[str, Any], actual: dict[str, Any]) -> list[str]:
    """Returns sorted dotted field names where two locked node snapshots differ."""
    changed_fields: list[str] = []
    for field_name in ("parent", "attach", "pivot", "geometry", "transform"):
        exp_val = expected.get(field_name)
        act_val = actual.get(field_name)
        if exp_val == act_val:
            continue
        if isinstance(exp_val, dict) and isinstance(act_val, dict):
            sub_keys = sorted(set(exp_val.keys()) | set(act_val.keys()))
            for sk in sub_keys:
                if exp_val.get(sk) != act_val.get(sk):
                    changed_fields.append(f"{field_name}.{sk}")
        else:
            changed_fields.append(field_name)
    return changed_fields


def verify_layout_lock(
    ir: SceneIR,
    lock_path: Path,
    lock_tracks: bool = False,
) -> None:
    """Compares `ir` against `lock_path`, raising `E_LAYOUT_CHANGED` on any structural difference."""
    cli_loc = SourceLocation(file=str(lock_path), line=1, column=1, yaml_path="--lock")
    if not lock_path.is_file():
        raise Stage1Error(
            [Stage1Diagnostic("E_SCHEMA", f"Layout lock file not found: '{lock_path}'", cli_loc)]
        )

    try:
        lock_data = json.loads(lock_path.read_text(encoding="utf-8"))
        if not isinstance(lock_data, dict) or lock_data.get("lock_version") != LOCK_VERSION:
            raise ValueError(f"unsupported lock_version: {lock_data.get('lock_version')!r}")
        expected_nodes = lock_data["nodes"]
        if not isinstance(expected_nodes, dict):
            raise ValueError("'nodes' must be a mapping")
        recorded_digest = lock_data.get("digest")
        locked_tracks = lock_data.get("tracks")
    except (OSError, json.JSONDecodeError, KeyError, ValueError) as exc:
        raise Stage1Error(
            [Stage1Diagnostic("E_SCHEMA", f"Invalid layout lock file '{lock_path}': {exc}", cli_loc)]
        ) from exc

    # Verify lock file integrity against its SHA-256 digest
    expected_digest = _compute_digest(expected_nodes, tracks=locked_tracks)
    if recorded_digest != expected_digest:
        raise Stage1Error(
            [
                Stage1Diagnostic(
                    "E_LAYOUT_CHANGED",
                    f"Layout lock digest mismatch in '{lock_path}' (file modified or corrupted)",
                    cli_loc,
                    details={"added": [], "removed": [], "changed": {}, "digest_mismatch": True},
                )
            ]
        )

    ir_dict = ir.model_dump(mode="json")
    actual_nodes = _extract_locked_nodes(ir_dict)

    added = sorted(set(actual_nodes.keys()) - set(expected_nodes.keys()))
    removed = sorted(set(expected_nodes.keys()) - set(actual_nodes.keys()))
    changed: dict[str, list[str]] = {}
    for nid in sorted(set(actual_nodes.keys()) & set(expected_nodes.keys())):
        fields = _diff_node_fields(expected_nodes[nid], actual_nodes[nid])
        if fields:
            changed[nid] = fields

    tracks_changed = False
    if lock_tracks and locked_tracks is None:
        tracks_changed = True
    elif locked_tracks is not None:
        actual_tracks = _extract_locked_tracks(ir_dict)
        if actual_tracks != locked_tracks:
            tracks_changed = True

    if added or removed or changed or tracks_changed:
        summary_parts: list[str] = []
        if added:
            summary_parts.append(f"added: {', '.join(added)}")
        if removed:
            summary_parts.append(f"removed: {', '.join(removed)}")
        if changed:
            ch_str = ", ".join(f"{nid} ({', '.join(flds)})" for nid, flds in changed.items())
            summary_parts.append(f"changed: {ch_str}")
        if tracks_changed:
            summary_parts.append("tracks changed")

        details: dict[str, Any] = {
            "added": added,
            "removed": removed,
            "changed": changed,
        }
        if lock_tracks or locked_tracks is not None:
            details["tracks_changed"] = tracks_changed

        raise Stage1Error(
            [
                Stage1Diagnostic(
                    "E_LAYOUT_CHANGED",
                    f"Layout differs from '{lock_path.name}': {'; '.join(summary_parts)}",
                    cli_loc,
                    hint="Re-run with --write-lock if the geometry change is intentional",
                    details=details,
                )
            ]
        )
