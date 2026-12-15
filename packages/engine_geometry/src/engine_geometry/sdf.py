from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Sequence

from .normals import compute_corner_normals
from .types import Bounds, GeometryError, MeshData, Tri, Vec3, clean_vec3

_VALID_SDF_SHAPES = ("sphere", "ellipsoid", "capsule", "rounded_box")
_TETRAHEDRA: tuple[tuple[int, int, int, int], ...] = (
    (0, 1, 3, 7),
    (0, 3, 2, 7),
    (0, 2, 6, 7),
    (0, 6, 4, 7),
    (0, 4, 5, 7),
    (0, 5, 1, 7),
)


def _inv_rotate_xyz_mat(rx_deg: float, ry_deg: float, rz_deg: float) -> tuple[Vec3, Vec3, Vec3]:
    """Returns rows of R_xyz^T (transpose of forward XYZ Euler matrix) for world->local transform."""
    rx = math.radians(rx_deg)
    ry = math.radians(ry_deg)
    rz = math.radians(rz_deg)
    cx, sx = math.cos(rx), math.sin(rx)
    cy, sy = math.cos(ry), math.sin(ry)
    cz, sz = math.cos(rz), math.sin(rz)

    # Forward R = Rz * Ry * Rx columns/rows; rows of R are:
    r0 = (cy * cz, cz * sx * sy - cx * sz, cx * cz * sy + sx * sz)
    r1 = (cy * sz, cx * cz + sx * sy * sz, cx * sy * sz - cz * sx)
    r2 = (-sy, cy * sx, cx * cy)
    # Columns of R == rows of R^T
    c0 = (r0[0], r1[0], r2[0])
    c1 = (r0[1], r1[1], r2[1])
    c2 = (r0[2], r1[2], r2[2])
    return (c0, c1, c2)


def _fwd_rotate_xyz(v: Vec3, rx_deg: float, ry_deg: float, rz_deg: float) -> Vec3:
    x, y, z = v
    if rx_deg:
        rx = math.radians(rx_deg)
        c, s = math.cos(rx), math.sin(rx)
        y, z = y * c - z * s, y * s + z * c
    if ry_deg:
        ry = math.radians(ry_deg)
        c, s = math.cos(ry), math.sin(ry)
        x, z = x * c + z * s, -x * s + z * c
    if rz_deg:
        rz = math.radians(rz_deg)
        c, s = math.cos(rz), math.sin(rz)
        x, y = x * c - y * s, x * s + y * c
    return (x, y, z)


@dataclass(frozen=True)
class _CompiledSdfShape:
    kind: str
    pos: Vec3
    inv_rot: tuple[Vec3, Vec3, Vec3]
    has_rot: bool
    aabb_min: Vec3
    aabb_max: Vec3
    p0: Vec3
    p1: Vec3
    radius: float


