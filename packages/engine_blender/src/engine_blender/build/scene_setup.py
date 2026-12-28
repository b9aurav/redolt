"""Headless Blender scene construction from `scene_ir.json`."""

from __future__ import annotations

from pathlib import Path
import random
from typing import Any

from ..compat import apply_color_management, setup_compositor_glare
from ..greybox import apply_greybox_materials, build_greybox_environment, build_greybox_lights
from .assets import compute_sha256, resolve_sandboxed_asset_path
from .blender_geometry import configure_camera_parity
from .errors import EngineBlenderError
from .materials import create_material, ensure_node_tree
from .mesh_recipe import build_mesh_recipe, ensure_engine_geometry_on_path
from .primitives import ir_frame_to_blender
from .registry import (
    GEOMETRY_BUILDERS,
    SUPPORTED_CHANNELS,
    SUPPORTED_FEATURES,
    SUPPORTED_GEOMETRY_KINDS,
    build_asset_object,
)
from .tracks import apply_track


def validate_ir_envelope(ir: dict[str, Any]) -> None:
    """Validates IR version major, supported features, geometry kinds, and track channels."""
    if not isinstance(ir, dict):
        raise EngineBlenderError("X_BUILD_FAILED", "IR root must be a JSON object")

    try:
        major = int(str(ir.get("ir_version", "0.0.0")).split(".")[0])
    except (ValueError, IndexError) as exc:
        raise EngineBlenderError("X_IR_VERSION", f"Invalid ir_version: {ir.get('ir_version')!r}") from exc
    if major != 0:
        raise EngineBlenderError("X_IR_VERSION", f"Unsupported IR major version: {major}")

    allowed_features = set(SUPPORTED_FEATURES) | {"mesh_recipe"}
    allowed_kinds = set(SUPPORTED_GEOMETRY_KINDS) | {"mesh_recipe"}

    features = ir.get("features", [])
    if not isinstance(features, list):
        raise EngineBlenderError("X_BUILD_FAILED", "IR 'features' field must be a list")
    for feat in features:
        if feat not in allowed_features:
            raise EngineBlenderError("X_IR_FEATURE", f"Unsupported IR feature: {feat!r}")

    for obj in ir.get("objects", []):
        kind = (obj.get("geometry") or {}).get("kind")
        if kind not in allowed_kinds:
            raise EngineBlenderError("X_UNKNOWN_KIND", f"Unknown geometry kind: {kind}", src=obj.get("src"))

    for trk in ir.get("tracks", []):
        ch = (trk.get("target") or {}).get("channel")
        if isinstance(ch, str) and ch.startswith("shape_key."):
            if "shape_keys" not in allowed_features:
                raise EngineBlenderError("X_UNKNOWN_CHANNEL", f"Unsupported channel: {ch}", src=trk.get("src"))
        elif ch not in SUPPORTED_CHANNELS:
            raise EngineBlenderError("X_UNKNOWN_CHANNEL", f"Unknown channel: {ch}", src=trk.get("src"))


