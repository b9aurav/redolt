from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Sequence

from .normals import compute_corner_normals
from .types import Bounds, GeometryError, MeshData, Tri, Vec3, clean_vec3


def _sub(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _add(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _scale(a: Vec3, s: float) -> Vec3:
    return (a[0] * s, a[1] * s, a[2] * s)


def _dot(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Vec3, b: Vec3) -> Vec3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _norm(a: Vec3) -> float:
    return math.sqrt(_dot(a, a))


def _normalize(a: Vec3) -> Vec3:
    n = _norm(a)
    if n <= 1e-15:
        raise GeometryError("E_PATH", "degenerate zero-length tangent along tube path")
    return (a[0] / n, a[1] / n, a[2] / n)


def _catmull_rom_centripetal(p0: Vec3, p1: Vec3, p2: Vec3, p3: Vec3, u: float) -> Vec3:
    """Evaluates centripetal Catmull-Rom (alpha=0.5) on span [p1, p2] for u in [0, 1]."""
    if u <= 0.0:
        return p1
    if u >= 1.0:
        return p2

    def _dt(a: Vec3, b: Vec3) -> float:
        d = _norm(_sub(b, a))
        return max(1e-9, math.sqrt(d))

    t0 = 0.0
    t1 = t0 + _dt(p0, p1)
    t2 = t1 + _dt(p1, p2)
    t3 = t2 + _dt(p2, p3)
    t = t1 + u * (t2 - t1)

    def _lerp_pt(pa: Vec3, pb: Vec3, ta: float, tb: float) -> Vec3:
        w = (t - ta) / (tb - ta)
        return (
            pa[0] + w * (pb[0] - pa[0]),
            pa[1] + w * (pb[1] - pa[1]),
            pa[2] + w * (pb[2] - pa[2]),
        )

    a1 = _lerp_pt(p0, p1, t0, t1)
    a2 = _lerp_pt(p1, p2, t1, t2)
    a3 = _lerp_pt(p2, p3, t2, t3)
    b1 = _lerp_pt(a1, a2, t0, t2)
    b2 = _lerp_pt(a2, a3, t1, t3)
    return _lerp_pt(b1, b2, t1, t2)


@dataclass(frozen=True)
class _TubePrepared:
    samples: list[Vec3]
    radii: list[float]
    tangents: list[Vec3]
    normals: list[Vec3]
    binormals: list[Vec3]
    segments: int
    cap: str
    closed: bool


def _prepare_tube(
    path: Sequence[Sequence[float]],
    radius: float | None = None,
    radii: Sequence[float] | None = None,
    segments: int = 16,
    path_segments: int = 8,
    cap: str = "flat",
    closed: bool = False,
    *,
    max_segments: int = 64,
    max_path_segments: int = 32,
) -> _TubePrepared:
    if closed and len(path) < 3:
        raise GeometryError("E_PATH", "closed tube path must contain at least 3 points")
    if len(path) < 2:
        raise GeometryError("E_PATH", "tube path must contain at least 2 points")
    if len(path) > 64:
        raise GeometryError("E_LIMIT", f"tube path has {len(path)} points, exceeding limit of 64")
    if segments < 3 or segments > max_segments:
        raise GeometryError("E_LIMIT", f"tube segments {segments} must be between 3 and {max_segments}")
    if path_segments < 1 or path_segments > max_path_segments:
        raise GeometryError("E_LIMIT", f"tube path_segments {path_segments} must be between 1 and {max_path_segments}")
    if cap not in ("flat", "round"):
        raise GeometryError("E_SCHEMA", f"tube cap must be 'flat' or 'round', got {cap!r}")

    if (radius is None) == (radii is None):
        raise GeometryError("E_SCHEMA", "tube requires exactly one of 'radius' or 'radii'")

    ctrl_pts: list[Vec3] = [(float(p[0]), float(p[1]), float(p[2])) for p in path]
    if closed and len(ctrl_pts) > 2 and _norm(_sub(ctrl_pts[-1], ctrl_pts[0])) <= 1e-9:
        ctrl_pts = ctrl_pts[:-1]
        if radii is not None and len(radii) == len(ctrl_pts) + 1:
            radii = list(radii)[:-1]
        if len(ctrl_pts) < 3:
            raise GeometryError("E_PATH", "closed tube path must contain at least 3 distinct points")

    for i in range(len(ctrl_pts) - 1):
        if _norm(_sub(ctrl_pts[i + 1], ctrl_pts[i])) <= 1e-9:
            raise GeometryError("E_PATH", f"tube path has repeated consecutive points at index {i}")
    if closed and _norm(_sub(ctrl_pts[0], ctrl_pts[-1])) <= 1e-9:
        raise GeometryError("E_PATH", "closed tube path has duplicate start and end control points")

    if radius is not None:
        r_val = float(radius)
        if r_val <= 0.0:
            raise GeometryError("E_PATH", f"tube radius must be > 0, got {r_val}")
        ctrl_radii = [r_val] * len(ctrl_pts)
    else:
        assert radii is not None
        if len(radii) != len(ctrl_pts):
            raise GeometryError(
                "E_PATH",
                f"tube radii length ({len(radii)}) must match path length ({len(ctrl_pts)})",
            )
        ctrl_radii = [float(r) for r in radii]
        for idx, r_val in enumerate(ctrl_radii):
            if r_val <= 0.0:
                raise GeometryError("E_PATH", f"tube radii[{idx}] must be > 0, got {r_val}")

    samples: list[Vec3] = []
    sample_radii: list[float] = []
    if closed:
        n_ctrl = len(ctrl_pts)
        for span in range(n_ctrl):
            p0 = ctrl_pts[(span - 1) % n_ctrl]
            p1 = ctrl_pts[span]
            p2 = ctrl_pts[(span + 1) % n_ctrl]
            p3 = ctrl_pts[(span + 2) % n_ctrl]
            r1 = ctrl_radii[span]
            r2 = ctrl_radii[(span + 1) % n_ctrl]
            for s in range(path_segments):
                u = s / float(path_segments)
                pt = _catmull_rom_centripetal(p0, p1, p2, p3, u)
                r_u = r1 + u * (r2 - r1)
                if samples and _norm(_sub(pt, samples[-1])) <= 1e-9:
                    raise GeometryError("E_PATH", "tube sampled polyline collapsed to repeated point")
                samples.append(pt)
                sample_radii.append(r_u)
    else:
        # Phantom endpoints for smooth start/end tangents
        p_start = _sub(_scale(ctrl_pts[0], 2.0), ctrl_pts[1])
        p_end = _sub(_scale(ctrl_pts[-1], 2.0), ctrl_pts[-2])
        ext_pts = [p_start, *ctrl_pts, p_end]

        num_spans = len(ctrl_pts) - 1
        for span in range(num_spans):
            p0, p1, p2, p3 = ext_pts[span], ext_pts[span + 1], ext_pts[span + 2], ext_pts[span + 3]
            r1, r2 = ctrl_radii[span], ctrl_radii[span + 1]
            steps = path_segments if span < num_spans - 1 else path_segments + 1
            for s in range(steps):
                u = s / float(path_segments)
                pt = _catmull_rom_centripetal(p0, p1, p2, p3, u)
                r_u = r1 + u * (r2 - r1)
                if samples and _norm(_sub(pt, samples[-1])) <= 1e-9:
                    raise GeometryError("E_PATH", "tube sampled polyline collapsed to repeated point")
                samples.append(pt)
                sample_radii.append(r_u)

    n_samples = len(samples)
    # Discrete local bend-radius check on sampled polyline
    check_indices = range(n_samples) if closed else range(1, n_samples - 1)
    for k in check_indices:
        v1 = _sub(samples[k], samples[(k - 1) % n_samples])
        v2 = _sub(samples[(k + 1) % n_samples], samples[k])
        a = _norm(v1)
        b = _norm(v2)
        c = _norm(_sub(samples[(k + 1) % n_samples], samples[(k - 1) % n_samples]))
        cross_len = _norm(_cross(v1, v2))
        if cross_len <= 1e-12:
            if _dot(v1, v2) < 0.0:
                raise GeometryError("E_PATH", f"tube path folds back 180 degrees at sample {k}")
            continue
        r_bend = (a * b * c) / (2.0 * cross_len)
        if sample_radii[k] > r_bend + 1e-9:
            raise GeometryError(
                "E_PATH",
                f"tube radius ({sample_radii[k]:.6f}) exceeds local bend radius ({r_bend:.6f}) at sample {k}",
            )

    # Tangents via central differences at interior / periodic samples
    tangents: list[Vec3] = []
    for k in range(n_samples):
        if closed:
            t_vec = _normalize(_sub(samples[(k + 1) % n_samples], samples[(k - 1) % n_samples]))
        elif k == 0:
            t_vec = _normalize(_sub(samples[1], samples[0]))
        elif k == n_samples - 1:
            t_vec = _normalize(_sub(samples[-1], samples[-2]))
        else:
            t_vec = _normalize(_sub(samples[k + 1], samples[k - 1]))
        tangents.append(t_vec)

    # Rotation-minimizing frames (double reflection)
    t0 = tangents[0]
    ref: Vec3 = (0.0, 0.0, 1.0) if abs(t0[2]) < 0.99 else (1.0, 0.0, 0.0)
    n0 = _normalize(_cross(t0, ref))
    b0 = _normalize(_cross(t0, n0))

    normals: list[Vec3] = [n0]
    binormals: list[Vec3] = [b0]
    for k in range(n_samples - 1):
        v1 = _sub(samples[k + 1], samples[k])
        c1 = _dot(v1, v1)
        if c1 <= 1e-18:
            raise GeometryError("E_PATH", "degenerate tube segment")
        n_l = _sub(normals[k], _scale(v1, 2.0 * _dot(v1, normals[k]) / c1))
        t_l = _sub(tangents[k], _scale(v1, 2.0 * _dot(v1, tangents[k]) / c1))
        v2 = _sub(tangents[k + 1], t_l)
        c2 = _dot(v2, v2)
        if c2 > 1e-18:
            n_next = _sub(n_l, _scale(v2, 2.0 * _dot(v2, n_l) / c2))
        else:
            n_next = n_l
        t_next = tangents[k + 1]
        n_next = _normalize(_sub(n_next, _scale(t_next, _dot(n_next, t_next))))
        b_next = _normalize(_cross(t_next, n_next))
        normals.append(n_next)
        binormals.append(b_next)

    if closed:
        # Propagate once across closing seam and distribute angular holonomy evenly so loop is twist-free.
        v1 = _sub(samples[0], samples[-1])
        c1 = _dot(v1, v1)
        n_l = _sub(normals[-1], _scale(v1, 2.0 * _dot(v1, normals[-1]) / c1))
        t_l = _sub(tangents[-1], _scale(v1, 2.0 * _dot(v1, tangents[-1]) / c1))
        v2 = _sub(tangents[0], t_l)
        c2 = _dot(v2, v2)
        n_wrap = _sub(n_l, _scale(v2, 2.0 * _dot(v2, n_l) / c2)) if c2 > 1e-18 else n_l
        n_wrap = _normalize(_sub(n_wrap, _scale(t0, _dot(n_wrap, t0))))
        cos_tw = max(-1.0, min(1.0, _dot(n_wrap, normals[0])))
        sin_tw = _dot(_cross(n_wrap, normals[0]), t0)
        twist_err = math.atan2(sin_tw, cos_tw)
        if abs(twist_err) > 1e-9:
            for k in range(n_samples):
                ang = twist_err * (k / float(n_samples))
                ca, sa = math.cos(ang), math.sin(ang)
                nk, bk = normals[k], binormals[k]
                normals[k] = _add(_scale(nk, ca), _scale(bk, sa))
                binormals[k] = _normalize(_cross(tangents[k], normals[k]))

    return _TubePrepared(
        samples=samples,
        radii=sample_radii,
        tangents=tangents,
        normals=normals,
        binormals=binormals,
        segments=int(segments),
        cap=cap,
        closed=closed,
    )


def _tube_ring_points(center: Vec3, n_vec: Vec3, b_vec: Vec3, rad: float, segments: int) -> list[Vec3]:
    pts: list[Vec3] = []
    for j in range(segments):
        ang = (2.0 * math.pi * j) / segments
        ca, sa = math.cos(ang), math.sin(ang)
        pts.append(
            clean_vec3(
                (
                    center[0] + rad * (ca * n_vec[0] + sa * b_vec[0]),
                    center[1] + rad * (ca * n_vec[1] + sa * b_vec[1]),
                    center[2] + rad * (ca * n_vec[2] + sa * b_vec[2]),
                )
            )
        )
    return pts


def bounds_tube(
    path: Sequence[Sequence[float]],
    radius: float | None = None,
    radii: Sequence[float] | None = None,
    segments: int = 16,
    path_segments: int = 8,
    cap: str = "flat",
    closed: bool = False,
    *,
    max_segments: int = 64,
    max_path_segments: int = 32,
) -> Bounds:
    prep = _prepare_tube(
        path,
        radius=radius,
        radii=radii,
        segments=segments,
        path_segments=path_segments,
        cap=cap,
        closed=closed,
        max_segments=max_segments,
        max_path_segments=max_path_segments,
    )
    all_pts: list[Vec3] = []
    for s_pt, n_vec, b_vec, rad in zip(prep.samples, prep.normals, prep.binormals, prep.radii):
        all_pts.extend(_tube_ring_points(s_pt, n_vec, b_vec, rad, prep.segments))

    if not prep.closed and prep.cap == "round":
        for end_idx, sign in ((0, -1.0), (len(prep.samples) - 1, 1.0)):
            c_pt = prep.samples[end_idx]
            t_vec = prep.tangents[end_idx]
            n_vec = prep.normals[end_idx]
            b_vec = prep.binormals[end_idx]
            rad = prep.radii[end_idx]
            for m in (1, 2, 3):
                phi = (0.5 * math.pi) * (m / 4.0)
                rc = _add(c_pt, _scale(t_vec, sign * rad * math.sin(phi)))
                all_pts.extend(_tube_ring_points(rc, n_vec, b_vec, rad * math.cos(phi), prep.segments))
            all_pts.append(clean_vec3(_add(c_pt, _scale(t_vec, sign * rad))))

    return Bounds(
        min=clean_vec3((min(p[0] for p in all_pts), min(p[1] for p in all_pts), min(p[2] for p in all_pts)), 6),
        max=clean_vec3((max(p[0] for p in all_pts), max(p[1] for p in all_pts), max(p[2] for p in all_pts)), 6),
    )


def estimate_tube_triangles(
    path: Sequence[Sequence[float]],
    radius: float | None = None,
    radii: Sequence[float] | None = None,
    segments: int = 16,
    path_segments: int = 8,
    cap: str = "flat",
    closed: bool = False,
    *,
    max_segments: int = 64,
    max_path_segments: int = 32,
) -> int:
    prep = _prepare_tube(
        path,
        radius=radius,
        radii=radii,
        segments=segments,
        path_segments=path_segments,
        cap=cap,
        closed=closed,
        max_segments=max_segments,
        max_path_segments=max_path_segments,
    )
    seg = prep.segments
    if prep.closed:
        return 2 * len(prep.samples) * seg
    side_tris = 2 * (len(prep.samples) - 1) * seg
    cap_tris = (2 * seg) if prep.cap == "flat" else (14 * seg)
    return side_tris + cap_tris


def build_tube(
    path: Sequence[Sequence[float]],
    radius: float | None = None,
    radii: Sequence[float] | None = None,
    segments: int = 16,
    path_segments: int = 8,
    cap: str = "flat",
    crease_deg: float = 30.0,
    closed: bool = False,
    *,
    max_segments: int = 64,
    max_path_segments: int = 32,
) -> MeshData:
    prep = _prepare_tube(
        path,
        radius=radius,
        radii=radii,
        segments=segments,
        path_segments=path_segments,
        cap=cap,
        closed=closed,
        max_segments=max_segments,
        max_path_segments=max_path_segments,
    )
    seg = prep.segments
    vertices: list[Vec3] = []
    faces: list[Tri] = []

    def _add_ring(pts: list[Vec3]) -> list[int]:
        start = len(vertices)
        vertices.extend(pts)
        return list(range(start, start + len(pts)))

    def _connect_rings(r0: list[int], r1: list[int]) -> None:
        for j in range(seg):
            a0 = r0[j]
            a1 = r0[(j + 1) % seg]
            b0 = r1[j]
            b1 = r1[(j + 1) % seg]
            faces.append((a0, a1, b1))
            faces.append((a0, b1, b0))

    rings = [
        _add_ring(_tube_ring_points(s_pt, n_vec, b_vec, rad, seg))
        for s_pt, n_vec, b_vec, rad in zip(prep.samples, prep.normals, prep.binormals, prep.radii)
    ]
    for k in range(len(rings) - 1):
        _connect_rings(rings[k], rings[k + 1])

    if prep.closed:
        _connect_rings(rings[-1], rings[0])
    elif prep.cap == "flat":
        start_pole = len(vertices)
        vertices.append(clean_vec3(prep.samples[0]))
        r0 = rings[0]
        for j in range(seg):
            faces.append((start_pole, r0[(j + 1) % seg], r0[j]))

        end_pole = len(vertices)
        vertices.append(clean_vec3(prep.samples[-1]))
        rl = rings[-1]
        for j in range(seg):
            faces.append((end_pole, rl[j], rl[(j + 1) % seg]))
    else:
        # Start hemisphere cap (4 fixed rings: 3 intermediate rings + pole along -T_0)
        s0, t0, n0, b0, r0_rad = (
            prep.samples[0],
            prep.tangents[0],
            prep.normals[0],
            prep.binormals[0],
            prep.radii[0],
        )
        cap_rings_start = [
            _add_ring(
                _tube_ring_points(
                    _sub(s0, _scale(t0, r0_rad * math.sin((0.5 * math.pi) * (m / 4.0)))),
                    n0,
                    b0,
                    r0_rad * math.cos((0.5 * math.pi) * (m / 4.0)),
                    seg,
                )
            )
            for m in (1, 2, 3)
        ]
        # Connect outward from equator -> pole (reversed relative to +T order)
        _connect_rings(cap_rings_start[0], rings[0])
        _connect_rings(cap_rings_start[1], cap_rings_start[0])
        _connect_rings(cap_rings_start[2], cap_rings_start[1])
        start_pole = len(vertices)
        vertices.append(clean_vec3(_sub(s0, _scale(t0, r0_rad))))
        rs = cap_rings_start[2]
        for j in range(seg):
            faces.append((start_pole, rs[(j + 1) % seg], rs[j]))

        # End hemisphere cap (4 fixed rings: 3 intermediate rings + pole along +T_{N-1})
        sn, tn, nn, bn, rn_rad = (
            prep.samples[-1],
            prep.tangents[-1],
            prep.normals[-1],
            prep.binormals[-1],
            prep.radii[-1],
        )
        cap_rings_end = [
            _add_ring(
                _tube_ring_points(
                    _add(sn, _scale(tn, rn_rad * math.sin((0.5 * math.pi) * (m / 4.0)))),
                    nn,
                    bn,
                    rn_rad * math.cos((0.5 * math.pi) * (m / 4.0)),
                    seg,
                )
            )
            for m in (1, 2, 3)
        ]
        _connect_rings(rings[-1], cap_rings_end[0])
        _connect_rings(cap_rings_end[0], cap_rings_end[1])
        _connect_rings(cap_rings_end[1], cap_rings_end[2])
        end_pole = len(vertices)
        vertices.append(clean_vec3(_add(sn, _scale(tn, rn_rad))))
        re = cap_rings_end[2]
        for j in range(seg):
            faces.append((end_pole, re[j], re[(j + 1) % seg]))

    verts_t = tuple(vertices)
    faces_t = tuple(faces)
    return MeshData(
        vertices=verts_t,
        faces=faces_t,
        corner_normals=compute_corner_normals(verts_t, faces_t, crease_deg),
    )
