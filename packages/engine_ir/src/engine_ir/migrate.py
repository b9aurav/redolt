"""Pure-Python IR schema migration helpers (Section 20.1 & Section 23)."""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
from typing import Any


class IRMigrationError(ValueError):
    """Raised when an IR payload cannot be migrated."""


def migrate_ir_dict(payload: dict[str, Any], target_version: str = "0.2.0") -> dict[str, Any]:
    """Upgrades a `scene_ir.json` dictionary to `target_version` (no `bpy`)."""
    if not isinstance(payload, dict) or "ir_version" not in payload:
        raise IRMigrationError("Invalid IR payload: missing 'ir_version'")

    version_str = str(payload["ir_version"])
    parts = version_str.split(".")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        raise IRMigrationError(f"Invalid semantic version in IR: {version_str!r}")

    major, minor, _patch = (int(parts[0]), int(parts[1]), int(parts[2]))
    if major != 0:
        raise IRMigrationError(f"Unsupported IR major version {major} (expected 0)")

    if target_version != "0.2.0":
        raise IRMigrationError(f"Unsupported migration target version: {target_version!r}")

    out = deepcopy(payload)
    if minor >= 2:
        return out

    # 0.1.x -> 0.2.0: convert static `camera` block into camera node + target + cut
    cam = out.pop("camera", None)
    if not isinstance(cam, dict):
        raise IRMigrationError("IR 0.1 payload missing 'camera' object")

    frame_start = int(out.get("video", {}).get("frame_start", 0))
    first_src = (
        out["objects"][0]["src"]
        if out.get("objects")
        else {"file": out.get("source", {}).get("entry", "video.yaml"), "line": 1, "column": 1, "yaml_path": "camera"}
    )

    target_node = {
        "id": "main.target",
        "src": first_src,
        "parent": None,
        "attach": None,
        "pivot": None,
        "pre_subdivide": None,
        "geometry": {"kind": "group"},
        "material": None,
        "deform": {},
        "transform": {
            "location": list(cam["look_at"]),
            "rotation_euler": [0.0, 0.0, 0.0],
            "rotation_order": "XYZ",
            "scale": [1.0, 1.0, 1.0],
        },
    }
    camera_node = {
        "id": "main",
        "src": first_src,
        "parent": None,
        "attach": None,
        "pivot": None,
        "pre_subdivide": None,
        "geometry": {
            "kind": "camera",
            "lens_mm": cam["lens_mm"],
            "sensor_width_mm": cam["sensor_width_mm"],
            "dof": None,
        },
        "track_to": "main.target",
        "material": None,
        "deform": {},
        "transform": {
            "location": list(cam["location"]),
            "rotation_euler": [0.0, 0.0, 0.0],
            "rotation_order": "XYZ",
            "scale": [1.0, 1.0, 1.0],
        },
    }

    objects = list(out.get("objects", []))
    objects.extend([target_node, camera_node])
    out["objects"] = objects
    out["cuts"] = [{"frame": frame_start, "camera": "main"}]

    features = list(out.get("features", []))
    for feat in ("camera_nodes", "camera_cuts"):
        if feat not in features:
            features.append(feat)
    out["features"] = features
    out["ir_version"] = "0.2.0"
    return out


def migrate_ir_file(
    src_path: Path,
    dst_path: Path | None = None,
    target_version: str = "0.2.0",
) -> tuple[Path, dict[str, Any]]:
    """Reads `src_path`, migrates its IR dictionary, writes to `dst_path`, and returns `(out_path, payload)`."""
    raw = json.loads(src_path.read_text(encoding="utf-8"))
    migrated = migrate_ir_dict(raw, target_version=target_version)
    out_file = dst_path if dst_path is not None else src_path
    out_file.write_text(json.dumps(migrated, sort_keys=True, indent=2) + "\n", encoding="utf-8", newline="\n")
    return out_file, migrated