def _compile_shape(raw: dict[str, Any], idx: int, label: str) -> _CompiledSdfShape:
    kind = str(raw.get("type", ""))
    if kind not in _VALID_SDF_SHAPES:
        raise GeometryError("E_SDF", f"{label}[{idx}] unsupported SDF shape type {kind!r}")

    raw_pos = raw.get("pos", [0.0, 0.0, 0.0])
    if not isinstance(raw_pos, (list, tuple)) or len(raw_pos) != 3:
        raise GeometryError("E_SDF", f"{label}[{idx}].pos must be [x, y, z]")
    pos: Vec3 = (float(raw_pos[0]), float(raw_pos[1]), float(raw_pos[2]))

    raw_rot = raw.get("rotate_deg", [0.0, 0.0, 0.0])
    if not isinstance(raw_rot, (list, tuple)) or len(raw_rot) != 3:
        raise GeometryError("E_SDF", f"{label}[{idx}].rotate_deg must be [rx, ry, rz]")
    rx, ry, rz = float(raw_rot[0]), float(raw_rot[1]), float(raw_rot[2])
    has_rot = rx != 0.0 or ry != 0.0 or rz != 0.0
    inv_rot = _inv_rotate_xyz_mat(rx, ry, rz) if has_rot else ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))

    p0: Vec3 = (0.0, 0.0, 0.0)
    p1: Vec3 = (0.0, 0.0, 0.0)
    radius = 0.0
    local_min: Vec3
    local_max: Vec3

    if kind == "sphere":
        if "radius" not in raw:
            raise GeometryError("E_SDF", f"{label}[{idx}] sphere requires 'radius'")
        radius = float(raw["radius"])
        if radius <= 0.0:
            raise GeometryError("E_SDF", f"{label}[{idx}] sphere radius must be > 0")
        local_min = (-radius, -radius, -radius)
        local_max = (radius, radius, radius)
    elif kind == "ellipsoid":
        raw_r = raw.get("radii")
        if not isinstance(raw_r, (list, tuple)) or len(raw_r) != 3:
            raise GeometryError("E_SDF", f"{label}[{idx}] ellipsoid requires 'radii: [rx, ry, rz]'")
        p0 = (float(raw_r[0]), float(raw_r[1]), float(raw_r[2]))
        if any(v <= 0.0 for v in p0):
            raise GeometryError("E_SDF", f"{label}[{idx}] ellipsoid radii must be > 0")
        local_min = (-p0[0], -p0[1], -p0[2])
        local_max = p0
    elif kind == "capsule":
        if "radius" not in raw:
            raise GeometryError("E_SDF", f"{label}[{idx}] capsule requires 'radius'")
        radius = float(raw["radius"])
        if radius <= 0.0:
            raise GeometryError("E_SDF", f"{label}[{idx}] capsule radius must be > 0")
        if "a" in raw and "b" in raw:
            ra, rb = raw["a"], raw["b"]
            if not isinstance(ra, (list, tuple)) or len(ra) != 3 or not isinstance(rb, (list, tuple)) or len(rb) != 3:
                raise GeometryError("E_SDF", f"{label}[{idx}] capsule a/b must be 3D points")
            p0 = (float(ra[0]), float(ra[1]), float(ra[2]))
            p1 = (float(rb[0]), float(rb[1]), float(rb[2]))
        elif "height" in raw:
            h = float(raw["height"])
            if h < 0.0:
                raise GeometryError("E_SDF", f"{label}[{idx}] capsule height must be >= 0")
            p0 = (0.0, 0.0, -0.5 * h)
            p1 = (0.0, 0.0, 0.5 * h)
        else:
            raise GeometryError("E_SDF", f"{label}[{idx}] capsule requires 'a'+'b' or 'height'")
        local_min = (min(p0[0], p1[0]) - radius, min(p0[1], p1[1]) - radius, min(p0[2], p1[2]) - radius)
        local_max = (max(p0[0], p1[0]) + radius, max(p0[1], p1[1]) + radius, max(p0[2], p1[2]) + radius)
    else:  # rounded_box
        raw_sz = raw.get("size")
        if not isinstance(raw_sz, (list, tuple)) or len(raw_sz) != 3:
            raise GeometryError("E_SDF", f"{label}[{idx}] rounded_box requires 'size: [sx, sy, sz]'")
        sx, sy, sz = float(raw_sz[0]), float(raw_sz[1]), float(raw_sz[2])
        if sx <= 0.0 or sy <= 0.0 or sz <= 0.0:
            raise GeometryError("E_SDF", f"{label}[{idx}] rounded_box size extents must be > 0")
        radius = float(raw.get("radius", 0.0))
        if radius < 0.0 or radius > 0.5 * min(sx, sy, sz) + 1e-12:
            raise GeometryError("E_SDF", f"{label}[{idx}] rounded_box radius out of range")
        p0 = (0.5 * sx - radius, 0.5 * sy - radius, 0.5 * sz - radius)
        local_min = (-0.5 * sx, -0.5 * sy, -0.5 * sz)
        local_max = (0.5 * sx, 0.5 * sy, 0.5 * sz)

    if has_rot:
        corners = [
            _fwd_rotate_xyz((cx, cy, cz), rx, ry, rz)
            for cx in (local_min[0], local_max[0])
            for cy in (local_min[1], local_max[1])
            for cz in (local_min[2], local_max[2])
        ]
        aabb_min = (
            pos[0] + min(c[0] for c in corners),
            pos[1] + min(c[1] for c in corners),
            pos[2] + min(c[2] for c in corners),
        )
        aabb_max = (
            pos[0] + max(c[0] for c in corners),
            pos[1] + max(c[1] for c in corners),
            pos[2] + max(c[2] for c in corners),
        )
    else:
        aabb_min = (pos[0] + local_min[0], pos[1] + local_min[1], pos[2] + local_min[2])
        aabb_max = (pos[0] + local_max[0], pos[1] + local_max[1], pos[2] + local_max[2])

    return _CompiledSdfShape(
        kind=kind,
        pos=pos,
        inv_rot=inv_rot,
        has_rot=has_rot,
        aabb_min=aabb_min,
        aabb_max=aabb_max,
        p0=p0,
        p1=p1,
        radius=radius,
    )


