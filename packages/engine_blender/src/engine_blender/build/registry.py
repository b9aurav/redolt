"""Stage 2 registry mapping IR geometry kinds, features, and track channels to handlers."""

from __future__ import annotations

from typing import Any, Callable

from .assets import compute_sha256, import_asset_objects, resolve_sandboxed_asset_path
from .errors import EngineBlenderError
from .primitives import create_primitive_mesh
from .mesh_recipe import build_mesh_recipe

SUPPORTED_FEATURES: tuple[str, ...] = (
    "material_pbr",
    "material_noise",
    "shading_bevel",
    "sky_nishita",
    "sky_hdri",
    "color_management",
    "post_glare",
    "camera_nodes",
    "camera_cuts",
    "dof",
    "camera_clip",
    "rest_scale",
    "clips",
    "text",
    "audio",
    "mesh_recipe"
)

SUPPORTED_GEOMETRY_KINDS: tuple[str, ...] = (
    "group",
    "primitive",
    "asset",
    "camera",
    "text",
    "mesh_recipe",
)

SUPPORTED_CHANNELS: tuple[str, ...] = (
    "location.x",
    "location.y",
    "location.z",
    "rotation_euler.x",
    "rotation_euler.y",
    "rotation_euler.z",
    "scale.x",
    "scale.y",
    "scale.z",
    "deform.bend.angle",
    "material.color.r",
    "material.color.g",
    "material.color.b",
    "camera.lens_mm",
)


def build_group_object(node: dict[str, Any], **_kwargs: Any):
    """Builds an Empty object for an IR `group` node."""
    import bpy

    return bpy.data.objects.new(node["id"], None)


def build_primitive_object(node: dict[str, Any], **_kwargs: Any):
    """Builds a Mesh object for an IR `primitive` node."""
    import bpy

    geom = node["geometry"]
    mesh = create_primitive_mesh(
        name=f"{node['id']}_mesh",
        shape=geom["shape"],
        size=geom["size"],
        segments=int(geom["segments"]),
        src=node.get("src"),
    )
    return bpy.data.objects.new(node["id"], mesh)


def build_camera_object(node: dict[str, Any], **_kwargs: Any):
    """Builds a Camera object for an IR `camera` node (Section 23)."""
    import bpy

    geom = node["geometry"]
    cam_data = bpy.data.cameras.new(name=f"{node['id']}_cam")
    cam_data.lens = float(geom["lens_mm"])
    cam_data.sensor_width = float(geom["sensor_width_mm"])
    if geom.get("clip_start_m") is not None:
        cam_data.clip_start = float(geom["clip_start_m"])
    if geom.get("clip_end_m") is not None:
        cam_data.clip_end = float(geom["clip_end_m"])
    return bpy.data.objects.new(node["id"], cam_data)


def build_asset_object(
    node: dict[str, Any],
    *,
    assets_by_id: dict[str, dict[str, Any]] | None = None,
    project_root: str | None = None,
    scene: Any = None,
    imported_actions_out: dict[str, dict[str, Any]] | None = None,
):
    """Imports an IR `asset` part under one root Empty (Section 9 & Section 24.1)."""
    import bpy

    src = node.get("src")
    asset_id = (node.get("geometry") or {}).get("asset_id")
    if not assets_by_id or asset_id not in assets_by_id:
        raise EngineBlenderError("X_ASSET_IMPORT_FAILED", f"Unknown asset_id '{asset_id}'", src=src)
    if not project_root:
        raise EngineBlenderError("X_ASSET_IMPORT_FAILED", "Missing project root for asset import", src=src)

    asset_entry = assets_by_id[asset_id]
    asset_path = resolve_sandboxed_asset_path(project_root, asset_entry["path"], src=src)
    actual_sha = compute_sha256(asset_path)
    if actual_sha != asset_entry["sha256"]:
        raise EngineBlenderError(
            "X_ASSET_IMPORT_FAILED",
            f"Asset '{asset_entry['path']}' sha256 mismatch against IR",
            src=src,
        )

    actions_before = set(bpy.data.actions)
    root_empty = bpy.data.objects.new(node["id"], None)
    target_col = scene.collection if scene is not None else bpy.context.scene.collection
    kept, meshes, _meta = import_asset_objects(asset_path, target_collection=target_col, src=src)
    actions_after = [a for a in bpy.data.actions if a not in actions_before]

    for imp_obj in kept:
        if imp_obj.parent is None:
            world_mat = imp_obj.matrix_world.copy()
            imp_obj.parent = root_empty
            imp_obj.matrix_parent_inverse.identity()
            imp_obj.matrix_basis = world_mat

    if imported_actions_out is not None:
        by_name: dict[str, Any] = {a.name: a for a in actions_after}
        for a in bpy.data.actions:
            by_name.setdefault(a.name, a)
        imported_actions_out[node["id"]] = {
            "root": root_empty,
            "meshes": meshes,
            "actions": by_name,
            "src": src,
        }

    return root_empty


def build_text_object(
    node: dict[str, Any],
    *,
    assets_by_id: dict[str, dict[str, Any]] | None = None,
    project_root: str | None = None,
    **_kwargs: Any,
):
    """Builds a 3D extruded FONT object for an IR `text` node (Section 25)."""
    import bpy

    geom = node["geometry"]
    src = node.get("src")
    curve = bpy.data.curves.new(name=f"{node['id']}_font", type="FONT")
    curve.body = str(geom["text"])
    curve.size = float(geom.get("size_m", 0.5))
    curve.extrude = float(geom.get("extrude_m", 0.02))
    align_val = str(geom.get("align", "center")).upper()
    if hasattr(curve, "align_x"):
        curve.align_x = align_val if align_val in ("LEFT", "CENTER", "RIGHT") else "CENTER"

    font_asset_id = geom.get("font_asset")
    if font_asset_id is not None:
        if not assets_by_id or font_asset_id not in assets_by_id:
            raise EngineBlenderError("X_ASSET_IMPORT_FAILED", f"Unknown font_asset '{font_asset_id}'", src=src)
        if not project_root:
            raise EngineBlenderError("X_ASSET_IMPORT_FAILED", "Missing project root for font import", src=src)
        asset_entry = assets_by_id[font_asset_id]
        font_path = resolve_sandboxed_asset_path(project_root, asset_entry["path"], src=src)
        if compute_sha256(font_path) != asset_entry["sha256"]:
            raise EngineBlenderError(
                "X_ASSET_IMPORT_FAILED",
                f"Font asset '{asset_entry['path']}' sha256 mismatch against IR",
                src=src,
            )
        curve.font = bpy.data.fonts.load(font_path, check_existing=True)

    return bpy.data.objects.new(node["id"], curve)


GEOMETRY_BUILDERS: dict[str, Callable[..., Any]] = {
    "group": build_group_object,
    "primitive": build_primitive_object,
    "asset": build_asset_object,
    "camera": build_camera_object,
    "text": build_text_object,
    "mesh_recipe": build_mesh_recipe
}
