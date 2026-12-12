"""Canonical time mapping and analytic primitive mesh generation."""

from __future__ import annotations

from typing import Sequence
from .errors import EngineBlenderError


def ir_frame_to_blender(ir_frame: int) -> int:
    """Maps 0-based IR frame index to 1-based Blender timeline frame."""
    return int(ir_frame) + 1


def create_primitive_mesh(
    name: str,
    shape: str,
    size: Sequence[float],
    segments: int,
    src: dict | None = None,
):
    """Creates a centered Blender Mesh with exact full bounding-box extents `size`."""
    import bmesh
    import bpy

    if segments < 1:
        raise EngineBlenderError("X_BUILD_FAILED", f"Invalid primitive segments: {segments}", src=src)

    sx, sy, sz = float(size[0]), float(size[1]), float(size[2])
    bm = bmesh.new()
    try:
        if shape == "box":
            bmesh.ops.create_cube(bm, size=1.0)
            if segments > 1:
                bmesh.ops.subdivide_edges(
                    bm,
                    edges=list(bm.edges),
                    cuts=segments - 1,
                    use_grid_fill=True,
                )
        elif shape == "sphere":
            bmesh.ops.create_uvsphere(
                bm,
                u_segments=segments,
                v_segments=max(2, segments // 2),
                radius=0.5,
            )
        elif shape == "cylinder":
            bmesh.ops.create_cone(
                bm,
                cap_ends=True,
                cap_tris=False,
                segments=segments,
                radius1=0.5,
                radius2=0.5,
                depth=1.0,
            )
            if segments > 1:
                side_edges = [e for e in bm.edges if abs(e.verts[0].co.z - e.verts[1].co.z) > 0.5]
                if side_edges:
                    bmesh.ops.subdivide_edges(bm, edges=side_edges, cuts=segments - 1)
        elif shape == "cone":
            bmesh.ops.create_cone(
                bm,
                cap_ends=True,
                cap_tris=False,
                segments=segments,
                radius1=0.5,
                radius2=0.0,
                depth=1.0,
            )
            if segments > 1:
                side_edges = [e for e in bm.edges if abs(e.verts[0].co.z - e.verts[1].co.z) > 0.5]
                if side_edges:
                    bmesh.ops.subdivide_edges(bm, edges=side_edges, cuts=segments - 1)
        else:
            raise EngineBlenderError("X_BUILD_FAILED", f"Unknown primitive shape: {shape}", src=src)

        bmesh.ops.scale(bm, vec=(sx, sy, sz), verts=bm.verts)
        mesh = bpy.data.meshes.new(name)
        bm.to_mesh(mesh)
        mesh.update()
        return mesh
    finally:
        bm.free()
