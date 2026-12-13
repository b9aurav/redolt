"""Blender 5.x compatibility helpers and version/feature guards (Section 20.2)."""

from __future__ import annotations

from typing import Any

from .build.errors import EngineBlenderError

MIN_BLENDER_VERSION: tuple[int, int, int] = (5, 0, 0)


def check_blender_version(version: tuple[int, ...]) -> None:
    """Enforces minimum Blender 5.0.0 requirement (`X_BLENDER_VERSION`)."""
    found = tuple(int(x) for x in version[:3])
    if found < MIN_BLENDER_VERSION:
        found_str = ".".join(str(x) for x in found)
        req_str = ".".join(str(x) for x in MIN_BLENDER_VERSION)
        raise EngineBlenderError(
            "X_BLENDER_VERSION",
            f"Blender {req_str}+ is required, found {found_str}",
        )


def set_eevee_samples(scene: Any, samples: int) -> None:
    """Sets EEVEE render samples across Blender 5.x releases via feature checks."""
    eevee = getattr(scene, "eevee", None)
    if eevee is None:
        return
    if hasattr(eevee, "taa_render_samples"):
        eevee.taa_render_samples = int(samples)
    elif hasattr(eevee, "samples"):
        eevee.samples = int(samples)


def configure_image_settings_format(img: Any, media_type: str, file_format: str) -> None:
    """Configures RenderSettings.image_settings using Blender 5.x media_type feature guards."""
    if hasattr(img, "media_type"):
        media_enum = [e.identifier for e in img.bl_rna.properties["media_type"].enum_items]
        if media_type not in media_enum:
            raise EngineBlenderError(
                "X_ENCODER_UNAVAILABLE",
                f"Blender build does not support {media_type} media_type",
            )
        img.media_type = media_type

    format_enum = [e.identifier for e in img.bl_rna.properties["file_format"].enum_items]
    if file_format not in format_enum:
        if file_format == "FFMPEG":
            raise EngineBlenderError("X_ENCODER_UNAVAILABLE", "Built-in FFMPEG encoder is unavailable")
        raise EngineBlenderError("X_BUILD_FAILED", f"Unsupported image file_format: {file_format}")
    img.file_format = file_format


def count_mesh_triangles(mesh_data: Any) -> int:
    """Returns exact triangulated triangle count of a Blender Mesh."""
    if hasattr(mesh_data, "calc_loop_triangles") and hasattr(mesh_data, "loop_triangles"):
        mesh_data.calc_loop_triangles()
        return len(mesh_data.loop_triangles)
    return sum(max(0, len(poly.vertices) - 2) for poly in getattr(mesh_data, "polygons", ()))


def apply_color_management(scene: Any, cm_spec: dict[str, Any] | None) -> None:
    """Configures scene view_settings (`AgX`, look, exposure) when specified in IR."""
    if cm_spec is None:
        return
    vs = getattr(scene, "view_settings", None)
    if vs is None:
        return

    # view_transform and look are dynamic OCIO enums in Blender; assign directly to validate at runtime
    vt_target = str(cm_spec.get("view_transform", "AgX"))
    try:
        vs.view_transform = vt_target
    except (TypeError, ValueError) as exc:
        raise EngineBlenderError("X_BUILD_FAILED", f"Unsupported view_transform '{vt_target}': {exc}") from exc

    look_target = str(cm_spec.get("look", "None"))
    try:
        vs.look = look_target
    except (TypeError, ValueError) as exc:
        raise EngineBlenderError("X_BUILD_FAILED", f"Unsupported color look '{look_target}': {exc}") from exc

    vs.exposure = float(cm_spec.get("exposure", 0.0))


def setup_compositor_glare(scene: Any, glare_spec: dict[str, Any] | None) -> Any:
    """Builds a Blender 5.x `compositing_node_group` with Render Layers -> Glare -> Output."""
    if glare_spec is None:
        return None
    import bpy

    tree = bpy.data.node_groups.new("engine_compositor", "CompositorNodeTree")
    if hasattr(tree, "interface"):
        tree.interface.new_socket(name="Image", in_out="OUTPUT", socket_type="NodeSocketColor")

    rl = tree.nodes.new("CompositorNodeRLayers")
    glare = tree.nodes.new("CompositorNodeGlare")

    mode_map = {"fog_glow": "FOG_GLOW", "bloom": "BLOOM"}
    desired_mode = mode_map.get(str(glare_spec.get("type", "fog_glow")), "FOG_GLOW")
    threshold = float(glare_spec.get("threshold", 1.0))
    # Map normalized strength [0.0, 1.0] to Blender Glare mix [-1.0, 0.0]
    strength_val = float(glare_spec.get("strength", 0.5))
    mix_val = max(-1.0, min(0.0, strength_val - 1.0))
    size_val = int(glare_spec.get("size", 7))

    # Blender 5.x moved compositor node options onto input sockets
    if hasattr(glare, "glare_type"):
        try:
            glare.glare_type = desired_mode
        except (TypeError, ValueError):
            pass
    if hasattr(glare, "threshold"):
        glare.threshold = threshold
    if hasattr(glare, "mix"):
        glare.mix = mix_val
    if hasattr(glare, "size"):
        glare.size = size_val

    for sock in glare.inputs:
        sname = sock.name.lower()
        if sname in ("type", "glare type"):
            try:
                sock.default_value = desired_mode
            except (TypeError, ValueError):
                pass
        elif "threshold" in sname:
            sock.default_value = threshold
        elif sname == "mix":
            sock.default_value = mix_val
        elif sname == "size":
            sock.default_value = size_val

    if hasattr(scene, "compositing_node_group"):
        out_node = tree.nodes.new("NodeGroupOutput")
        tree.links.new(rl.outputs["Image"], glare.inputs["Image"])
        tree.links.new(glare.outputs["Image"], out_node.inputs[0])
        scene.compositing_node_group = tree
    else:  # pragma: no cover
        scene.use_nodes = True
        comp = tree.nodes.new("CompositorNodeComposite")
        tree.links.new(rl.outputs["Image"], glare.inputs["Image"])
        tree.links.new(glare.outputs["Image"], comp.inputs["Image"])

    return tree
