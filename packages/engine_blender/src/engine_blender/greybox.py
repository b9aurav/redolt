"""Fixed neutral greybox materials and studio lighting for `--greybox` previews (Section 27.2)."""

from __future__ import annotations

from typing import Any

from .build.materials import create_material

GREYBOX_COLOR: tuple[float, float, float, float] = (0.215861, 0.215861, 0.215861, 1.0)
GREYBOX_ROUGHNESS: float = 0.8
GREYBOX_METALLIC: float = 0.0
GREYBOX_BACKGROUND: tuple[float, float, float, float] = (0.18, 0.18, 0.18, 1.0)


def create_greybox_material(name: str = "engine_greybox_mat") -> Any:
    """Creates the single neutral gray Principled BSDF material (roughness 0.8, metallic 0)."""
    return create_material(
        name,
        {
            "color": GREYBOX_COLOR,
            "roughness": GREYBOX_ROUGHNESS,
            "metallic": GREYBOX_METALLIC,
        },
    )


def apply_greybox_materials(objects_by_id: dict[str, Any], ir_object_set: set[Any]) -> Any:
    """Replaces all materials on IR objects and imported asset meshes with one neutral gray material."""
    gb_mat = create_greybox_material("engine_greybox_mat")
    visited: set[Any] = set()
    for root_obj in objects_by_id.values():
        stack = [root_obj]
        while stack:
            cur = stack.pop(0)
            if cur in visited:
                continue
            visited.add(cur)
            if cur.type == "MESH" and cur.data is not None and hasattr(cur.data, "materials"):
                cur.data.materials.clear()
                cur.data.materials.append(gb_mat)
            for child in cur.children:
                if child not in ir_object_set:
                    stack.append(child)
    return gb_mat


def build_greybox_lights(scene: Any) -> list[Any]:
    """Creates the fixed neutral light rig for greybox previews."""
    import bpy

    rigs = (
        ("engine_greybox_key", "SUN", (1.0, 1.0, 1.0), 2.5, (0.65, 0.0, 0.55)),
        ("engine_greybox_fill", "SUN", (1.0, 1.0, 1.0), 0.75, (-0.75, 0.0, -2.35)),
    )
    created: list[Any] = []
    for name, ltype, color, energy, rot in rigs:
        light_data = bpy.data.lights.new(name=name, type=ltype)
        light_data.color = color
        light_data.energy = energy
        light_obj = bpy.data.objects.new(name, light_data)
        light_obj.rotation_mode = "XYZ"
        light_obj.rotation_euler = rot
        scene.collection.objects.link(light_obj)
        created.append(light_obj)
    return created


def build_greybox_environment(scene: Any, env_spec: dict[str, Any]) -> None:
    """Configures neutral greybox world background and optional neutral floor plane."""
    import bpy
    from .build.materials import ensure_node_tree

    world = scene.world
    if world is None:
        world = bpy.data.worlds.new("engine_greybox_world")
        scene.world = world

    nt = ensure_node_tree(world)
    if nt is not None:
        bg_node = nt.nodes.get("Background")
        if bg_node is None:
            for node in nt.nodes:
                if node.type == "BACKGROUND":
                    bg_node = node
                    break
        if bg_node is not None:
            bg_node.inputs["Color"].default_value = GREYBOX_BACKGROUND
            if "Strength" in bg_node.inputs:
                bg_node.inputs["Strength"].default_value = 1.0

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
        floor_mat = create_greybox_material("engine_greybox_floor_mat")
        floor_obj.data.materials.append(floor_mat)
        scene.collection.objects.link(floor_obj)