def _eval_shape_sdf(s: _CompiledSdfShape, wx: float, wy: float, wz: float) -> float:
    dx = wx - s.pos[0]
    dy = wy - s.pos[1]
    dz = wz - s.pos[2]
    if s.has_rot:
        r0, r1, r2 = s.inv_rot
        lx = r0[0] * dx + r0[1] * dy + r0[2] * dz
        ly = r1[0] * dx + r1[1] * dy + r1[2] * dz
        lz = r2[0] * dx + r2[1] * dy + r2[2] * dz
    else:
        lx, ly, lz = dx, dy, dz

    if s.kind == "sphere":
        return math.sqrt(lx * lx + ly * ly + lz * lz) - s.radius

    if s.kind == "ellipsoid":
        rx, ry, rz = s.p0
        kx, ky, kz = lx / rx, ly / ry, lz / rz
        k0 = math.sqrt(kx * kx + ky * ky + kz * kz)
        if k0 <= 1e-12:
            return -min(rx, ry, rz)
        qx, qy, qz = kx / rx, ky / ry, kz / rz
        k1 = math.sqrt(qx * qx + qy * qy + qz * qz)
        return k0 * (k0 - 1.0) / k1

    if s.kind == "capsule":
        ax, ay, az = s.p0
        bx, by, bz = s.p1
        pax, pay, paz = lx - ax, ly - ay, lz - az
        bax, bay, baz = bx - ax, by - ay, bz - az
        ba2 = bax * bax + bay * bay + baz * baz
        if ba2 <= 1e-18:
            return math.sqrt(pax * pax + pay * pay + paz * paz) - s.radius
        h = (pax * bax + pay * bay + paz * baz) / ba2
        if h < 0.0:
            h = 0.0
        elif h > 1.0:
            h = 1.0
        rx, ry, rz = pax - bax * h, pay - bay * h, paz - baz * h
        return math.sqrt(rx * rx + ry * ry + rz * rz) - s.radius

    # rounded_box
    bx, by, bz = s.p0
    qx = abs(lx) - bx
    qy = abs(ly) - by
    qz = abs(lz) - bz
    mx = qx if qx > 0.0 else 0.0
    my = qy if qy > 0.0 else 0.0
    mz = qz if qz > 0.0 else 0.0
    inside = min(max(qx, max(qy, qz)), 0.0)
    return math.sqrt(mx * mx + my * my + mz * mz) + inside - s.radius


def _box_dist(x: float, y: float, z: float, bmin: Vec3, bmax: Vec3) -> float:
    dx = bmin[0] - x if x < bmin[0] else (x - bmax[0] if x > bmax[0] else 0.0)
    dy = bmin[1] - y if y < bmin[1] else (y - bmax[1] if y > bmax[1] else 0.0)
    dz = bmin[2] - z if z < bmin[2] else (z - bmax[2] if z > bmax[2] else 0.0)
    return math.sqrt(dx * dx + dy * dy + dz * dz)


def _smin(a: float, b: float, k: float) -> float:
    if k <= 1e-12:
        return a if a < b else b
    diff = abs(a - b)
    if diff >= k:
        return a if a < b else b
    h = (k - diff) / k
    m = a if a < b else b
    return m - h * h * k * 0.25