def clear_default_scene(scene: Any) -> None:
    """Removes default factory-startup objects, timeline markers, and orphaned data blocks via `bpy.data`."""
    import bpy

    if hasattr(scene, "compositing_node_group") and scene.compositing_node_group is not None:
        old_group = scene.compositing_node_group
        scene.compositing_node_group = None
        if old_group.users == 0:
            bpy.data.node_groups.remove(old_group)

    if hasattr(scene, "timeline_markers"):
        for marker in list(scene.timeline_markers):
            scene.timeline_markers.remove(marker)

    for obj in list(scene.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    for collection in (
        bpy.data.meshes,
        bpy.data.cameras,
        bpy.data.lights,
        bpy.data.materials,
        bpy.data.images,
    ):
        for block in list(collection):
            if block.users == 0:
                collection.remove(block)


def configure_scene_basics(scene: Any, ir: dict[str, Any]) -> None:
    """Configures units, fps, frame range, and deterministic seed."""
    seed = int(ir.get("seed", 0))
    random.seed(seed)
    if hasattr(scene, "cycles") and hasattr(scene.cycles, "seed"):
        scene.cycles.seed = seed

    scene.unit_settings.system = "METRIC"
    scene.unit_settings.scale_length = 1.0

    video = ir["video"]
    scene.render.fps = int(video["fps"])
    scene.render.fps_base = 1.0
    scene.render.resolution_x = int(video["width"])
    scene.render.resolution_y = int(video["height"])
    scene.render.resolution_percentage = 100

    out = ir["output"]
    scene.frame_start = ir_frame_to_blender(int(out["frame_start"]))
    scene.frame_end = ir_frame_to_blender(int(out["frame_end"]))


def _order_nodes_parents_first(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Returns nodes ordered so every parent precedes its children while preserving list order."""
    by_id = {n["id"]: n for n in nodes}
    ordered: list[dict[str, Any]] = []
    visited: set[str] = set()

    def visit(node: dict[str, Any]) -> None:
        nid = node["id"]
        if nid in visited:
            return
        parent_id = node.get("parent")
        if parent_id and parent_id in by_id:
            visit(by_id[parent_id])
        visited.add(nid)
        ordered.append(node)

    for n in nodes:
        visit(n)
    return ordered


def _init_recipe_disk_cache(project_root: str | None) -> Any:
    if not project_root:
        return None
    ensure_engine_geometry_on_path()
    try:
        from engine_geometry import MeshCache
    except ImportError:
        return None
    return MeshCache(Path(project_root) / ".engine_cache" / "meshes")


def build_objects(
    scene: Any,
    nodes: list[dict[str, Any]],
    assets_by_id: dict[str, dict[str, Any]] | None = None,
    project_root: str | None = None,
    imported_assets_out: dict[str, dict[str, Any]] | None = None,
    greybox: bool = False,
) -> dict[str, Any]:
    """Creates all IR object nodes in parent-first order with transforms, shading, and materials."""
    created: dict[str, Any] = {}
    recipe_mesh_cache: dict[str, Any] = {}
    recipe_disk_cache: Any = None
    disk_cache_initialized = False

    for node in _order_nodes_parents_first(nodes):
        kind = node["geometry"]["kind"]
        if kind == "asset":
            obj = build_asset_object(
                node,
                assets_by_id=assets_by_id,
                project_root=project_root,
                scene=scene,
                imported_actions_out=imported_assets_out,
            )
        elif kind == "mesh_recipe":
            if not disk_cache_initialized:
                recipe_disk_cache = _init_recipe_disk_cache(project_root)
                disk_cache_initialized = True
            obj = build_mesh_recipe(
                node,
                mesh_cache=recipe_mesh_cache,
                disk_cache=recipe_disk_cache,
            )
        else:
            builder = GEOMETRY_BUILDERS.get(kind)
            if builder is None:
                raise EngineBlenderError("X_UNKNOWN_KIND", f"Unknown geometry kind: {kind}", src=node.get("src"))
            obj = builder(node, assets_by_id=assets_by_id, project_root=project_root, scene=scene)
        scene.collection.objects.link(obj)

        parent_id = node.get("parent")
        if parent_id is not None:
            if parent_id not in created:
                raise EngineBlenderError(
                    "X_BUILD_FAILED",
                    f"Parent '{parent_id}' not found for '{node['id']}'",
                    src=node.get("src"),
                )
            obj.parent = created[parent_id]

        tf = node["transform"]
        obj.location = tuple(float(v) for v in tf["location"])
        obj.rotation_mode = tf.get("rotation_order", "XYZ")
        obj.rotation_euler = tuple(float(v) for v in tf["rotation_euler"])
        obj.scale = tuple(float(v) for v in tf["scale"])

        shading = node.get("shading")
        if isinstance(shading, dict) and shading.get("smooth") and obj.data is not None and hasattr(obj.data, "polygons"):
            for poly in obj.data.polygons:
                poly.use_smooth = True

        mat_spec = node.get("material")
        if mat_spec is not None and obj.data is not None and hasattr(obj.data, "materials"):
            mat = create_material(f"{node['id']}_mat", mat_spec)
            if kind in ("mesh_recipe", "boolean") and not greybox:
                # Preserve per-object materials when multiple objects share a cached mesh datablock
                if len(obj.data.materials) == 0:
                    obj.data.materials.append(mat)
                if hasattr(obj, "material_slots") and len(obj.material_slots) > 0:
                    obj.material_slots[0].link = "OBJECT"
                    obj.material_slots[0].material = mat
                else:
                    obj.data.materials.clear()
                    obj.data.materials.append(mat)
            else:
                obj.data.materials.clear()
                obj.data.materials.append(mat)

        created[node["id"]] = obj
    return created


def build_audio(
    scene: Any,
    audio_entries: list[dict[str, Any]] | None,
    assets_by_id: dict[str, dict[str, Any]] | None = None,
    project_root: str | None = None,
) -> list[Any]:
    """Places audio strips into Blender's Video Sequence Editor for built-in MP4 muxing (Section 25)."""
    if not audio_entries:
        return []

    if scene.sequence_editor is None:
        scene.sequence_editor_create()
    se = scene.sequence_editor
    strips_coll = getattr(se, "strips", None)
    if strips_coll is None:
        strips_coll = getattr(se, "sequences", None)
    if strips_coll is None:
        raise EngineBlenderError("X_BUILD_FAILED", "Blender sequence_editor has no strips/sequences collection")

    created: list[Any] = []
    for idx, entry in enumerate(audio_entries):
        asset_id = entry.get("asset_id")
        if not assets_by_id or asset_id not in assets_by_id:
            raise EngineBlenderError("X_ASSET_IMPORT_FAILED", f"Unknown audio asset_id '{asset_id}'")
        if not project_root:
            raise EngineBlenderError("X_ASSET_IMPORT_FAILED", "Missing project root for audio import")
        asset_entry = assets_by_id[asset_id]
        audio_path = resolve_sandboxed_asset_path(project_root, asset_entry["path"])
        if compute_sha256(audio_path) != asset_entry["sha256"]:
            raise EngineBlenderError(
                "X_ASSET_IMPORT_FAILED",
                f"Audio asset '{asset_entry['path']}' sha256 mismatch against IR",
            )
        start_b = ir_frame_to_blender(int(entry.get("start_frame", 0)))
        strip = strips_coll.new_sound(
            name=f"audio_{idx}_{asset_id}",
            filepath=audio_path,
            channel=idx + 1,
            frame_start=start_b,
        )
        strip.volume = float(entry.get("volume", 1.0))
        created.append(strip)

    if hasattr(scene.render, "ffmpeg") and hasattr(scene.render.ffmpeg, "audio_codec"):
        scene.render.ffmpeg.audio_codec = "AAC"
    return created


def apply_clips(
    scene: Any,
    clips: list[dict[str, Any]] | None,
    objects_by_id: dict[str, Any],
    imported_assets_by_id: dict[str, dict[str, Any]],
) -> None:
    """Places NLA strips for IR `clips[]` at exact IR frames without timing math (Section 24.1)."""
    if not clips:
        return
    import bpy

    for clip_entry in clips:
        target_id = clip_entry["target"]
        clip_name = clip_entry["clip"]
        src = clip_entry.get("src")
        if target_id not in objects_by_id:
            raise EngineBlenderError("X_BUILD_FAILED", f"Clip target '{target_id}' not found", src=src)

        asset_info = imported_assets_by_id.get(target_id)
        available_actions = asset_info["actions"] if asset_info is not None else {a.name: a for a in bpy.data.actions}
        action = available_actions.get(clip_name)
        if action is None:
            raise EngineBlenderError(
                "X_CLIP_NOT_FOUND",
                f"Animation clip '{clip_name}' not found on asset node '{target_id}'",
                src=src,
            )

        target_obj = objects_by_id[target_id]
        anim_target = target_obj
        if asset_info is not None and asset_info.get("meshes"):
            # Attach clip NLA strips to first imported mesh if present, else root Empty
            anim_target = asset_info["meshes"][0]

        if anim_target.animation_data is None:
            anim_target.animation_data_create()
        ad = anim_target.animation_data

        nla_track = ad.nla_tracks.new(prev=None)
        nla_track.name = f"clip_{clip_entry.get('id', clip_name)}"

        start_b = ir_frame_to_blender(int(clip_entry["start_frame"]))
        end_b = ir_frame_to_blender(int(clip_entry["end_frame"]))
        dur_frames = max(1, int(clip_entry["duration_frames"]))
        repeat_count = max(1, int(clip_entry["repeat"]))

        strip = nla_track.strips.new(name=clip_name, start=start_b, action=action)
        strip.repeat = float(repeat_count)
        strip.scale = float(dur_frames) / max(1.0, float(action.frame_range[1] - action.frame_range[0]))
        if end_b > start_b:
            strip.frame_end = float(end_b)
        if hasattr(strip, "extrapolation"):
            strip.extrapolation = "HOLD_FORWARD"


def configure_camera_nodes(
    scene: Any,
    nodes: list[dict[str, Any]],
    objects_by_id: dict[str, Any],
    cuts: list[dict[str, Any]] | None,
) -> Any:
    """Configures `Track To` constraints, Depth of Field, and timeline camera cut markers (Section 23)."""
    camera_objs: dict[str, Any] = {}
    for node in nodes:
        geom = node["geometry"]
        if geom["kind"] != "camera":
            continue
        nid = node["id"]
        cam_obj = objects_by_id[nid]
        camera_objs[nid] = cam_obj
        if cam_obj.data is not None and scene is not None:
            configure_camera_parity(
                cam_obj.data,
                float(geom["lens_mm"]),
                float(geom["sensor_width_mm"]),
                int(scene.render.resolution_x),
                int(scene.render.resolution_y),
            )

        track_to_id = node.get("track_to")
        if track_to_id is not None:
            if track_to_id not in objects_by_id:
                raise EngineBlenderError(
                    "X_BUILD_FAILED",
                    f"Camera '{nid}' references unknown track_to target '{track_to_id}'",
                    src=node.get("src"),
                )
            con = cam_obj.constraints.new(type="TRACK_TO")
            con.target = objects_by_id[track_to_id]
            con.track_axis = "TRACK_NEGATIVE_Z"
            con.up_axis = "UP_Y"

        dof_spec = geom.get("dof")
        if isinstance(dof_spec, dict) and cam_obj.data is not None and hasattr(cam_obj.data, "dof"):
            focus_id = dof_spec.get("focus_on")
            if focus_id not in objects_by_id:
                raise EngineBlenderError(
                    "X_BUILD_FAILED",
                    f"Camera '{nid}' dof.focus_on references unknown object '{focus_id}'",
                    src=node.get("src"),
                )
            cam_obj.data.dof.use_dof = True
            cam_obj.data.dof.focus_object = objects_by_id[focus_id]
            cam_obj.data.dof.aperture_fstop = float(dof_spec.get("fstop", 2.8))

    if not camera_objs:
        return None

    first_cam = next(iter(camera_objs.values()))
    if cuts:
        first_cut_cam = cuts[0]["camera"]
        if first_cut_cam not in camera_objs:
            raise EngineBlenderError("X_BUILD_FAILED", f"Cut references unknown camera '{first_cut_cam}'")
        scene.camera = camera_objs[first_cut_cam]
        for idx, cut in enumerate(cuts):
            cam_id = cut["camera"]
            if cam_id not in camera_objs:
                raise EngineBlenderError("X_BUILD_FAILED", f"Cut references unknown camera '{cam_id}'")
            b_frame = ir_frame_to_blender(int(cut["frame"]))
            marker = scene.timeline_markers.new(name=f"cut_{idx}_{cam_id}", frame=b_frame)
            marker.camera = camera_objs[cam_id]
    else:
        scene.camera = first_cam

    return scene.camera


def build_pivot_empties(scene: Any, nodes: list[dict[str, Any]], objects_by_id: dict[str, Any]) -> dict[str, Any]:
    """Creates `<id>.pivot` Empties for nodes with non-null local pivots (Section 8.1)."""
    import bpy

    pivot_empties: dict[str, Any] = {}
    for node in nodes:
        piv = node.get("pivot")
        if piv is None:
            continue
        nid = node["id"]
        obj = objects_by_id[nid]
        px, py, pz = float(piv[0]), float(piv[1]), float(piv[2])

        pivot_obj = bpy.data.objects.new(f"{nid}.pivot", None)
        scene.collection.objects.link(pivot_obj)
        pivot_obj.parent = obj.parent
        pivot_obj.location = (obj.location[0] + px, obj.location[1] + py, obj.location[2] + pz)
        pivot_obj.rotation_mode = obj.rotation_mode

        obj.parent = pivot_obj
        obj.location = (-px, -py, -pz)
        pivot_empties[nid] = pivot_obj
    return pivot_empties


def build_camera(scene: Any, cam_spec: dict[str, Any]) -> Any:
    """Creates the static scene camera oriented toward `look_at` (IR 0.1 compatibility)."""
    import bpy
    import mathutils

    cam_data = bpy.data.cameras.new("engine_camera")
    configure_camera_parity(
        cam_data,
        float(cam_spec["lens_mm"]),
        float(cam_spec["sensor_width_mm"]),
        int(scene.render.resolution_x),
        int(scene.render.resolution_y),
    )
    if cam_spec.get("clip_start_m") is not None:
        cam_data.clip_start = float(cam_spec["clip_start_m"])
    if cam_spec.get("clip_end_m") is not None:
        cam_data.clip_end = float(cam_spec["clip_end_m"])

    cam_obj = bpy.data.objects.new("engine_camera", cam_data)
    scene.collection.objects.link(cam_obj)

    loc = mathutils.Vector(tuple(float(v) for v in cam_spec["location"]))
    target = mathutils.Vector(tuple(float(v) for v in cam_spec["look_at"]))
    direction = target - loc

    cam_obj.location = loc
    cam_obj.rotation_mode = "XYZ"
    if direction.length > 1e-8:
        cam_obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler("XYZ")

    scene.camera = cam_obj
    return cam_obj


def build_lights(scene: Any, lights: list[dict[str, Any]]) -> list[Any]:
    """Creates all IR lights in the scene."""
    import bpy

    created: list[Any] = []
    for idx, spec in enumerate(lights):
        name = f"engine_light_{idx}_{spec.get('preset', 'light')}"
        light_data = bpy.data.lights.new(name=name, type=spec["type"])
        light_data.color = tuple(float(c) for c in spec["color"])
        light_data.energy = float(spec["energy"])
        if spec.get("shape") is not None and hasattr(light_data, "shape"):
            light_data.shape = str(spec["shape"])
        if spec.get("size_m") is not None and hasattr(light_data, "size"):
            light_data.size = float(spec["size_m"])
        if spec.get("size_y_m") is not None and hasattr(light_data, "size_y"):
            light_data.size_y = float(spec["size_y_m"])

        light_obj = bpy.data.objects.new(name, light_data)
        if spec.get("location") is not None:
            light_obj.location = tuple(float(v) for v in spec["location"])
        light_obj.rotation_mode = "XYZ"
        light_obj.rotation_euler = tuple(float(v) for v in spec["rotation_euler"])
        scene.collection.objects.link(light_obj)
        created.append(light_obj)
    return created


def build_environment(
    scene: Any,
    env_spec: dict[str, Any],
    assets_by_id: dict[str, dict[str, Any]] | None = None,
    project_root: str | None = None,
) -> None:
    """Configures world sky (`color`, `nishita`, or `hdri`) and optional floor plane at `z = 0`."""
    import bpy

    world = scene.world
    if world is None:
        world = bpy.data.worlds.new("engine_world")
        scene.world = world

    nt = ensure_node_tree(world)
    if nt is not None:
        bg_node = nt.nodes.get("Background")
        if bg_node is None:
            for node in nt.nodes:
                if node.type == "BACKGROUND":
                    bg_node = node
                    break

        sky_spec = env_spec.get("sky")
        if bg_node is not None:
            if not isinstance(sky_spec, dict):
                bg_rgba = tuple(float(c) for c in env_spec["background"])
                bg_node.inputs["Color"].default_value = bg_rgba
                if "Strength" in bg_node.inputs:
                    bg_node.inputs["Strength"].default_value = 1.0
            else:
                sky_type = sky_spec.get("type")
                if sky_type == "color":
                    sky_rgba = tuple(float(c) for c in sky_spec["color"])
                    bg_node.inputs["Color"].default_value = sky_rgba
                    if "Strength" in bg_node.inputs:
                        bg_node.inputs["Strength"].default_value = 1.0
                elif sky_type == "nishita":
                    sky_node = nt.nodes.new("ShaderNodeTexSky")
                    if hasattr(sky_node, "sky_type"):
                        sky_enum = [e.identifier for e in sky_node.bl_rna.properties["sky_type"].enum_items]
                        if "NISHITA" in sky_enum:
                            sky_node.sky_type = "NISHITA"
                        elif sky_enum:
                            sky_node.sky_type = sky_enum[0]
                    if hasattr(sky_node, "sun_elevation"):
                        sky_node.sun_elevation = float(sky_spec.get("sun_elevation_rad", 0.523599))
                    if hasattr(sky_node, "sun_rotation"):
                        sky_node.sun_rotation = float(sky_spec.get("sun_rotation_rad", 0.0))
                    if hasattr(sky_node, "air_density"):
                        sky_node.air_density = float(sky_spec.get("air", 1.0))
                    if hasattr(sky_node, "dust_density"):
                        sky_node.dust_density = float(sky_spec.get("dust", 1.0))
                    if "Strength" in bg_node.inputs:
                        bg_node.inputs["Strength"].default_value = 1.0
                    nt.links.new(sky_node.outputs["Color"], bg_node.inputs["Color"])
                elif sky_type == "hdri":
                    asset_id = sky_spec.get("asset_id")
                    if not assets_by_id or asset_id not in assets_by_id:
                        raise EngineBlenderError("X_ASSET_IMPORT_FAILED", f"Unknown HDRI asset_id '{asset_id}'")
                    if not project_root:
                        raise EngineBlenderError("X_ASSET_IMPORT_FAILED", "Missing project root for HDRI import")
                    asset_entry = assets_by_id[asset_id]
                    hdri_path = resolve_sandboxed_asset_path(project_root, asset_entry["path"])
                    if compute_sha256(hdri_path) != asset_entry["sha256"]:
                        raise EngineBlenderError(
                            "X_ASSET_IMPORT_FAILED",
                            f"HDRI asset '{asset_entry['path']}' sha256 mismatch against IR",
                        )
                    img = bpy.data.images.load(hdri_path, check_existing=True)
                    tex_coord = nt.nodes.new("ShaderNodeTexCoord")
                    mapping = nt.nodes.new("ShaderNodeMapping")
                    mapping.inputs["Rotation"].default_value = (0.0, 0.0, float(sky_spec.get("rotation_rad", 0.0)))
                    env_tex = nt.nodes.new("ShaderNodeTexEnvironment")
                    env_tex.image = img
                    if "Strength" in bg_node.inputs:
                        bg_node.inputs["Strength"].default_value = float(sky_spec.get("strength", 1.0))
                    nt.links.new(tex_coord.outputs["Generated"], mapping.inputs["Vector"])
                    nt.links.new(mapping.outputs["Vector"], env_tex.inputs["Vector"])
                    nt.links.new(env_tex.outputs["Color"], bg_node.inputs["Color"])

    floor_spec = env_spec.get("floor")
    if floor_spec is not None:
        import bmesh

        half = float(floor_spec["size"]) / 2.0
        bm = bmesh.new()
        try:
            v0 = bm.verts.new((-half, -half, 0.0))
            v1 = bm.verts.new((half, -half, 0.0))
            v2 = bm.verts.new((half, half, 0.0))
            v3 = bm.verts.new((-half, half, 0.0))
            bm.faces.new((v0, v1, v2, v3))
            floor_mesh = bpy.data.meshes.new("engine_floor_mesh")
            bm.to_mesh(floor_mesh)
            floor_mesh.update()
        finally:
            bm.free()
        floor_obj = bpy.data.objects.new("engine_floor", floor_mesh)
        floor_mat = create_material(
            "engine_floor_mat",
            {
                "color": floor_spec["color"],
                "roughness": floor_spec.get("roughness", 0.82),
                "metallic": floor_spec.get("metallic", 0.0),
                "specular_ior_level": floor_spec.get("specular_ior_level", 0.25),
            },
        )
        floor_obj.data.materials.append(floor_mat)
        scene.collection.objects.link(floor_obj)


def _collect_own_meshes(obj: Any, ir_object_set: set[Any]) -> list[Any]:
    """Collects mesh objects belonging to `obj` (itself or asset descendants), stopping at other IR nodes."""
    if obj.type == "MESH":
        return [obj]
    meshes: list[Any] = []
    stack = list(obj.children)
    while stack:
        cur = stack.pop(0)
        if cur in ir_object_set:
            continue
        if cur.type == "MESH":
            meshes.append(cur)
        stack.extend(cur.children)
    return meshes


def build_deforms(scene: Any, nodes: list[dict[str, Any]], objects_by_id: dict[str, Any]) -> dict[str, Any]:
    """Configures modifiers in strict order: pre-subdivision -> SimpleDeform BEND -> Bevel (Section 8.2)."""
    import bpy

    ir_object_set = set(objects_by_id.values())
    bend_origins: dict[str, Any] = {}
    for node in nodes:
        nid = node["id"]
        obj = objects_by_id[nid]
        pre = node.get("pre_subdivide")
        bend = (node.get("deform") or {}).get("bend")
        shading = node.get("shading") or {}
        bevel = shading.get("bevel") if isinstance(shading, dict) else None

        if pre is None and bend is None and bevel is None:
            continue

        target_meshes = _collect_own_meshes(obj, ir_object_set)
        if pre is not None:
            for mesh_obj in target_meshes:
                sub = mesh_obj.modifiers.new("engine_pre_subdivide", "SUBSURF")
                sub.subdivision_type = pre.get("mode", "SIMPLE")
                levels = int(pre["levels"])
                sub.levels = levels
                sub.render_levels = levels

        if bend is not None:
            piv = bend["pivot"]
            origin_obj = bpy.data.objects.new(f"{nid}.bend_origin", None)
            scene.collection.objects.link(origin_obj)
            origin_obj.parent = obj
            origin_obj.location = (float(piv[0]), float(piv[1]), float(piv[2]))

            for mesh_obj in target_meshes:
                mod = mesh_obj.modifiers.new("engine_bend", "SIMPLE_DEFORM")
                mod.deform_method = "BEND"
                mod.deform_axis = bend["axis"]
                mod.origin = origin_obj
                mod.angle = float(bend.get("angle", 0.0))
                if bend.get("limit") is not None:
                    lim = bend["limit"]
                    mod.limits = (float(lim[0]), float(lim[1]))
            bend_origins[nid] = origin_obj

        if bevel is not None:
            for mesh_obj in target_meshes:
                bev = mesh_obj.modifiers.new("engine_bevel", "BEVEL")
                bev.width = float(bevel.get("width_m", 0.005))
                bev.segments = int(bevel.get("segments", 2))
                bev.limit_method = "ANGLE"
                bev.angle_limit = float(bevel.get("angle_limit_rad", 0.523599))
                bev.use_clamp_overlap = bool(bevel.get("clamp_overlap", True))

    return bend_origins


def build_scene_from_ir(
    ir: dict[str, Any],
    scene: Any = None,
    project_root: str | None = None,
    greybox: bool = False,
) -> dict[str, Any]:
    """Validates envelope and builds the entire Blender scene from `ir`."""
    import bpy

    validate_ir_envelope(ir)
    target_scene = scene if scene is not None else bpy.context.scene

    clear_default_scene(target_scene)
    configure_scene_basics(target_scene, ir)
    assets_by_id = {a["id"]: a for a in ir.get("assets", [])}
    imported_assets_by_id: dict[str, dict[str, Any]] = {}
    objects_by_id = build_objects(
        target_scene,
        ir.get("objects", []),
        assets_by_id=assets_by_id,
        project_root=project_root,
        imported_assets_out=imported_assets_by_id,
        greybox=greybox,
    )
    pivot_empties = build_pivot_empties(target_scene, ir.get("objects", []), objects_by_id)
    bend_origins = build_deforms(target_scene, ir.get("objects", []), objects_by_id)

    has_camera_nodes = any((n.get("geometry") or {}).get("kind") == "camera" for n in ir.get("objects", []))
    if has_camera_nodes:
        camera_obj = configure_camera_nodes(target_scene, ir.get("objects", []), objects_by_id, ir.get("cuts"))
    elif ir.get("camera") is not None:
        camera_obj = build_camera(target_scene, ir["camera"])
    else:
        raise EngineBlenderError("X_BUILD_FAILED", "IR specifies neither camera nodes nor static camera")

    ir_object_set = set(objects_by_id.values())
    compositor_group = None
    if greybox:
        apply_greybox_materials(objects_by_id, ir_object_set)
        light_objs = build_greybox_lights(target_scene)
        build_greybox_environment(target_scene, ir["environment"])
    else:
        light_objs = build_lights(target_scene, ir.get("lights", []))
        build_environment(
            target_scene,
            ir["environment"],
            assets_by_id=assets_by_id,
            project_root=project_root,
        )
        apply_color_management(target_scene, ir.get("output", {}).get("color_management"))
        post_spec = ir.get("post") or {}
        if isinstance(post_spec, dict) and post_spec.get("glare") is not None:
            compositor_group = setup_compositor_glare(target_scene, post_spec["glare"])

    apply_clips(target_scene, ir.get("clips"), objects_by_id, imported_assets_by_id)
    build_audio(target_scene, ir.get("audio"), assets_by_id=assets_by_id, project_root=project_root)

    for trk in ir.get("tracks", []):
        target = trk["target"]
        obj_id = target["object"]
        channel = target["channel"]
        if obj_id not in objects_by_id:
            raise EngineBlenderError(
                "X_BUILD_FAILED",
                f"Track '{trk.get('id')}' targets unknown object '{obj_id}'",
                src=trk.get("src"),
            )
        if obj_id in pivot_empties and (channel.startswith("location.") or channel.startswith("scale.")):
            raise EngineBlenderError(
                "X_BUILD_FAILED",
                f"Pivoted node '{obj_id}' cannot receive '{channel}' track",
                src=trk.get("src"),
            )
        if greybox and channel.startswith("material.color."):
            continue
        target_obj = pivot_empties[obj_id] if (obj_id in pivot_empties and channel.startswith("rotation_euler.")) else objects_by_id[obj_id]
        apply_track(target_obj, trk, ir_object_set=ir_object_set)

    target_scene.frame_set(target_scene.frame_start)
    return {
        "scene": target_scene,
        "objects": objects_by_id,
        "pivots": pivot_empties,
        "bend_origins": bend_origins,
        "camera": camera_obj,
        "lights": light_objs,
        "compositor_group": compositor_group,
    }
