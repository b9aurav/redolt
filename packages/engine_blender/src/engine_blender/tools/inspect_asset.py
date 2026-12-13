"""Headless Blender tool to generate `<asset>.assetinfo.json` sidecars."""

from __future__ import annotations

import json
import os
import sys

SRC_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from engine_blender.build.assets import compute_sha256, import_asset_objects, measure_asset_meshes
from engine_blender.build.scene_setup import clear_default_scene
from engine_blender.compat import check_blender_version, count_mesh_triangles


def inspect_asset_file(asset_path: str) -> dict:
    """Imports `asset_path` inside Blender and computes its `.assetinfo.json` payload."""
    import bpy

    check_blender_version(bpy.app.version)
    clear_default_scene(bpy.context.scene)
    _kept, meshes, meta = import_asset_objects(asset_path, target_collection=bpy.context.scene.collection)
    measured = measure_asset_meshes(meshes)
    triangles = sum(count_mesh_triangles(m.data) for m in meshes if m.data is not None)

    return {
        "asset_id": os.path.splitext(os.path.basename(asset_path))[0],
        "source": os.path.basename(asset_path),
        "sha256": compute_sha256(asset_path),
        "blender_version": ".".join(str(x) for x in bpy.app.version),
        "bbox": measured["bbox"],
        "anchors": measured["anchors"],
        "segments": measured["segments"],
        "triangles": triangles,
        "shape_keys": meta["shape_keys"],
        "bones": meta["bones"],
        "materials": meta["materials"],
    }


def main() -> int:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else sys.argv[1:]
    if not argv:
        print("Usage: blender --factory-startup -b -P inspect_asset.py -- <asset_path>", file=sys.stderr)
        return 2
    asset_path = os.path.abspath(argv[0])
    sidecar = f"{os.path.splitext(asset_path)[0]}.assetinfo.json"
    info = inspect_asset_file(asset_path)
    with open(sidecar, "w", encoding="utf-8", newline="\n") as f:
        json.dump(info, f, indent=2, sort_keys=True)
        f.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
