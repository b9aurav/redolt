"""Shared `.glb`/`.blend` asset import, filtering, and measurement rules (Section 9)."""

from __future__ import annotations

import hashlib
import os
from typing import Any

from .errors import EngineBlenderError


def compute_sha256(path: str) -> str:
    """Computes lowercase hex SHA-256 of a file."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def resolve_sandboxed_asset_path(project_root: str, rel_path: str, src: dict[str, Any] | None = None) -> str:
    """Resolves root-relative `rel_path` inside `project_root`, rejecting escapes."""
    if not rel_path or os.path.isabs(rel_path) or "\\" in rel_path or ".." in rel_path.split("/"):
        raise EngineBlenderError("X_ASSET_IMPORT_FAILED", f"Invalid asset path '{rel_path}'", src=src)
    root_real = os.path.realpath(os.path.abspath(project_root))
    target_real = os.path.realpath(os.path.abspath(os.path.join(root_real, rel_path)))
    if os.path.commonpath([root_real, target_real]) != root_real or target_real == root_real:
        raise EngineBlenderError("X_ASSET_IMPORT_FAILED", f"Asset path escapes root: '{rel_path}'", src=src)
    if not os.path.isfile(target_real):
        raise EngineBlenderError("X_ASSET_IMPORT_FAILED", f"Asset file missing: '{rel_path}'", src=src)
    return target_real


def import_asset_objects(
    filepath: str,
    target_collection: Any | None = None,
    src: dict[str, Any] | None = None,
) -> tuple[list[Any], list[Any], dict[str, list[Any]]]:
    """Imports `.glb`/`.blend` using canonical v1 rules (meshes + empties only).

    Returns `(kept_objects, mesh_objects, extra_metadata)` where `extra_metadata`
    records `bones`, `shape_keys`, and `materials` inspected prior to filtering.
    """
    import bpy

    ext = os.path.splitext(filepath)[1].lower()
    collection = target_collection if target_collection is not None else bpy.context.scene.collection

    if ext in (".glb", ".gltf"):
        before = set(bpy.data.objects)
        try:
            bpy.ops.import_scene.gltf(filepath=filepath)
        except Exception as exc:
            raise EngineBlenderError("X_ASSET_IMPORT_FAILED", f"glTF import failed: {exc}", src=src) from exc
        imported = [o for o in bpy.data.objects if o not in before]
    elif ext == ".blend":
        try:
            with bpy.data.libraries.load(filepath, link=False) as (data_from, data_to):
                data_to.objects = list(data_from.objects)
        except Exception as exc:
            raise EngineBlenderError("X_ASSET_IMPORT_FAILED", f".blend load failed: {exc}", src=src) from exc
        imported = [o for o in data_to.objects if o is not None]
        for obj in imported:
            if obj.name not in collection.objects:
                collection.objects.link(obj)
    else:
        raise EngineBlenderError("X_ASSET_IMPORT_FAILED", f"Unsupported asset format '{ext}'", src=src)

    bpy.context.view_layer.update()

    # Collect metadata (shape_keys, bones, materials) before stripping armatures
    shape_keys_by_name: dict[str, dict[str, Any]] = {}
    bones_set: list[str] = []
    materials_set: list[str] = []
    for obj in imported:
        if obj.type == "ARMATURE" and obj.data is not None:
            for bone in getattr(obj.data, "bones", ()):
                if bone.name not in bones_set:
                    bones_set.append(bone.name)
        elif obj.type == "MESH" and obj.data is not None:
            sk = getattr(obj.data, "shape_keys", None)
            if sk is not None:
                for kb in getattr(sk, "key_blocks", ()):
                    if kb.name == "Basis":
                        continue
                    smin = round(float(getattr(kb, "slider_min", 0.0)), 6)
                    smax = round(float(getattr(kb, "slider_max", 1.0)), 6)
                    if kb.name not in shape_keys_by_name:
                        shape_keys_by_name[kb.name] = {"name": kb.name, "min": smin, "max": smax}
                    else:
                        shape_keys_by_name[kb.name]["min"] = min(shape_keys_by_name[kb.name]["min"], smin)
                        shape_keys_by_name[kb.name]["max"] = max(shape_keys_by_name[kb.name]["max"], smax)
            for mat in getattr(obj.data, "materials", ()):
                if mat is not None and mat.name not in materials_set:
                    materials_set.append(mat.name)
    shape_keys_list = list(shape_keys_by_name.values())

    kept: list[Any] = []
    to_remove: list[Any] = []
    for obj in imported:
        if obj.type in ("MESH", "EMPTY"):
            kept.append(obj)
        else:
            to_remove.append(obj)

    kept_set = set(kept)
    world_mats = {obj: obj.matrix_world.copy() for obj in kept}
    for obj in kept:
        if obj.parent is not None and obj.parent not in kept_set:
            obj.parent = None
            obj.matrix_parent_inverse.identity()
            obj.matrix_basis = world_mats[obj]

    for obj in to_remove:
        bpy.data.objects.remove(obj, do_unlink=True)

    meshes = [o for o in kept if o.type == "MESH"]
    if not meshes:
        raise EngineBlenderError("X_ASSET_IMPORT_FAILED", f"Asset '{filepath}' contains no meshes", src=src)

    meta = {
        "shape_keys": shape_keys_list,
        "bones": bones_set,
        "materials": materials_set,
    }
    return kept, meshes, meta


def _count_distinct_rows(coords: list[float], merge_tol: float = 1e-4) -> int:
    if not coords:
        return 0
    sorted_vals = sorted(coords)
    count = 1
    anchor = sorted_vals[0]
    for v in sorted_vals[1:]:
        if v - anchor > merge_tol:
            count += 1
            anchor = v
    return count


def measure_asset_meshes(meshes: list[Any], merge_tol: float = 1e-4) -> dict[str, Any]:
    """Measures canonical world-space AABB, anchors, and per-axis vertex row counts."""
    xs: list[float] = []
    ys: list[float] = []
    zs: list[float] = []

    for obj in meshes:
        mat_w = obj.matrix_world
        for v in obj.data.vertices:
            p = mat_w @ v.co
            xs.append(float(p.x))
            ys.append(float(p.y))
            zs.append(float(p.z))

    min_pt = [round(min(xs), 6), round(min(ys), 6), round(min(zs), 6)]
    max_pt = [round(max(xs), 6), round(max(ys), 6), round(max(zs), 6)]
    cx = round(0.5 * (min_pt[0] + max_pt[0]), 6)
    cy = round(0.5 * (min_pt[1] + max_pt[1]), 6)
    cz = round(0.5 * (min_pt[2] + max_pt[2]), 6)

    anchors = {
        "top": [cx, cy, max_pt[2]],
        "bottom": [cx, cy, min_pt[2]],
        "left_edge": [min_pt[0], cy, cz],
        "right_edge": [max_pt[0], cy, cz],
        "front_edge": [cx, min_pt[1], cz],
        "back_edge": [cx, max_pt[1], cz],
        "center": [cx, cy, cz],
    }
    segments = {
        "x": _count_distinct_rows(xs, merge_tol=merge_tol),
        "y": _count_distinct_rows(ys, merge_tol=merge_tol),
        "z": _count_distinct_rows(zs, merge_tol=merge_tol),
    }
    return {
        "bbox": {"min": min_pt, "max": max_pt},
        "anchors": anchors,
        "segments": segments,
    }
