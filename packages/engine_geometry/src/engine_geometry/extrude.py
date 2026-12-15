from __future__ import annotations

from .fillet import fillet_closed_polygon
from .normals import compute_corner_normals
from .triangulate import normalize_outer_and_holes, triangulate_polygon_with_holes
from .types import Bounds, GeometryError, MeshData, Tri, Vec3, clean_vec3


def _prepare_extrude_polygons(
    profile: list[list[float]] | list[tuple[float, float]],
    depth: float,
    holes: list[list[list[float]]] | None = None,
    fillet: float = 0.0,
    fillet_segments: int = 6,
) -> tuple[list[tuple[float, float]], list[list[tuple[float, float]]]]:
    if depth <= 0.0:
        raise GeometryError("E_PROFILE", "extrude depth must be positive")
    if len(profile) > 256:
        raise GeometryError("E_LIMIT", "extrude profile exceeds 256 points limit")

    raw_outer = [(float(p[0]), float(p[1])) for p in profile]
    raw_holes: list[list[tuple[float, float]]] = []
    if holes:
        if len(holes) > 64:
            raise GeometryError("E_LIMIT", "extrude holes exceed 64 limit")
        for idx, h in enumerate(holes):
            if len(h) > 256:
                raise GeometryError("E_LIMIT", f"extrude hole[{idx}] exceeds 256 points limit")
            raw_holes.append([(float(p[0]), float(p[1])) for p in h])

    outer, norm_holes = normalize_outer_and_holes(raw_outer, raw_holes)

    if fillet and fillet > 1e-12:
        outer = fillet_closed_polygon(outer, float(fillet), int(fillet_segments))
        norm_holes = [
            fillet_closed_polygon(h, float(fillet), int(fillet_segments)) for h in norm_holes
        ]
        # Re-verify after filleting so filleted holes never touch outer or each other
        outer, norm_holes = normalize_outer_and_holes(outer, norm_holes)

    return outer, norm_holes


def bounds_extrude(
    profile: list[list[float]] | list[tuple[float, float]],
    depth: float,
    holes: list[list[list[float]]] | None = None,
    fillet: float = 0.0,
    fillet_segments: int = 6,
) -> Bounds:
    outer, _ = _prepare_extrude_polygons(profile, depth, holes, fillet, fillet_segments)
    xs = [p[0] for p in outer]
    ys = [p[1] for p in outer]
    return Bounds(
        min=clean_vec3((min(xs), min(ys), 0.0), 6),
        max=clean_vec3((max(xs), max(ys), float(depth)), 6),
    )


def estimate_extrude_triangles(
    profile: list[list[float]] | list[tuple[float, float]],
    depth: float,
    holes: list[list[list[float]]] | None = None,
    fillet: float = 0.0,
    fillet_segments: int = 6,
) -> int:
    outer, norm_holes = _prepare_extrude_polygons(profile, depth, holes, fillet, fillet_segments)
    _, cap_tris = triangulate_polygon_with_holes(outer, norm_holes)
    total_edges = len(outer) + sum(len(h) for h in norm_holes)
    # 2 caps (top + bottom) + 2 triangles per side quad
    return 2 * len(cap_tris) + 2 * total_edges


def build_extrude(
    profile: list[list[float]] | list[tuple[float, float]],
    depth: float,
    holes: list[list[list[float]]] | None = None,
    fillet: float = 0.0,
    fillet_segments: int = 6,
    crease_deg: float = 30.0,
) -> MeshData:
    outer, norm_holes = _prepare_extrude_polygons(profile, depth, holes, fillet, fillet_segments)
    verts_2d, cap_tris = triangulate_polygon_with_holes(outer, norm_holes)
    n = len(verts_2d)

    # Bottom vertices [0..n-1] at z=0, top vertices [n..2n-1] at z=depth
    vertices: list[Vec3] = [clean_vec3((x, y, 0.0)) for x, y in verts_2d] + [
        clean_vec3((x, y, float(depth))) for x, y in verts_2d
    ]

    faces: list[Tri] = []
    # Bottom cap (outward = -Z, reverse CCW cap_tris)
    for a, b, c in cap_tris:
        faces.append((a, c, b))
    # Top cap (outward = +Z, keep CCW cap_tris)
    for a, b, c in cap_tris:
        faces.append((n + a, n + b, n + c))

    # Side walls for outer ring (CCW -> outward normal) and each hole (CW -> inward into hole = outward from solid)
    ring_ranges: list[tuple[int, int]] = [(0, len(outer))]
    offset = len(outer)
    for h in norm_holes:
        ring_ranges.append((offset, len(h)))
        offset += len(h)

    for start, count in ring_ranges:
        for i in range(count):
            b0 = start + i
            b1 = start + (i + 1) % count
            t0 = n + b0
            t1 = n + b1
            faces.append((b0, b1, t1))
            faces.append((b0, t1, t0))

    verts_t = tuple(vertices)
    faces_t = tuple(faces)
    return MeshData(
        vertices=verts_t,
        faces=faces_t,
        corner_normals=compute_corner_normals(verts_t, faces_t, crease_deg),
    )
