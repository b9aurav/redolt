from __future__ import annotations

import math

from .normals import compute_corner_normals
from .types import Bounds, MeshData, Tri, Vec3, clean_vec3


def bounds_closed_lathe(
    interior_rings: list[tuple[float, float]],
    z_bottom: float,
    z_top: float,
    segments: int,
) -> Bounds:
    """Exact AABB of a closed lathe from its 2D profile rings without building a mesh."""
    max_r = max((r for r, _ in interior_rings), default=0.0)
    cos_vals = [math.cos(2.0 * math.pi * k / segments) for k in range(segments)]
    sin_vals = [math.sin(2.0 * math.pi * k / segments) for k in range(segments)]
    zs = [z_bottom, z_top] + [z for _, z in interior_rings]
    return Bounds(
        min=clean_vec3((max_r * min(cos_vals), max_r * min(sin_vals), min(zs)), 6),
        max=clean_vec3((max_r * max(cos_vals), max_r * max(sin_vals), max(zs)), 6),
    )


def build_closed_lathe(
    interior_rings: list[tuple[float, float]],
    z_bottom: float,
    z_top: float,
    segments: int,
    crease_deg: float = 30.0,
) -> MeshData:
    """Build a closed 360-degree revolved mesh from positive-radius rings and end poles."""
    vertices: list[Vec3] = []
    ring_indices: list[list[int]] = []

    pole_bottom = 0
    vertices.append(clean_vec3((0.0, 0.0, z_bottom)))

    for r, z in interior_rings:
        ring: list[int] = []
        for k in range(segments):
            angle = 2.0 * math.pi * k / segments
            ring.append(len(vertices))
            vertices.append(clean_vec3((r * math.cos(angle), r * math.sin(angle), z)))
        ring_indices.append(ring)

    pole_top = len(vertices)
    vertices.append(clean_vec3((0.0, 0.0, z_top)))

    faces: list[Tri] = []

    # Bottom cap fan (outward = -Z)
    first_ring = ring_indices[0]
    for k in range(segments):
        k_next = (k + 1) % segments
        faces.append((pole_bottom, first_ring[k_next], first_ring[k]))

    # Side bands
    for ri in range(len(ring_indices) - 1):
        r0 = ring_indices[ri]
        r1 = ring_indices[ri + 1]
        for k in range(segments):
            k_next = (k + 1) % segments
            faces.append((r0[k], r0[k_next], r1[k_next]))
            faces.append((r0[k], r1[k_next], r1[k]))

    # Top cap fan (outward = +Z)
    last_ring = ring_indices[-1]
    for k in range(segments):
        k_next = (k + 1) % segments
        faces.append((pole_top, last_ring[k], last_ring[k_next]))

    verts_t = tuple(vertices)
    faces_t = tuple(faces)
    return MeshData(
        vertices=verts_t,
        faces=faces_t,
        corner_normals=compute_corner_normals(verts_t, faces_t, crease_deg),
    )
