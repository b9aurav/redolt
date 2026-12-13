"""Headless Blender tool to generate `<asset>.assetinfo.json` sidecars (Sections 9 & 24.1)."""

from __future__ import annotations

import json
import math
import os
import sys

SRC_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from engine_blender.build.assets import compute_sha256, import_asset_objects, measure_asset_meshes
from engine_blender.build.scene_setup import clear_default_scene
from engine_blender.compat import check_blender_version, count_mesh_triangles

ROOT_MOTION_THRESHOLD_M = 0.05


def _extract_clips(bpy_module, fps: float) -> list[dict]:
    """Extracts animation clip metadata (`name`, `frames`, `fps`, `root_motion`) from loaded actions."""
    clips_out: list[dict] = []
    for action in sorted(bpy_module.data.actions, key=lambda a: a.name):
        frame_range = getattr(action, "frame_range", None)
        if frame_range is not None:
            span_frames = max(1, int(round(float(frame_range[1]) - float(frame_range[0]))))
        else:
            span_frames = 1

        max_travel = 0.0
        fcurves = getattr(action, "fcurves", None)
        if fcurves is not None:
            by_path: dict[str, dict[int, list[float]]] = {}
            for fc in fcurves:
                if fc.data_path == "location" and fc.array_index in (0, 1, 2):
                    vals = [float(kp.co[1]) for kp in fc.keyframe_points]
                    if vals:
                        by_path.setdefault(fc.data_path, {})[fc.array_index] = vals
            for _dp, axes in by_path.items():
                xs = axes.get(0, [0.0])
                ys = axes.get(1, [0.0])
                zs = axes.get(2, [0.0])
                n_pts = max(len(xs), len(ys), len(zs))
                pts = [
                    (
                        xs[min(i, len(xs) - 1)],
                        ys[min(i, len(ys) - 1)],
                        zs[min(i, len(zs) - 1)],
                    )
                    for i in range(n_pts)
                ]
                for i in range(1, len(pts)):
                    d = math.dist(pts[i - 1], pts[i])
                    if d > max_travel:
                        max_travel = d

        clips_out.append(
            {
                "name": action.name,
                "frames": span_frames,
                "fps": int(round(fps)) if fps > 0 else 24,
                "root_motion": bool(max_travel > ROOT_MOTION_THRESHOLD_M),
            }
        )
    return clips_out


def inspect_asset_file(asset_path: str) -> dict:
    """Imports `asset_path` inside Blender and computes its `.assetinfo.json` payload."""
    import bpy

    check_blender_version(bpy.app.version)
    clear_default_scene(bpy.context.scene)
    _kept, meshes, meta = import_asset_objects(asset_path, target_collection=bpy.context.scene.collection)
    measured = measure_asset_meshes(meshes)
    triangles = sum(count_mesh_triangles(m.data) for m in meshes if m.data is not None)
    fps = float(getattr(bpy.context.scene.render, "fps", 24) or 24)
    clips = _extract_clips(bpy, fps)

    payload: dict = {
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
    if clips:
        payload["clips"] = clips
    return payload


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
