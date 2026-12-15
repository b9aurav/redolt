from __future__ import annotations

import math
from typing import Any

from .normals import compute_corner_normals
from .types import Bounds, GeometryError, MeshData, Tri, Vec3, clean_vec3

_AXIS_IDX = {"x": 0, "y": 1, "z": 2}


def _rotate_xyz(v: Vec3, rx: float, ry: float, rz: float) -> Vec3:
    x, y, z = v
    if rx:
        cx, sx = math.cos(rx), math.sin(rx)
        y, z = y * cx - z * sx, y * sx + z * cx
    if ry:
        cy, sy = math.cos(ry), math.sin(ry)
        x, z = x * cy + z * sy, -x * sy + z * cy
    if rz:
        cz, sz = math.cos(rz), math.sin(rz)
        x, y = x * cz - y * sz, x * sz + y * cz
    return (x, y, z)


def apply_mirror(
    mesh: MeshData,
    axis: str,
    merge: bool = True,
    crease_deg: float = 30.0,
) -> MeshData:
    """Mirror mesh across the origin plane for axis ('x'|'y'|'z').

    Triangle winding is flipped on the mirrored copy so normals stay outward.
    With merge=True, vertices within 1e-6 of the plane are snapped and welded,
    and interior faces lying completely on the mirror plane are dropped.
    """
    if axis not in _AXIS_IDX:
        raise GeometryError("E_PROFILE", f"mirror axis must be 'x', 'y', or 'z', got {axis!r}")
    ax = _AXIS_IDX[axis]
    tol = 1e-6

    orig_verts = list(mesh.vertices)
    on_plane: list[bool] = [False] * len(orig_verts)

    if merge:
        snapped: list[Vec3] = []
        for i, v in enumerate(orig_verts):
            if abs(v[ax]) <= tol:
                on_plane[i] = True
                nv = list(v)
                nv[ax] = 0.0
                snapped.append(clean_vec3((nv[0], nv[1], nv[2])))
            else:
                snapped.append(v)
        orig_verts = snapped

    new_verts: list[Vec3] = list(orig_verts)
    mirror_map: list[int] = [0] * len(orig_verts)
    for i, v in enumerate(orig_verts):
        if merge and on_plane[i]:
            mirror_map[i] = i
        else:
            mv = list(v)
            mv[ax] = -mv[ax]
            mirror_map[i] = len(new_verts)
            new_verts.append(clean_vec3((mv[0], mv[1], mv[2])))

    new_faces: list[Tri] = []
    for i0, i1, i2 in mesh.faces:
        if merge and on_plane[i0] and on_plane[i1] and on_plane[i2]:
            # Interior seam face on the mirror plane -> drop to keep shell manifold
            continue
        new_faces.append((i0, i1, i2))
        # Flip winding on mirrored copy
        new_faces.append((mirror_map[i0], mirror_map[i2], mirror_map[i1]))

    verts_t = tuple(new_verts)
    faces_t = tuple(new_faces)
    return MeshData(
        vertices=verts_t,
        faces=faces_t,
        corner_normals=compute_corner_normals(verts_t, faces_t, crease_deg),
    )


def apply_array(
    mesh: MeshData,
    count: int,
    offset: tuple[float, float, float] = (0.0, 0.0, 0.0),
    rotate_deg: tuple[float, float, float] = (0.0, 0.0, 0.0),
    crease_deg: float = 30.0,
) -> MeshData:
    """Repeat mesh `count` times: copy i is rotated by i*rotate_deg (XYZ) then moved by i*offset."""
    if count < 1 or count > 256:
        raise GeometryError("E_LIMIT", f"array.count {count} must be between 1 and 256")
    if count == 1:
        return mesh

    ox, oy, oz = float(offset[0]), float(offset[1]), float(offset[2])
    rx_step = math.radians(float(rotate_deg[0]))
    ry_step = math.radians(float(rotate_deg[1]))
    rz_step = math.radians(float(rotate_deg[2]))

    base_v_count = len(mesh.vertices)
    all_verts: list[Vec3] = []
    all_faces: list[Tri] = []
    all_normals: list[Vec3] = []

    for i in range(count):
        rx, ry, rz = i * rx_step, i * ry_step, i * rz_step
        dx, dy, dz = i * ox, i * oy, i * oz
        v_off = i * base_v_count

        for v in mesh.vertices:
            rv = _rotate_xyz(v, rx, ry, rz)
            all_verts.append(clean_vec3((rv[0] + dx, rv[1] + dy, rv[2] + dz)))

        for i0, i1, i2 in mesh.faces:
            all_faces.append((v_off + i0, v_off + i1, v_off + i2))

        for n in mesh.corner_normals:
            rn = _rotate_xyz(n, rx, ry, rz)
            all_normals.append(clean_vec3(rn))

    return MeshData(
        vertices=tuple(all_verts),
        faces=tuple(all_faces),
        corner_normals=tuple(all_normals),
    )


