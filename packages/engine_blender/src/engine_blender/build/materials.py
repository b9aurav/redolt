"""Material builder using IR linear RGBA values directly."""

from __future__ import annotations

from typing import Any


def ensure_node_tree(data_block: Any):
    """Returns a material or world node_tree, enabling `use_nodes` only when needed."""
    if getattr(data_block, "node_tree", None) is None and hasattr(data_block, "use_nodes"):
        data_block.use_nodes = True
    return data_block.node_tree


def create_material(name: str, mat_spec: dict[str, Any]):
    """Creates a Principled BSDF material from linear RGBA color, roughness, and metallic."""
    import bpy

    mat = bpy.data.materials.new(name=name)
    nt = ensure_node_tree(mat)
    if nt is not None:
        bsdf = nt.nodes.get("Principled BSDF")
        if bsdf is None:
            for node in nt.nodes:
                if node.type == "BSDF_PRINCIPLED":
                    bsdf = node
                    break
        if bsdf is None:
            bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
        color = tuple(float(c) for c in mat_spec["color"])
        bsdf.inputs["Base Color"].default_value = color
        bsdf.inputs["Roughness"].default_value = float(mat_spec.get("roughness", 0.5))
        bsdf.inputs["Metallic"].default_value = float(mat_spec.get("metallic", 0.0))
    return mat