def _smax_sub(d_union: float, d_sub: float, k: float) -> float:
    neg_sub = -d_sub
    if k <= 1e-12:
        return d_union if d_union > neg_sub else neg_sub
    diff = abs(neg_sub - d_union)
    m = d_union if d_union > neg_sub else neg_sub
    if diff >= k:
        return m
    h = (k - diff) / k
    return m + h * h * k * 0.25


@dataclass(frozen=True)
class _SdfPrepared:
    add_shapes: list[_CompiledSdfShape]
    sub_shapes: list[_CompiledSdfShape]
    blend: float
    grid: tuple[int, int, int]
    domain_min: Vec3
    domain_max: Vec3


def _parse_grid(raw_grid: Any) -> tuple[int, int, int]:
    if raw_grid is None:
        return (32, 32, 32)
    if isinstance(raw_grid, int) and not isinstance(raw_grid, bool):
        g = (int(raw_grid), int(raw_grid), int(raw_grid))
    elif isinstance(raw_grid, (list, tuple)) and len(raw_grid) == 3:
        g = (int(raw_grid[0]), int(raw_grid[1]), int(raw_grid[2]))
    else:
        raise GeometryError("E_SDF", "sdf grid must be an integer or [nx, ny, nz]")
    for axis_n in g:
        if axis_n < 4:
            raise GeometryError("E_SDF", f"sdf grid resolution {axis_n} must be >= 4")
        if axis_n > 96:
            raise GeometryError("E_LIMIT", f"sdf grid resolution {axis_n} exceeds cap of 96")
    return g


def _prepare_sdf(
    shapes: Sequence[dict[str, Any]],
    blend: float = 0.02,
    grid: int | Sequence[int] | None = None,
    subtract: Sequence[dict[str, Any]] | None = None,
) -> _SdfPrepared:
    if not isinstance(shapes, (list, tuple)) or len(shapes) == 0:
        raise GeometryError("E_SDF", "sdf requires at least 1 additive shape")
    sub_list = list(subtract or ())
    if len(shapes) + len(sub_list) > 64:
        raise GeometryError("E_LIMIT", f"sdf total shapes ({len(shapes) + len(sub_list)}) exceeds limit of 64")

    blend_val = float(blend)
    if blend_val < 0.0:
        raise GeometryError("E_SDF", f"sdf blend must be >= 0, got {blend_val}")

    grid_xyz = _parse_grid(grid)
    add_shapes: list[_CompiledSdfShape] = []
    sub_shapes: list[_CompiledSdfShape] = []

    for idx, s_raw in enumerate(shapes):
        if not isinstance(s_raw, dict):
            raise GeometryError("E_SDF", f"sdf.shapes[{idx}] must be a mapping")
        op_kind = str(s_raw.get("op", "union"))
        compiled = _compile_shape(s_raw, idx, "sdf.shapes")
        if op_kind == "subtract":
            sub_shapes.append(compiled)
        elif op_kind == "union":
            add_shapes.append(compiled)
        else:
            raise GeometryError("E_SDF", f"sdf.shapes[{idx}].op must be 'union' or 'subtract', got {op_kind!r}")

    for idx, s_raw in enumerate(sub_list):
        if not isinstance(s_raw, dict):
            raise GeometryError("E_SDF", f"sdf.subtract[{idx}] must be a mapping")
        sub_shapes.append(_compile_shape(s_raw, idx, "sdf.subtract"))

    if not add_shapes:
        raise GeometryError("E_SDF", "sdf requires at least 1 additive union shape")

    umin = (
        min(s.aabb_min[0] for s in add_shapes),
        min(s.aabb_min[1] for s in add_shapes),
        min(s.aabb_min[2] for s in add_shapes),
    )
    umax = (
        max(s.aabb_max[0] for s in add_shapes),
        max(s.aabb_max[1] for s in add_shapes),
        max(s.aabb_max[2] for s in add_shapes),
    )
    span = max(umax[0] - umin[0], umax[1] - umin[1], umax[2] - umin[2], 1e-4)
    # Pad grid domain outside union + blend so outer boundary is strictly > 0 (guaranteed closed)
    max_g = max(grid_xyz)
    pad = blend_val + 2.5 * (span / max(max_g - 4, 1))
    dmin = (umin[0] - pad, umin[1] - pad, umin[2] - pad)
    dmax = (umax[0] + pad, umax[1] + pad, umax[2] + pad)
    return _SdfPrepared(
        add_shapes=add_shapes,
        sub_shapes=sub_shapes,
        blend=blend_val,
        grid=grid_xyz,
        domain_min=dmin,
        domain_max=dmax,
    )


