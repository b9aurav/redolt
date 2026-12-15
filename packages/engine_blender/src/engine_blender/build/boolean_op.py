"""Stage 2 Boolean difference builder using Blender's exact solver and versioned disk cache."""

from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path
from typing import Any

from .errors import EngineBlenderError
from .mesh_recipe import ensure_engine_geometry_on_path

_TOLERANCE_BOUNDS_M = 1e-3
_TOLERANCE_VOL_M3 = 1e-12
_TOLERANCE_VOL_DECREASE_M3 = 1e-9


def compute_boolean_cache_key(recipe_hash: str, blender_version: str) -> str:
    """Compute cache digest combining IR boolean recipe_hash and Blender version."""
    raw = f"{recipe_hash}|{blender_version}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _load_cached_boolean(
    cache_path: Path,
    recipe_hash: str,
    blender_version: str,
) -> tuple[list[tuple[float, float, float]], list[tuple[int, ...]]] | None:
    if not cache_path.is_file():
        return None
    try:
        with gzip.open(cache_path, "rt", encoding="utf-8") as fh:
            payload = json.load(fh)
        if payload.get("recipe_hash") != recipe_hash or payload.get("blender_version") != blender_version:
            return None
        verts = [tuple(float(c) for c in v) for v in payload["vertices"]]
        faces = [tuple(int(i) for i in f) for f in payload["faces"]]
        if not verts or not faces:
            return None
        return verts, faces
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _save_cached_boolean(
    cache_path: Path,
    recipe_hash: str,
    blender_version: str,
    vertices: list[tuple[float, float, float]],
    faces: list[tuple[int, ...]],
) -> None:
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "recipe_hash": recipe_hash,
            "blender_version": blender_version,
            "vertices": [list(v) for v in vertices],
            "faces": [list(f) for f in faces],
        }
        tmp_path = cache_path.with_suffix(".tmp")
        with gzip.open(tmp_path, "wt", encoding="utf-8") as fh:
            json.dump(payload, fh, separators=(",", ":"))
        tmp_path.replace(cache_path)
    except OSError:
        # Cache write failure should not abort a valid build.
        pass


def _build_operand_verts_faces(
    operand: dict[str, Any],
    build_mesh_fn: Any,
    src: dict[str, Any] | None,
) -> tuple[list[tuple[float, float, float]], list[tuple[int, ...]]]:
    mesh_data = build_mesh_fn(operand["op"], operand["args"], operand.get("modifiers"))
    off = operand.get("offset", [0.0, 0.0])
    ox = float(off[0])
    oy = float(off[1])
    oz = float(operand.get("elevation", 0.0))
    verts = [(float(v[0]) + ox, float(v[1]) + oy, float(v[2]) + oz) for v in mesh_data.vertices]
    faces = [tuple(int(i) for i in f) for f in mesh_data.faces]
    if not verts or not faces:
        raise EngineBlenderError("X_BOOLEAN_FAILED", "Boolean operand produced empty mesh", src=src)
    return verts, faces


