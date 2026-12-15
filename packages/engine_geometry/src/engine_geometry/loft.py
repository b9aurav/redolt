from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Sequence

from .normals import compute_corner_normals
from .triangulate import Vec2, signed_area_2d, triangulate_polygon_with_holes, validate_polygon_2d
from .types import Bounds, GeometryError, MeshData, Tri, Vec3, clean_vec3


@dataclass(frozen=True)
class _LoftPrepared:
    zs: list[float]
    profiles_ccw: list[list[Vec2]]
    num_pts: int


def _rotate_2d(pt: Vec2, angle_rad: float) -> Vec2:
    if angle_rad == 0.0:
        return pt
    c, s = math.cos(angle_rad), math.sin(angle_rad)
    return (pt[0] * c - pt[1] * s, pt[0] * s + pt[1] * c)


def _prepare_loft(sections: Sequence[dict[str, Any]], twist_deg: float = 0.0) -> _LoftPrepared:
    if len(sections) < 2:
        raise GeometryError("E_PROFILE", "loft requires at least 2 sections")
    if len(sections) > 32:
        raise GeometryError("E_LIMIT", f"loft has {len(sections)} sections, exceeding limit of 32")

    zs: list[float] = []
    raw_profiles: list[list[Vec2]] = []
    expected_n: int | None = None
    expected_sign: float | None = None

    for idx, sec in enumerate(sections):
        if "fillet" in sec or "fillet_segments" in sec:
            raise GeometryError("E_SCHEMA", f"loft section[{idx}] does not support per-section fillet in H2")
        z_val = float(sec["z"])
        if idx == 0:
            if z_val < 0.0:
                raise GeometryError("E_PROFILE", f"loft sections[0].z ({z_val}) must be >= 0")
        elif z_val <= zs[-1] + 1e-9:
            raise GeometryError(
                "E_PROFILE",
                f"loft sections[{idx}].z ({z_val}) must be strictly greater than previous ({zs[-1]})",
            )
        zs.append(z_val)

        pts = [(float(p[0]), float(p[1])) for p in sec["profile"]]
        if len(pts) > 256:
            raise GeometryError("E_LIMIT", f"loft sections[{idx}] profile exceeds 256 points limit")
        validate_polygon_2d(pts, f"loft.sections[{idx}].profile")

        if expected_n is None:
            expected_n = len(pts)
        elif len(pts) != expected_n:
            raise GeometryError(
                "E_PROFILE",
                f"loft sections[{idx}] has {len(pts)} points, expected {expected_n}",
            )

        area = signed_area_2d(pts)
        sign = 1.0 if area > 0.0 else -1.0
        if expected_sign is None:
            expected_sign = sign
        elif sign != expected_sign:
            raise GeometryError(
                "E_PROFILE",
                f"loft sections[{idx}] winding differs from section 0",
            )
        raw_profiles.append(pts)

    assert expected_n is not None and expected_sign is not None
    # Normalize all sections uniformly to CCW (reversing all preserves vertex correspondence)
    if expected_sign < 0.0:
        raw_profiles = [list(reversed(p)) for p in raw_profiles]

    z_span = zs[-1] - zs[0]
    twist_rad = math.radians(float(twist_deg))
    profiles_ccw: list[list[Vec2]] = []
    for z_val, prof in zip(zs, raw_profiles):
        frac = (z_val - zs[0]) / z_span if z_span > 1e-12 else 0.0
        ang = twist_rad * frac
        profiles_ccw.append([_rotate_2d(pt, ang) for pt in prof])

    return _LoftPrepared(zs=zs, profiles_ccw=profiles_ccw, num_pts=expected_n)


def bounds_loft(sections: Sequence[dict[str, Any]], twist_deg: float = 0.0) -> Bounds:
    prep = _prepare_loft(sections, twist_deg=twist_deg)
    xs = [pt[0] for prof in prep.profiles_ccw for pt in prof]
    ys = [pt[1] for prof in prep.profiles_ccw for pt in prof]
    return Bounds(
        min=clean_vec3((min(xs), min(ys), prep.zs[0]), 6),
        max=clean_vec3((max(xs), max(ys), prep.zs[-1]), 6),
    )


def estimate_loft_triangles(sections: Sequence[dict[str, Any]], twist_deg: float = 0.0) -> int:
    prep = _prepare_loft(sections, twist_deg=twist_deg)
    p = prep.num_pts
    s = len(prep.zs)
    # 2 simple caps (each p - 2 tris) + 2*(s - 1)*p side wall tris
    return 2 * (p - 2) + 2 * (s - 1) * p


def build_loft(
    sections: Sequence[dict[str, Any]],
    twist_deg: float = 0.0,
    crease_deg: float = 30.0,
) -> MeshData:
    prep = _prepare_loft(sections, twist_deg=twist_deg)
    p_count = prep.num_pts
    vertices: list[Vec3] = []
    rings: list[list[int]] = []

    for z_val, prof in zip(prep.zs, prep.profiles_ccw):
        start = len(vertices)
        for x, y in prof:
            vertices.append(clean_vec3((x, y, z_val)))
        rings.append(list(range(start, start + p_count)))

    faces: list[Tri] = []

    # Bottom cap (outward -Z -> reverse CCW cap tris)
    _, bot_tris = triangulate_polygon_with_holes(prep.profiles_ccw[0], [])
    bot_ring = rings[0]
    for a, b, c in bot_tris:
        faces.append((bot_ring[a], bot_ring[c], bot_ring[b]))

    # Top cap (outward +Z -> keep CCW cap tris)
    _, top_tris = triangulate_polygon_with_holes(prep.profiles_ccw[-1], [])
    top_ring = rings[-1]
    for a, b, c in top_tris:
        faces.append((top_ring[a], top_ring[b], top_ring[c]))

    # Side walls connecting matching points across consecutive sections
    for s in range(len(rings) - 1):
        r0 = rings[s]
        r1 = rings[s + 1]
        for i in range(p_count):
            a0 = r0[i]
            a1 = r0[(i + 1) % p_count]
            b0 = r1[i]
            b1 = r1[(i + 1) % p_count]
            faces.append((a0, a1, b1))
            faces.append((a0, b1, b0))

    verts_t = tuple(vertices)
    faces_t = tuple(faces)
    return MeshData(
        vertices=verts_t,
        faces=faces_t,
        corner_normals=compute_corner_normals(verts_t, faces_t, crease_deg),
    )