def _eval_field(prep: _SdfPrepared, x: float, y: float, z: float) -> float:
    d_add = float("inf")
    blend = prep.blend
    for s in prep.add_shapes:
        if d_add < float("inf") and _box_dist(x, y, z, s.aabb_min, s.aabb_max) >= d_add + blend:
            continue
        ds = _eval_shape_sdf(s, x, y, z)
        d_add = ds if d_add == float("inf") else _smin(d_add, ds, blend)

    for s in prep.sub_shapes:
        if _box_dist(x, y, z, s.aabb_min, s.aabb_max) > blend + max(-d_add, 0.0):
            continue
        d_sub = _eval_shape_sdf(s, x, y, z)
        d_add = _smax_sub(d_add, d_sub, blend)
    return d_add


def _block_overlaps_any_aabb(
    bx0: float,
    by0: float,
    bz0: float,
    bx1: float,
    by1: float,
    bz1: float,
    shapes: list[_CompiledSdfShape],
    expand: float,
) -> bool:
    for s in shapes:
        if (
            bx1 >= s.aabb_min[0] - expand
            and bx0 <= s.aabb_max[0] + expand
            and by1 >= s.aabb_min[1] - expand
            and by0 <= s.aabb_max[1] + expand
            and bz1 >= s.aabb_min[2] - expand
            and bz0 <= s.aabb_max[2] + expand
        ):
            return True
    return False