def apply_modifiers(
    mesh: MeshData,
    modifiers: dict[str, Any] | None,
    crease_deg: float = 30.0,
) -> MeshData:
    """Apply fixed-order modifiers: mirror -> array."""
    if not modifiers:
        return mesh

    out = mesh
    mirror = modifiers.get("mirror")
    if mirror is not None:
        out = apply_mirror(
            out,
            axis=str(mirror["axis"]),
            merge=bool(mirror.get("merge", True)),
            crease_deg=crease_deg,
        )

    array = modifiers.get("array")
    if array is not None:
        off = array.get("offset", [0.0, 0.0, 0.0])
        rot = array.get("rotate_deg", [0.0, 0.0, 0.0])
        out = apply_array(
            out,
            count=int(array["count"]),
            offset=(float(off[0]), float(off[1]), float(off[2])),
            rotate_deg=(float(rot[0]), float(rot[1]), float(rot[2])),
            crease_deg=crease_deg,
        )
    return out


def bounds_with_modifiers(base: Bounds, modifiers: dict[str, Any] | None) -> Bounds:
    """Compute bounds after mirror -> array (conservative AABB for rotated arrays)."""
    if not modifiers:
        return base

    bmin = list(base.min)
    bmax = list(base.max)

    mirror = modifiers.get("mirror")
    if mirror is not None:
        axis = str(mirror["axis"])
        if axis not in _AXIS_IDX:
            raise GeometryError("E_PROFILE", f"mirror axis must be 'x', 'y', or 'z', got {axis!r}")
        ax = _AXIS_IDX[axis]
        lo = min(bmin[ax], -bmax[ax])
        hi = max(bmax[ax], -bmin[ax])
        bmin[ax] = lo
        bmax[ax] = hi

    array = modifiers.get("array")
    if array is not None:
        count = int(array["count"])
        if count < 1 or count > 256:
            raise GeometryError("E_LIMIT", f"array.count {count} must be between 1 and 256")
        off = array.get("offset", [0.0, 0.0, 0.0])
        rot = array.get("rotate_deg", [0.0, 0.0, 0.0])
        ox, oy, oz = float(off[0]), float(off[1]), float(off[2])
        rx_step = math.radians(float(rot[0]))
        ry_step = math.radians(float(rot[1]))
        rz_step = math.radians(float(rot[2]))

        corners = [
            (x, y, z)
            for x in (bmin[0], bmax[0])
            for y in (bmin[1], bmax[1])
            for z in (bmin[2], bmax[2])
        ]
        xs: list[float] = []
        ys: list[float] = []
        zs: list[float] = []
        for i in range(count):
            rx, ry, rz = i * rx_step, i * ry_step, i * rz_step
            dx, dy, dz = i * ox, i * oy, i * oz
            for c in corners:
                rc = _rotate_xyz(c, rx, ry, rz)
                xs.append(rc[0] + dx)
                ys.append(rc[1] + dy)
                zs.append(rc[2] + dz)
        bmin = [min(xs), min(ys), min(zs)]
        bmax = [max(xs), max(ys), max(zs)]

    return Bounds(
        min=clean_vec3((bmin[0], bmin[1], bmin[2]), 6),
        max=clean_vec3((bmax[0], bmax[1], bmax[2]), 6),
    )