def _verify_and_extract_bmesh(
    bm: Any,
    vol_before: float,
    src_bmin: tuple[float, float, float],
    src_bmax: tuple[float, float, float],
    src: dict[str, Any] | None,
) -> tuple[list[tuple[float, float, float]], list[tuple[int, ...]]]:
    bm.verts.ensure_lookup_table()
    bm.edges.ensure_lookup_table()
    bm.faces.ensure_lookup_table()

    if len(bm.verts) == 0 or len(bm.faces) == 0:
        raise EngineBlenderError(
            "X_BOOLEAN_FAILED",
            "Boolean difference produced empty geometry (cutter removed entire source mesh)",
            src=src,
        )

    for edge in bm.edges:
        if not edge.is_manifold:
            raise EngineBlenderError(
                "X_BOOLEAN_FAILED",
                "Boolean difference produced non-manifold edge",
                src=src,
            )

    vol_after = float(bm.calc_volume(signed=True))
    if vol_after <= _TOLERANCE_VOL_M3:
        raise EngineBlenderError(
            "X_BOOLEAN_FAILED",
            f"Boolean difference produced non-positive volume ({vol_after:.6e})",
            src=src,
        )
    if vol_after >= vol_before - _TOLERANCE_VOL_DECREASE_M3:
        raise EngineBlenderError(
            "X_BOOLEAN_FAILED",
            f"Boolean difference did not reduce source volume (before={vol_before:.6e}, after={vol_after:.6e})",
            src=src,
        )

    xs = [float(v.co.x) for v in bm.verts]
    ys = [float(v.co.y) for v in bm.verts]
    zs = [float(v.co.z) for v in bm.verts]
    rmin = (min(xs), min(ys), min(zs))
    rmax = (max(xs), max(ys), max(zs))
    for axis in range(3):
        if rmin[axis] < src_bmin[axis] - _TOLERANCE_BOUNDS_M or rmax[axis] > src_bmax[axis] + _TOLERANCE_BOUNDS_M:
            raise EngineBlenderError(
                "X_BOOLEAN_FAILED",
                f"Boolean result bounds ({rmin}..{rmax}) exceed source bounds ({src_bmin}..{src_bmax})",
                src=src,
            )

    bm.verts.index_update()
    verts = [(float(v.co.x), float(v.co.y), float(v.co.z)) for v in bm.verts]
    faces = [tuple(int(v.index) for v in f.verts) for f in bm.faces]
    return verts, faces


