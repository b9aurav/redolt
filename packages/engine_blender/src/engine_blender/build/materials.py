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
            trans_val = float(transmission)
            if "Transmission Weight" in bsdf.inputs:
                bsdf.inputs["Transmission Weight"].default_value = trans_val
            elif "Transmission" in bsdf.inputs:
                bsdf.inputs["Transmission"].default_value = trans_val
            if trans_val > 0.0:
                if hasattr(mat, "use_raytrace_refraction"):
                    mat.use_raytrace_refraction = True
                if hasattr(mat, "surface_render_method"):
                    try:
                        mat.surface_render_method = "BLENDED"
                    except (TypeError, ValueError):
                        pass
                if hasattr(mat, "use_backface_culling"):
                    mat.use_backface_culling = True
                if hasattr(mat, "thickness_mode"):
                    try:
                        mat.thickness_mode = "SLAB"
                    except (TypeError, ValueError):
                        pass

        ior = mat_spec.get("ior")
        if ior is not None and "IOR" in bsdf.inputs:
            bsdf.inputs["IOR"].default_value = float(ior)

        specular_ior_level = mat_spec.get("specular_ior_level")
        if specular_ior_level is not None and "Specular IOR Level" in bsdf.inputs:
            bsdf.inputs["Specular IOR Level"].default_value = float(specular_ior_level)

        emission = mat_spec.get("emission")
        if isinstance(emission, dict):
            em_rgb = tuple(float(c) for c in emission["color"])
            if "Emission Color" in bsdf.inputs:
                bsdf.inputs["Emission Color"].default_value = (em_rgb[0], em_rgb[1], em_rgb[2], 1.0)
            if "Emission Strength" in bsdf.inputs:
                bsdf.inputs["Emission Strength"].default_value = float(emission.get("strength", 1.0))

        pbr2_sockets = (
            ("anisotropy", "Anisotropic"),
            ("anisotropy_rotation", "Anisotropic Rotation"),
            ("clearcoat", "Coat Weight"),
            ("clearcoat_roughness", "Coat Roughness"),
            ("sheen", "Sheen Weight"),
            ("subsurface", "Subsurface Weight"),
        )
        for field_name, socket_name in pbr2_sockets:
            val = mat_spec.get(field_name)
            if val is not None and socket_name in bsdf.inputs:
                bsdf.inputs[socket_name].default_value = float(val)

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

        bump_spec = mat_spec.get("bump")
        if bump_spec is not None and isinstance(bump_spec, dict) and "Normal" in bsdf.inputs:
            b_strength = float(bump_spec.get("strength", 0.1))
            b_scale = float(bump_spec.get("scale", 10.0))
            b_seed = int(bump_spec.get("seed", 0))

            b_coord = nt.nodes.new("ShaderNodeTexCoord")
            b_noise = nt.nodes.new("ShaderNodeTexNoise")
            if hasattr(b_noise, "noise_dimensions"):
                b_noise.noise_dimensions = "4D"
            if "W" in b_noise.inputs:
                b_noise.inputs["W"].default_value = float(b_seed) * 0.137 + 7.1
            if "Scale" in b_noise.inputs:
                b_noise.inputs["Scale"].default_value = b_scale

            bump_node = nt.nodes.new("ShaderNodeBump")
            if "Strength" in bump_node.inputs:
                bump_node.inputs["Strength"].default_value = b_strength
            if "Distance" in bump_node.inputs:
                bump_node.inputs["Distance"].default_value = 0.005

            nt.links.new(b_coord.outputs["Object"], b_noise.inputs["Vector"])
            nt.links.new(b_noise.outputs["Fac"], bump_node.inputs["Height"])
            nt.links.new(bump_node.outputs["Normal"], bsdf.inputs["Normal"])

        if transmission is not None and float(transmission) > 0.0:
            _attach_eevee_glass_output(nt, bsdf, mat_spec, float(transmission))

    return mat


def _attach_eevee_glass_output(nt: Any, cycles_bsdf: Any, mat_spec: dict[str, Any], trans_val: float) -> None:
    """Routes EEVEE to a crisp BLENDED alpha-coated BSDF while Cycles keeps true Transmission Weight."""
    out_cycles = None
    for node in nt.nodes:
        if getattr(node, "type", None) == "OUTPUT_MATERIAL":
            out_cycles = node
            break
    if out_cycles is None or not hasattr(out_cycles, "target"):
        return
    try:
        out_cycles.target = "CYCLES"
    except (AttributeError, TypeError, ValueError):
        return

    eevee_bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    eevee_bsdf.name = "Principled BSDF EEVEE"
    for sock_name in (
        "Base Color",
        "Metallic",
        "Roughness",
        "IOR",
        "Specular IOR Level",
        "Emission Color",
        "Emission Strength",
        "Coat Weight",
        "Coat Roughness",
        "Normal",
    ):
        if sock_name in cycles_bsdf.inputs and sock_name in eevee_bsdf.inputs:
            src_sock = cycles_bsdf.inputs[sock_name]
            dst_sock = eevee_bsdf.inputs[sock_name]
            if getattr(src_sock, "is_linked", False) and src_sock.links:
                nt.links.new(src_sock.links[0].from_socket, dst_sock)
            elif hasattr(dst_sock, "default_value"):
                dst_sock.default_value = src_sock.default_value

    if "Transmission Weight" in eevee_bsdf.inputs:
        eevee_bsdf.inputs["Transmission Weight"].default_value = 0.0
    elif "Transmission" in eevee_bsdf.inputs:
        eevee_bsdf.inputs["Transmission"].default_value = 0.0

    # Preserve glossy optical highlights while blending cleanly without EEVEE transmission stipple
    if "Coat Weight" in eevee_bsdf.inputs:
        cur_coat = float(mat_spec.get("clearcoat") or 0.0)
        eevee_bsdf.inputs["Coat Weight"].default_value = max(0.45, cur_coat)
    if "Coat Roughness" in eevee_bsdf.inputs:
        eevee_bsdf.inputs["Coat Roughness"].default_value = min(0.04, float(mat_spec.get("roughness", 0.06)))
    if "Alpha" in eevee_bsdf.inputs:
        eevee_bsdf.inputs["Alpha"].default_value = max(0.22, min(0.85, 1.0 - trans_val * 0.72))

    out_eevee = nt.nodes.new("ShaderNodeOutputMaterial")
    out_eevee.name = "Material Output EEVEE"
    out_eevee.target = "EEVEE"
    nt.links.new(eevee_bsdf.outputs["BSDF"], out_eevee.inputs["Surface"])