def build_sdf(
    shapes: Sequence[dict[str, Any]],
    blend: float = 0.02,
    grid: int | Sequence[int] | None = None,
    subtract: Sequence[dict[str, Any]] | None = None,
    crease_deg: float = 30.0,
) -> MeshData:
    prep = _prepare_sdf(shapes, blend=blend, grid=grid, subtract=subtract)
    nx, ny, nz = prep.grid
    x0, y0, z0 = prep.domain_min
    dx = (prep.domain_max[0] - x0) / nx
    dy = (prep.domain_max[1] - y0) / ny
    dz = (prep.domain_max[2] - z0) / nz

    ny1 = ny + 1
    nz1 = nz + 1
    stride_x = ny1 * nz1
    stride_y = nz1

    def _cidx(ix: int, iy: int, iz: int) -> int:
        return ix * stride_x + iy * stride_y + iz

    scalar_cache: dict[int, float] = {}

    def _get_val(ix: int, iy: int, iz: int) -> float:
        cid = _cidx(ix, iy, iz)
        val = scalar_cache.get(cid)
        if val is None:
            v = _eval_field(prep, x0 + ix * dx, y0 + iy * dy, z0 + iz * dz)
            if v == 0.0:
                v = 1e-12
            scalar_cache[cid] = v
            return v
        return val

    vertices: list[Vec3] = []
    edge_vert_cache: dict[tuple[int, int], int] = {}
    faces: list[Tri] = []

    def _interp_edge(ca: int, pa: Vec3, va: float, cb: int, pb: Vec3, vb: float) -> int:
        ek = (ca, cb) if ca < cb else (cb, ca)
        existing = edge_vert_cache.get(ek)
        if existing is not None:
            return existing
        denom = vb - va
        t = 0.5 if abs(denom) <= 1e-18 else (-va / denom)
        # Keep edge crossings separated from grid corners after 1e-6 coordinate rounding
        # so adjacent tetrahedron faces remain strictly non-degenerate.
        if t < 0.002:
            t = 0.002
        elif t > 0.998:
            t = 0.998
        pt = clean_vec3(
            (
                pa[0] + t * (pb[0] - pa[0]),
                pa[1] + t * (pb[1] - pa[1]),
                pa[2] + t * (pb[2] - pa[2]),
            )
        )
        vid = len(vertices)
        vertices.append(pt)
        edge_vert_cache[ek] = vid
        return vid

    def _emit_oriented_tri(i0: int, i1: int, i2: int, ref_out: Vec3, ref_in: Vec3) -> None:
        if i0 == i1 or i1 == i2 or i0 == i2:
            return
        p0, p1, p2 = vertices[i0], vertices[i1], vertices[i2]
        ux, uy, uz = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
        vx, vy, vz = p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]
        nx_f = uy * vz - uz * vy
        ny_f = uz * vx - ux * vz
        nz_f = ux * vy - uy * vx
        ox, oy, oz = ref_out[0] - ref_in[0], ref_out[1] - ref_in[1], ref_out[2] - ref_in[2]
        if nx_f * ox + ny_f * oy + nz_f * oz < 0.0:
            faces.append((i0, i2, i1))
        else:
            faces.append((i0, i1, i2))

    # Coarse 4x4x4 block AABB culling against additive shapes expanded by blend
    block = 4
    expand = prep.blend + math.sqrt(dx * dx + dy * dy + dz * dz)
    for bx in range(0, nx, block):
        bx_end = min(nx, bx + block)
        wx0, wx1 = x0 + bx * dx, x0 + bx_end * dx
        for by in range(0, ny, block):
            by_end = min(ny, by + block)
            wy0, wy1 = y0 + by * dy, y0 + by_end * dy
            for bz in range(0, nz, block):
                bz_end = min(nz, bz + block)
                wz0, wz1 = z0 + bz * dz, z0 + bz_end * dz
                if not _block_overlaps_any_aabb(wx0, wy0, wz0, wx1, wy1, wz1, prep.add_shapes, expand):
                    continue

                for ix in range(bx, bx_end):
                    px0 = x0 + ix * dx
                    px1 = x0 + (ix + 1) * dx
                    for iy in range(by, by_end):
                        py0 = y0 + iy * dy
                        py1 = y0 + (iy + 1) * dy
                        for iz in range(bz, bz_end):
                            pz0 = z0 + iz * dz
                            pz1 = z0 + (iz + 1) * dz
                            if not _block_overlaps_any_aabb(
                                px0, py0, pz0, px1, py1, pz1, prep.add_shapes, expand
                            ):
                                continue

                            cids = (
                                _cidx(ix, iy, iz),
                                _cidx(ix + 1, iy, iz),
                                _cidx(ix, iy + 1, iz),
                                _cidx(ix + 1, iy + 1, iz),
                                _cidx(ix, iy, iz + 1),
                                _cidx(ix + 1, iy, iz + 1),
                                _cidx(ix, iy + 1, iz + 1),
                                _cidx(ix + 1, iy + 1, iz + 1),
                            )
                            cvals = (
                                _get_val(ix, iy, iz),
                                _get_val(ix + 1, iy, iz),
                                _get_val(ix, iy + 1, iz),
                                _get_val(ix + 1, iy + 1, iz),
                                _get_val(ix, iy, iz + 1),
                                _get_val(ix + 1, iy, iz + 1),
                                _get_val(ix, iy + 1, iz + 1),
                                _get_val(ix + 1, iy + 1, iz + 1),
                            )
                            if all(v < 0.0 for v in cvals) or all(v > 0.0 for v in cvals):
                                continue

                            cpts: tuple[Vec3, ...] = (
                                (px0, py0, pz0),
                                (px1, py0, pz0),
                                (px0, py1, pz0),
                                (px1, py1, pz0),
                                (px0, py0, pz1),
                                (px1, py0, pz1),
                                (px0, py1, pz1),
                                (px1, py1, pz1),
                            )

                            for t0, t1, t2, t3 in _TETRAHEDRA:
                                tc = (cids[t0], cids[t1], cids[t2], cids[t3])
                                tp = (cpts[t0], cpts[t1], cpts[t2], cpts[t3])
                                tv = (cvals[t0], cvals[t1], cvals[t2], cvals[t3])
                                neg_i = [k for k in range(4) if tv[k] < 0.0]
                                pos_i = [k for k in range(4) if tv[k] > 0.0]
                                if not neg_i or not pos_i:
                                    continue

                                if len(neg_i) == 1:
                                    a = neg_i[0]
                                    b, c, d = pos_i
                                    v0 = _interp_edge(tc[a], tp[a], tv[a], tc[b], tp[b], tv[b])
                                    v1 = _interp_edge(tc[a], tp[a], tv[a], tc[c], tp[c], tv[c])
                                    v2 = _interp_edge(tc[a], tp[a], tv[a], tc[d], tp[d], tv[d])
                                    out_c = (
                                        (tp[b][0] + tp[c][0] + tp[d][0]) / 3.0,
                                        (tp[b][1] + tp[c][1] + tp[d][1]) / 3.0,
                                        (tp[b][2] + tp[c][2] + tp[d][2]) / 3.0,
                                    )
                                    _emit_oriented_tri(v0, v1, v2, out_c, tp[a])
                                elif len(pos_i) == 1:
                                    a = pos_i[0]
                                    b, c, d = neg_i
                                    v0 = _interp_edge(tc[a], tp[a], tv[a], tc[b], tp[b], tv[b])
                                    v1 = _interp_edge(tc[a], tp[a], tv[a], tc[c], tp[c], tv[c])
                                    v2 = _interp_edge(tc[a], tp[a], tv[a], tc[d], tp[d], tv[d])
                                    in_c = (
                                        (tp[b][0] + tp[c][0] + tp[d][0]) / 3.0,
                                        (tp[b][1] + tp[c][1] + tp[d][1]) / 3.0,
                                        (tp[b][2] + tp[c][2] + tp[d][2]) / 3.0,
                                    )
                                    _emit_oriented_tri(v0, v1, v2, tp[a], in_c)
                                else:
                                    a, b = neg_i
                                    c, d = pos_i
                                    v_ac = _interp_edge(tc[a], tp[a], tv[a], tc[c], tp[c], tv[c])
                                    v_ad = _interp_edge(tc[a], tp[a], tv[a], tc[d], tp[d], tv[d])
                                    v_bd = _interp_edge(tc[b], tp[b], tv[b], tc[d], tp[d], tv[d])
                                    v_bc = _interp_edge(tc[b], tp[b], tv[b], tc[c], tp[c], tv[c])
                                    out_c = (0.5 * (tp[c][0] + tp[d][0]), 0.5 * (tp[c][1] + tp[d][1]), 0.5 * (tp[c][2] + tp[d][2]))
                                    in_c = (0.5 * (tp[a][0] + tp[b][0]), 0.5 * (tp[a][1] + tp[b][1]), 0.5 * (tp[a][2] + tp[b][2]))
                                    _emit_oriented_tri(v_ac, v_ad, v_bd, out_c, in_c)
                                    _emit_oriented_tri(v_ac, v_bd, v_bc, out_c, in_c)

    if not faces:
        raise GeometryError("E_SDF", "sdf produced an empty surface (no faces)")
    if len(faces) > 500000:
        raise GeometryError("E_LIMIT", f"sdf generated {len(faces)} triangles, exceeding limit of 500000")

    verts_t = tuple(vertices)
    faces_t = tuple(faces)
    return MeshData(
        vertices=verts_t,
        faces=faces_t,
        corner_normals=compute_corner_normals(verts_t, faces_t, crease_deg),
    )


def bounds_sdf(
    shapes: Sequence[dict[str, Any]],
    blend: float = 0.02,
    grid: int | Sequence[int] | None = None,
    subtract: Sequence[dict[str, Any]] | None = None,
) -> Bounds:
    mesh = build_sdf(shapes, blend=blend, grid=grid, subtract=subtract)
    xs = [v[0] for v in mesh.vertices]
    ys = [v[1] for v in mesh.vertices]
    zs = [v[2] for v in mesh.vertices]
    return Bounds(
        min=clean_vec3((min(xs), min(ys), min(zs)), 6),
        max=clean_vec3((max(xs), max(ys), max(zs)), 6),
    )


def estimate_sdf_triangles(
    shapes: Sequence[dict[str, Any]],
    blend: float = 0.02,
    grid: int | Sequence[int] | None = None,
    subtract: Sequence[dict[str, Any]] | None = None,
) -> int:
    mesh = build_sdf(shapes, blend=blend, grid=grid, subtract=subtract)
    return len(mesh.faces)
