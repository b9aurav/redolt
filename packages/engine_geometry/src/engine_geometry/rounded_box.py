from __future__ import annotations

import math

from .normals import compute_corner_normals
from .types import Bounds, GeometryError, MeshData, Tri, Vec3, clean_vec3


def _validate(size: tuple[float, float, float], radius: float, fillet_segments: int) -> None:
    if len(size) != 3 or any(s <= 0.0 for s in size):
        raise GeometryError("E_PROFILE", "rounded_box size must have three positive extents")
    max_r = min(size) / 2.0
    if radius < 0.0 or radius > max_r + 1e-9:
        raise GeometryError(
            "E_PROFILE",
            f"rounded_box radius {radius} out of range [0, {max_r}]",
            hint=f"maximum allowed radius is {max_r:.6f}",
        )
    if fillet_segments < 1 or fillet_segments > 16:
        raise GeometryError("E_LIMIT", "fillet_segments must be between 1 and 16")


def _axis_stations(extent: float, radius: float, fillet_segments: int) -> list[tuple[float, float]]:
    """Return (core_coord, dir_component) stations along one axis."""
    half = extent / 2.0
    if radius <= 1e-12:
        return [(-half, 0.0), (half, 0.0)]

    inner = max(0.0, half - radius)
    has_flat = inner > 1e-9
    stations: list[tuple[float, float]] = []

    # Negative arc: angle from pi/2 (outer face) to 0 (tangent to flat face)
    for k in range(fillet_segments + 1):
        t = (fillet_segments - k) / fillet_segments  # 1 -> 0
        stations.append((-inner, -math.sin(t * math.pi / 2.0)))

    # Positive arc: angle from 0 to pi/2
    start_k = 0 if has_flat else 1
    for k in range(start_k, fillet_segments + 1):
        t = k / fillet_segments  # 0 -> 1
        stations.append((inner, math.sin(t * math.pi / 2.0)))

    return stations


def bounds_rounded_box(size: tuple[float, float, float]) -> Bounds:
    sx, sy, sz = size
    return Bounds(
        min=clean_vec3((-sx / 2.0, -sy / 2.0, 0.0), 6),
        max=clean_vec3((sx / 2.0, sy / 2.0, sz), 6),
    )


def estimate_rounded_box_triangles(
    size: tuple[float, float, float],
    radius: float = 0.0,
    fillet_segments: int = 6,
) -> int:
    _validate(size, radius, fillet_segments)
    if radius <= 1e-12:
        return 12
    r = min(radius, min(size) / 2.0)
    nx = len(_axis_stations(size[0], r, fillet_segments)) - 1
    ny = len(_axis_stations(size[1], r, fillet_segments)) - 1
    nz = len(_axis_stations(size[2], r, fillet_segments)) - 1
    return 4 * (nx * ny + ny * nz + nz * nx)


def build_rounded_box(
    size: tuple[float, float, float],
    radius: float = 0.0,
    fillet_segments: int = 6,
    crease_deg: float = 30.0,
) -> MeshData:
    _validate(size, radius, fillet_segments)
    sx, sy, sz = size
    r = min(radius, min(size) / 2.0)

    xs = _axis_stations(sx, r, fillet_segments)
    ys = _axis_stations(sy, r, fillet_segments)
    zs = _axis_stations(sz, r, fillet_segments)
    nx, ny, nz = len(xs) - 1, len(ys) - 1, len(zs) - 1

    vert_map: dict[tuple[int, int, int], int] = {}
    vertices: list[Vec3] = []

    def get_vert(ix: int, iy: int, iz: int) -> int:
        key = (ix, iy, iz)
        idx = vert_map.get(key)
        if idx is not None:
            return idx
        cx, dx = xs[ix]
        cy, dy = ys[iy]
        cz, dz = zs[iz]
        if r <= 1e-12:
            pos = (cx, cy, cz + sz / 2.0)
        else:
            mag = math.sqrt(dx * dx + dy * dy + dz * dz)
            if mag > 1e-12:
                dx, dy, dz = dx / mag, dy / mag, dz / mag
            pos = (cx + r * dx, cy + r * dy, cz + r * dz + sz / 2.0)
        idx = len(vertices)
        vertices.append(clean_vec3(pos))
        vert_map[key] = idx
        return idx

    faces: list[Tri] = []

    def add_quad(a: int, b: int, c: int, d: int) -> None:
        faces.append((a, b, c))
        faces.append((a, c, d))

    # +Z (u=+X, v=+Y) and -Z (u=+X, v=-Y)
    for ix in range(nx):
        for iy in range(ny):
            add_quad(
                get_vert(ix, iy, nz),
                get_vert(ix + 1, iy, nz),
                get_vert(ix + 1, iy + 1, nz),
                get_vert(ix, iy + 1, nz),
            )
            add_quad(
                get_vert(ix, iy + 1, 0),
                get_vert(ix + 1, iy + 1, 0),
                get_vert(ix + 1, iy, 0),
                get_vert(ix, iy, 0),
            )

    # +X (u=+Y, v=+Z) and -X (u=-Y, v=+Z)
    for iy in range(ny):
        for iz in range(nz):
            add_quad(
                get_vert(nx, iy, iz),
                get_vert(nx, iy + 1, iz),
                get_vert(nx, iy + 1, iz + 1),
                get_vert(nx, iy, iz + 1),
            )
            add_quad(
                get_vert(0, iy + 1, iz),
                get_vert(0, iy, iz),
                get_vert(0, iy, iz + 1),
                get_vert(0, iy + 1, iz + 1),
            )

    # +Y (u=-X, v=+Z) and -Y (u=+X, v=+Z)
    for ix in range(nx):
        for iz in range(nz):
            add_quad(
                get_vert(ix + 1, ny, iz),
                get_vert(ix, ny, iz),
                get_vert(ix, ny, iz + 1),
                get_vert(ix + 1, ny, iz + 1),
            )
            add_quad(
                get_vert(ix, 0, iz),
                get_vert(ix + 1, 0, iz),
                get_vert(ix + 1, 0, iz + 1),
                get_vert(ix, 0, iz + 1),
            )

    verts_t = tuple(vertices)
    faces_t = tuple(faces)
    return MeshData(
        vertices=verts_t,
        faces=faces_t,
        corner_normals=compute_corner_normals(verts_t, faces_t, crease_deg),
    )
