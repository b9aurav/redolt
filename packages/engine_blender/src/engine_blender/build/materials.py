"""Material builder supporting Principled BSDF PBR properties and seeded noise roughness."""

from __future__ import annotations

from typing import Any


def ensure_node_tree(data_block: Any):
    """Returns a material or world node_tree, enabling `use_nodes` only when needed."""
    if getattr(data_block, "node_tree", None) is None and hasattr(data_block, "use_nodes"):
        data_block.use_nodes = True
    return data_block.node_tree


def create_material(name: str, mat_spec: dict[str, Any]):
    """Creates a Principled BSDF material from IR linear RGBA color and PBR properties."""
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
        base_roughness = float(mat_spec.get("roughness", 0.5))
        bsdf.inputs["Base Color"].default_value = color
        bsdf.inputs["Roughness"].default_value = base_roughness
        bsdf.inputs["Metallic"].default_value = float(mat_spec.get("metallic", 0.0))

        transmission = mat_spec.get("transmission")
        if transmission is not None:
            if "Transmission Weight" in bsdf.inputs:
                bsdf.inputs["Transmission Weight"].default_value = float(transmission)
            elif "Transmission" in bsdf.inputs:
                bsdf.inputs["Transmission"].default_value = float(transmission)

        ior = mat_spec.get("ior")
        if ior is not None and "IOR" in bsdf.inputs:
            bsdf.inputs["IOR"].default_value = float(ior)

        emission = mat_spec.get("emission")
        if isinstance(emission, dict):
            em_rgb = tuple(float(c) for c in emission["color"])
            if "Emission Color" in bsdf.inputs:
                bsdf.inputs["Emission Color"].default_value = (em_rgb[0], em_rgb[1], em_rgb[2], 1.0)
            if "Emission Strength" in bsdf.inputs:
                bsdf.inputs["Emission Strength"].default_value = float(emission.get("strength", 1.0))

        rv = mat_spec.get("roughness_variation")
        if isinstance(rv, dict):
            amount = float(rv.get("amount", 0.0))
            scale = float(rv.get("scale", 5.0))
            seed = int(rv.get("seed", 0))
            low_r = max(0.0, base_roughness - amount)
            high_r = min(1.0, base_roughness + amount)

            tex_coord = nt.nodes.new("ShaderNodeTexCoord")
            noise = nt.nodes.new("ShaderNodeTexNoise")
            if hasattr(noise, "noise_dimensions"):
                noise.noise_dimensions = "4D"
            if "W" in noise.inputs:
                noise.inputs["W"].default_value = float(seed) * 0.137
            if "Scale" in noise.inputs:
                noise.inputs["Scale"].default_value = scale

            map_range = nt.nodes.new("ShaderNodeMapRange")
            map_range.clamp = True
            map_range.inputs["From Min"].default_value = 0.0
            map_range.inputs["From Max"].default_value = 1.0
            map_range.inputs["To Min"].default_value = low_r
            map_range.inputs["To Max"].default_value = high_r

            nt.links.new(tex_coord.outputs["Object"], noise.inputs["Vector"])
            nt.links.new(noise.outputs["Fac"], map_range.inputs["Value"])
            nt.links.new(map_range.outputs["Result"], bsdf.inputs["Roughness"])

    return mat
