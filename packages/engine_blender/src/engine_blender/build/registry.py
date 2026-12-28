"""Stage 2 registry mapping IR geometry kinds, features, and track channels to handlers."""

from __future__ import annotations

from typing import Any, Callable
import re

from .assets import compute_sha256, import_asset_objects, resolve_sandboxed_asset_path
from .blender_geometry import (
    build_five_layer_object,
    normalize_imported_asset_objects,
    resolve_uri_asset_path,
)
from .boolean_op import build_boolean_object
from .errors import EngineBlenderError
from .materials import create_material
from .primitives import create_primitive_mesh
from .mesh_recipe import build_mesh_recipe

SUPPORTED_FEATURES: tuple[str, ...] = (
    "material_pbr",
    "material_pbr2",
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
    "shape_keys",
    "text",
    "audio",
    "mesh_recipe",
    "decal",
    "boolean",
    "light_area",
)

SUPPORTED_GEOMETRY_KINDS: tuple[str, ...] = (
    "group",
    "primitive",
    "asset",
    "camera",
    "text",
    "mesh_recipe",
    "decal",
    "boolean",
    "extrude",
    "lathe",
    "mesh",
    "csg",
    "sdf",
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
    geom = node.get("geometry") or {}
    asset_uri = geom.get("src")
    asset_id = geom.get("asset_id")

    if asset_uri is not None:
        asset_path = resolve_uri_asset_path(project_root, str(asset_uri), src=src)
    else:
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

    geom = node.get("geometry") or {}
    normalize_imported_asset_objects(
        root_empty,
        meshes,
        fit_height=geom.get("fit_height"),
        pivot=geom.get("pivot"),
    )
    static_shape_keys = geom.get("shape_keys") or {}
    if static_shape_keys:
        for sk_name, sk_val in static_shape_keys.items():
            matched_sk = False
            for mesh_obj in meshes:
                sk_data = getattr(mesh_obj.data, "shape_keys", None)
                if sk_data is not None and sk_name in sk_data.key_blocks:
                    sk_data.key_blocks[sk_name].value = float(sk_val)
                    matched_sk = True
            if not matched_sk:
                raise EngineBlenderError(
                    "X_SHAPE_KEY_NOT_FOUND",
                    f"Shape key '{sk_name}' not found on imported asset '{node['id']}'",
                    src=src,
                )

    material_overrides = geom.get("material_overrides") or {}
    if material_overrides:
        for slot_name, mat_spec in material_overrides.items():
            new_mat = create_material(f"{node['id']}_{slot_name}_mat", mat_spec)
            matched_slot = False
            dedup_pat = re.compile(rf"^{re.escape(slot_name)}\.\d{{3}}$")
            for mesh_obj in meshes:
                for slot in getattr(mesh_obj, "material_slots", ()):
                    cur_mat = slot.material
                    cur_name = cur_mat.name if cur_mat is not None else slot.name
                    if cur_name == slot_name or (cur_name and dedup_pat.match(cur_name)):
                        slot.material = new_mat
                        matched_slot = True
            if not matched_slot:
                raise EngineBlenderError(
                    "X_MATERIAL_SLOT_NOT_FOUND",
                    f"Material slot '{slot_name}' not found on imported asset '{node['id']}'",
                    src=src,
                )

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


def _decal_quad_verts(w: float, h: float, facing: str, lift: float = 0.00005) -> list[tuple[float, float, float]]:
    hw = w / 2.0
    hh = h / 2.0
    if facing == "+z":
        return [(-hw, -hh, lift), (hw, -hh, lift), (hw, hh, lift), (-hw, hh, lift)]
    if facing == "-z":
        return [(-hw, hh, -lift), (hw, hh, -lift), (hw, -hh, -lift), (-hw, -hh, -lift)]
    if facing == "-y":
        return [(-hw, -lift, -hh), (hw, -lift, -hh), (hw, -lift, hh), (-hw, -lift, hh)]
    if facing == "+y":
        return [(hw, lift, -hh), (-hw, lift, -hh), (-hw, lift, hh), (hw, lift, hh)]
    if facing == "+x":
        return [(lift, -hw, -hh), (lift, hw, -hh), (lift, hw, hh), (lift, -hw, hh)]
    if facing == "-x":
        return [(-lift, hw, -hh), (-lift, -hw, -hh), (-lift, -hw, hh), (-lift, hw, hh)]
    raise EngineBlenderError("X_DECAL_FAILED", f"Unsupported decal facing '{facing}'")


def build_decal_object(
    node: dict[str, Any],
    *,
    assets_by_id: dict[str, dict[str, Any]] | None = None,
    project_root: str | None = None,
    **_kwargs: Any,
):
    """Builds a UV-mapped decal plane with image texture and alpha (Section 29.3)."""
    import bmesh
    import bpy
    from .materials import ensure_node_tree

    geom = node["geometry"]
    src = node.get("src")
    asset_id = geom.get("asset_id")
    if not assets_by_id or asset_id not in assets_by_id:
        raise EngineBlenderError("X_DECAL_FAILED", f"Unknown decal asset_id '{asset_id}'", src=src)
    if not project_root:
        raise EngineBlenderError("X_DECAL_FAILED", "Missing project root for decal image", src=src)

    asset_entry = assets_by_id[asset_id]
    try:
        image_path = resolve_sandboxed_asset_path(project_root, asset_entry["path"], src=src)
        if compute_sha256(image_path) != asset_entry["sha256"]:
            raise EngineBlenderError(
                "X_DECAL_FAILED",
                f"Decal asset '{asset_entry['path']}' sha256 mismatch against IR",
                src=src,
            )
    except EngineBlenderError as exc:
        if exc.code == "X_DECAL_FAILED":
            raise
        raise EngineBlenderError("X_DECAL_FAILED", exc.message, src=src) from exc

    try:
        img = bpy.data.images.load(image_path, check_existing=True)
        if getattr(img, "size", (0, 0))[0] <= 0 or getattr(img, "size", (0, 0))[1] <= 0:
            raise ValueError("loaded image has zero dimensions")
    except Exception as exc:
        raise EngineBlenderError("X_DECAL_FAILED", f"Failed to load decal image '{asset_entry['path']}': {exc}", src=src) from exc

    size = geom["size"]
    verts_co = _decal_quad_verts(float(size[0]), float(size[1]), str(geom.get("facing", "+z")))

    mesh = bpy.data.meshes.new(f"{node['id']}_decal_mesh")
    bm = bmesh.new()
    try:
        bverts = [bm.verts.new(co) for co in verts_co]
        face = bm.faces.new(bverts)
        uv_layer = bm.loops.layers.uv.new("UVMap")
        uv_coords = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))
        for loop, uv in zip(face.loops, uv_coords):
            loop[uv_layer].uv = uv
        bm.to_mesh(mesh)
        mesh.update()
    finally:
        bm.free()

    mat = bpy.data.materials.new(name=f"{node['id']}_decal_mat")
    if hasattr(mat, "blend_method"):
        mat.blend_method = "BLEND"
    nt = ensure_node_tree(mat)
    if nt is not None:
        bsdf = nt.nodes.get("Principled BSDF")
        if bsdf is None:
            for nd in nt.nodes:
                if nd.type == "BSDF_PRINCIPLED":
                    bsdf = nd
                    break
        if bsdf is None:
            bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")

        tex_node = nt.nodes.new("ShaderNodeTexImage")
        tex_node.image = img
        if hasattr(tex_node, "extension"):
            tex_node.extension = "CLIP"

        bsdf.inputs["Roughness"].default_value = float(geom.get("roughness", 0.5))
        nt.links.new(tex_node.outputs["Color"], bsdf.inputs["Base Color"])
        if "Alpha" in bsdf.inputs and "Alpha" in tex_node.outputs:
            nt.links.new(tex_node.outputs["Alpha"], bsdf.inputs["Alpha"])

        em_strength = float(geom.get("emission_strength", 0.0))
        if em_strength > 0.0:
            if "Emission Color" in bsdf.inputs:
                nt.links.new(tex_node.outputs["Color"], bsdf.inputs["Emission Color"])
            if "Emission Strength" in bsdf.inputs:
                bsdf.inputs["Emission Strength"].default_value = em_strength

    mesh.materials.append(mat)
    return bpy.data.objects.new(node["id"], mesh)


GEOMETRY_BUILDERS: dict[str, Callable[..., Any]] = {
    "group": build_group_object,
    "primitive": build_primitive_object,
    "asset": build_asset_object,
    "camera": build_camera_object,
    "text": build_text_object,
    "mesh_recipe": build_mesh_recipe,
    "decal": build_decal_object,
    "boolean": build_boolean_object,
    "extrude": build_five_layer_object,
    "lathe": build_five_layer_object,
    "mesh": build_five_layer_object,
    "csg": build_five_layer_object,
    "sdf": build_five_layer_object,
}
