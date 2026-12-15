from __future__ import annotations

import sys
from pathlib import Path
from typing import Any


class MeshRecipeBuildError(RuntimeError):
    """Structured Stage 2 error (X_MESH_FAILED) carrying the IR src object."""

    def __init__(self, message: str, src: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = "X_MESH_FAILED"
        self.message = message
        self.src = src

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.src is not None:
            payload["src"] = self.src
        return payload


def ensure_engine_geometry_on_path() -> Path | None:
    """Add packages/engine_geometry/src to sys.path if not already importable (stdlib only)."""
    try:
        import engine_geometry  # noqa: F401
        return None
    except ImportError:
        pass

    here = Path(__file__).resolve()
    # Expected layout: <repo>/packages/engine_blender/src/engine_blender/build/mesh_recipe.py
    for parent in here.parents:
        candidate = parent / "packages" / "engine_geometry" / "src"
        if candidate.is_dir():
            s = str(candidate)
            if s not in sys.path:
                sys.path.insert(0, s)
            return candidate
    return None


def _apply_custom_normals(mesh: Any, corner_normals: tuple[tuple[float, float, float], ...]) -> None:
    """Apply per-face-corner custom split normals (Blender 5.2 / 5.3 compatible)."""
    if hasattr(mesh, "polygons"):
        for poly in mesh.polygons:
            poly.use_smooth = True
    if hasattr(mesh, "normals_split_custom_set"):
        mesh.normals_split_custom_set(list(corner_normals))
    else:
        raise MeshRecipeBuildError("Blender mesh object does not support normals_split_custom_set")


def build_mesh_recipe(
    node: dict[str, Any],
    mesh_cache: dict[str, Any] | None = None,
    bpy_module: Any = None,
    disk_cache: Any = None,
    **_kwargs: Any,
) -> Any:
    """Build (or reuse by recipe_hash) a Blender object for an IR mesh_recipe node.

    Stage 2 rule: standard library + bpy + engine_geometry only.
    Nodes with equal recipe_hash share one mesh datablock.
    """
    src = node.get("src")
    geom = node.get("geometry") or {}
    if geom.get("kind") != "mesh_recipe":
        raise MeshRecipeBuildError(f"expected geometry.kind='mesh_recipe', got {geom.get('kind')!r}", src=src)

    bpy = bpy_module
    if bpy is None:
        try:
            import bpy as _bpy  # type: ignore[import-not-found]
            bpy = _bpy
        except ImportError as exc:
            raise MeshRecipeBuildError("bpy is not available in this Python environment", src=src) from exc

    ensure_engine_geometry_on_path()
    try:
        from engine_geometry import KERNEL_VERSION, GeometryError, build_mesh
    except ImportError as exc:
        raise MeshRecipeBuildError(f"failed to import engine_geometry: {exc}", src=src) from exc

    recipe_hash = geom.get("recipe_hash")
    if not isinstance(recipe_hash, str) or not recipe_hash:
        raise MeshRecipeBuildError("mesh_recipe missing recipe_hash", src=src)

    kernel_version = str(geom.get("kernel_version", "0.1.0"))
    try:
        req_ver = tuple(int(p) for p in kernel_version.split("."))
        cur_ver = tuple(int(p) for p in KERNEL_VERSION.split("."))
        if len(req_ver) != 3 or len(cur_ver) != 3:
            raise ValueError("semver must have 3 components")
    except ValueError as exc:
        raise MeshRecipeBuildError(f"invalid mesh_recipe kernel_version {kernel_version!r}", src=src) from exc
    if req_ver[0] != cur_ver[0] or req_ver > cur_ver:
        raise MeshRecipeBuildError(
            f"mesh_recipe requires kernel_version {kernel_version}, runtime has {KERNEL_VERSION}",
            src=src,
        )

    cache = mesh_cache if mesh_cache is not None else {}
    mesh_datablock = cache.get(recipe_hash)

    if mesh_datablock is None:
        op = geom.get("op")
        args = geom.get("args") or {}
        modifiers = geom.get("modifiers")
        try:
            if disk_cache is not None:
                mesh_data, _ = disk_cache.get_or_build(
                    recipe_hash,
                    kernel_version,
                    lambda: build_mesh(op, args, modifiers),
                )
            else:
                mesh_data = build_mesh(op, args, modifiers)
        except GeometryError as exc:
            raise MeshRecipeBuildError(f"kernel error ({exc.code}): {exc.message}", src=src) from exc
        except Exception as exc:
            raise MeshRecipeBuildError(f"unexpected kernel failure: {exc}", src=src) from exc

        mesh_name = f"recipe_{recipe_hash.split(':', 1)[-1][:12]}"
        mesh_datablock = bpy.data.meshes.new(mesh_name)
        mesh_datablock.from_pydata(list(mesh_data.vertices), [], list(mesh_data.faces))
        mesh_datablock.update()
        _apply_custom_normals(mesh_datablock, mesh_data.corner_normals)
        mesh_datablock.update()
        cache[recipe_hash] = mesh_datablock

    obj = bpy.data.objects.new(node["id"], mesh_datablock)
    transform = node.get("transform") or {}
    if "location" in transform:
        obj.location = tuple(transform["location"])
    if "rotation_euler" in transform:
        obj.rotation_euler = tuple(transform["rotation_euler"])
    if "rotation_order" in transform:
        obj.rotation_mode = transform["rotation_order"]
    if "scale" in transform:
        obj.scale = tuple(transform["scale"])
    return obj