def build_boolean_object(
    node: dict[str, Any],
    *,
    project_root: str | None = None,
    scene: Any = None,
    **_kwargs: Any,
) -> Any:
    """Build an IR `boolean` (difference) node using Blender's exact solver and versioned cache."""
    import bmesh
    import bpy

    src = node.get("src")
    geom = node["geometry"]
    if geom.get("op") != "difference":
        raise EngineBlenderError(
            "X_BOOLEAN_FAILED",
            f"Unsupported boolean op '{geom.get('op')}'",
            src=src,
        )

    ensure_engine_geometry_on_path()
    try:
        from engine_geometry import KERNEL_VERSION, GeometryError, build_mesh
    except ImportError as exc:
        raise EngineBlenderError("X_BOOLEAN_FAILED", f"Failed to import kernel: {exc}", src=src) from exc

    kernel_version = str(geom.get("kernel_version", "0.1.0"))
    try:
        req_ver = tuple(int(p) for p in kernel_version.split("."))
        cur_ver = tuple(int(p) for p in KERNEL_VERSION.split("."))
        if len(req_ver) != 3 or len(cur_ver) != 3:
            raise ValueError("semver must have 3 components")
    except ValueError as exc:
        raise EngineBlenderError("X_BOOLEAN_FAILED", f"Invalid kernel_version {kernel_version!r}", src=src) from exc
    if req_ver[0] != cur_ver[0] or req_ver > cur_ver:
        raise EngineBlenderError(
            "X_BOOLEAN_FAILED",
            f"boolean requires kernel_version {kernel_version}, runtime has {KERNEL_VERSION}",
            src=src,
        )

    recipe_hash = str(geom.get("recipe_hash") or "")
    if not recipe_hash:
        raise EngineBlenderError("X_BOOLEAN_FAILED", "boolean geometry missing recipe_hash", src=src)

    blender_version = ".".join(str(x) for x in bpy.app.version)
    cache_key = compute_boolean_cache_key(recipe_hash, blender_version)
    mesh_name = f"bool_{cache_key[:16]}"

    existing_mesh = bpy.data.meshes.get(mesh_name)
    if existing_mesh is not None:
        return bpy.data.objects.new(node["id"], existing_mesh)

    cache_path: Path | None = None
    if project_root:
        cache_path = Path(project_root) / ".engine_cache" / "booleans" / f"{cache_key}.json.gz"
        cached = _load_cached_boolean(cache_path, recipe_hash, blender_version)
        if cached is not None:
            verts, faces = cached
            mesh_datablock = bpy.data.meshes.new(mesh_name)
            mesh_datablock.from_pydata(verts, [], faces)
            mesh_datablock.update()
            return bpy.data.objects.new(node["id"], mesh_datablock)

    target_scene = scene or bpy.context.scene
    temp_objs: list[Any] = []
    temp_meshes: list[Any] = []
    source_obj: Any = None

    try:
        try:
            src_verts, src_faces = _build_operand_verts_faces(geom["source"], build_mesh, src)
            cutter_meshes_data = [
                _build_operand_verts_faces(c_op, build_mesh, src) for c_op in geom["cutters"]
            ]
        except GeometryError as exc:
            raise EngineBlenderError("X_BOOLEAN_FAILED", f"Kernel error: {exc.message}", src=src) from exc

        src_bmin = (
            min(v[0] for v in src_verts),
            min(v[1] for v in src_verts),
            min(v[2] for v in src_verts),
        )
        src_bmax = (
            max(v[0] for v in src_verts),
            max(v[1] for v in src_verts),
            max(v[2] for v in src_verts),
        )

        source_mesh = bpy.data.meshes.new(f"__tmp_bool_src_{node['id']}")
        temp_meshes.append(source_mesh)
        source_mesh.from_pydata(src_verts, [], src_faces)
        source_mesh.update()

        bm_before = bmesh.new()
        try:
            bm_before.from_mesh(source_mesh)
            vol_before = float(bm_before.calc_volume(signed=True))
        finally:
            bm_before.free()

        if vol_before <= _TOLERANCE_VOL_M3:
            raise EngineBlenderError(
                "X_BOOLEAN_FAILED",
                f"Source operand has non-positive volume ({vol_before:.6e})",
                src=src,
            )

        source_obj = bpy.data.objects.new(f"__tmp_bool_src_obj_{node['id']}", source_mesh)
        temp_objs.append(source_obj)
        target_scene.collection.objects.link(source_obj)

        for idx, (c_verts, c_faces) in enumerate(cutter_meshes_data):
            c_mesh = bpy.data.meshes.new(f"__tmp_bool_cut_{node['id']}_{idx}")
            temp_meshes.append(c_mesh)
            c_mesh.from_pydata(c_verts, [], c_faces)
            c_mesh.update()

            c_obj = bpy.data.objects.new(f"__tmp_bool_cut_obj_{node['id']}_{idx}", c_mesh)
            temp_objs.append(c_obj)
            target_scene.collection.objects.link(c_obj)

            mod = source_obj.modifiers.new(name=f"BoolDiff_{idx}", type="BOOLEAN")
            mod.operation = "DIFFERENCE"
            mod.solver = "EXACT"
            mod.object = c_obj

        depsgraph = bpy.context.evaluated_depsgraph_get()
        depsgraph.update()
        eval_obj = source_obj.evaluated_get(depsgraph)
        eval_mesh = eval_obj.to_mesh()
        if eval_mesh is None:
            raise EngineBlenderError("X_BOOLEAN_FAILED", "Failed to evaluate boolean modifier", src=src)

        bm_after = bmesh.new()
        try:
            bm_after.from_mesh(eval_mesh)
            res_verts, res_faces = _verify_and_extract_bmesh(
                bm_after,
                vol_before=vol_before,
                src_bmin=src_bmin,
                src_bmax=src_bmax,
                src=src,
            )
        finally:
            bm_after.free()
            eval_obj.to_mesh_clear()

        if cache_path is not None:
            _save_cached_boolean(cache_path, recipe_hash, blender_version, res_verts, res_faces)

        mesh_datablock = bpy.data.meshes.new(mesh_name)
        mesh_datablock.from_pydata(res_verts, [], res_faces)
        mesh_datablock.update()
        return bpy.data.objects.new(node["id"], mesh_datablock)
    finally:
        for obj in reversed(temp_objs):
            try:
                bpy.data.objects.remove(obj, do_unlink=True)
            except Exception:
                pass
        for msh in reversed(temp_meshes):
            try:
                bpy.data.meshes.remove(msh, do_unlink=True)
            except Exception:
                pass
