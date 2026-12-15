from __future__ import annotations

import math

from ._lathe import bounds_closed_lathe, build_closed_lathe
from .types import Bounds, GeometryError, MeshData


def _cone_rings(
    radius: float,
    height: float,
    top_radius: float = 0.0,
    segments: int = 32,
    cap_bevel: dict | None = None,
) -> list[tuple[float, float]]:
    if radius <= 0.0 or height <= 0.0 or top_radius < 0.0:
        raise GeometryError("E_PROFILE", "cone requires radius > 0, height > 0, top_radius >= 0")
    if segments < 3 or segments > 128:
        raise GeometryError("E_LIMIT", "segments must be between 3 and 128")

    has_top_cap = top_radius > 1e-9
    if not cap_bevel:
        return [(radius, 0.0), (top_radius, height)] if has_top_cap else [(radius, 0.0)]

    w = float(cap_bevel.get("width", 0.0))
    bs = int(cap_bevel.get("segments", 1))
    min_cap_r = min(radius, top_radius) if has_top_cap else radius
    max_w = min(min_cap_r, height / (2.0 if has_top_cap else 1.0))
    if w < 0.0 or w > max_w + 1e-9:
        raise GeometryError(
            "E_PROFILE",
            f"cap_bevel width {w} out of range [0, {max_w}]",
            hint=f"maximum allowed width is {max_w:.6f}",
        )
    if bs < 1 or bs > 16:
        raise GeometryError("E_LIMIT", "cap_bevel segments must be between 1 and 16")
    if w <= 1e-12:
        return [(radius, 0.0), (top_radius, height)] if has_top_cap else [(radius, 0.0)]

    w = min(w, max_w)
    dr = top_radius - radius
    slope_len = math.hypot(dr, height)
    rings: list[tuple[float, float]] = []

    # Bottom flat cap bevel
    r_b0, z_b0 = radius - w, 0.0
    r_b1, z_b1 = radius + (dr / slope_len) * w, (height / slope_len) * w
    for k in range(bs + 1):
        t = k / bs
        r = (1.0 - t) * r_b0 + t * r_b1
        z = (1.0 - t) * z_b0 + t * z_b1
        if r > 1e-9:
            rings.append((r, z))

    # Top flat cap bevel (only when top_radius > 0)
    if has_top_cap:
        r_t0, z_t0 = top_radius - (dr / slope_len) * w, height - (height / slope_len) * w
        r_t1, z_t1 = top_radius - w, height
        for k in range(bs + 1):
            t = k / bs
            r = (1.0 - t) * r_t0 + t * r_t1
            z = (1.0 - t) * z_t0 + t * z_t1
            if r > 1e-9:
                if rings and abs(rings[-1][0] - r) <= 1e-9 and abs(rings[-1][1] - z) <= 1e-9:
                    continue
                rings.append((r, z))

    return rings


def bounds_cone(
    radius: float,
    height: float,
    top_radius: float = 0.0,
    segments: int = 32,
    cap_bevel: dict | None = None,
) -> Bounds:
    rings = _cone_rings(radius, height, top_radius, segments, cap_bevel)
    return bounds_closed_lathe(rings, 0.0, height, segments)


def estimate_cone_triangles(
    radius: float,
    height: float,
    top_radius: float = 0.0,
    segments: int = 32,
    cap_bevel: dict | None = None,
) -> int:
    rings = _cone_rings(radius, height, top_radius, segments, cap_bevel)
    return 2 * len(rings) * segments


def build_cone(
    radius: float,
    height: float,
    top_radius: float = 0.0,
    segments: int = 32,
    cap_bevel: dict | None = None,
    crease_deg: float = 30.0,
) -> MeshData:
    rings = _cone_rings(radius, height, top_radius, segments, cap_bevel)
    return build_closed_lathe(rings, 0.0, height, segments, crease_deg)
