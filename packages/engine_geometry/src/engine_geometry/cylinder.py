from __future__ import annotations

import math

from ._lathe import bounds_closed_lathe, build_closed_lathe
from .types import Bounds, GeometryError, MeshData


def _cylinder_rings(
    radius: float,
    height: float,
    segments: int,
    cap_bevel: dict | None = None,
) -> list[tuple[float, float]]:
    if radius <= 0.0 or height <= 0.0:
        raise GeometryError("E_PROFILE", "cylinder radius and height must be positive")
    if segments < 3 or segments > 128:
        raise GeometryError("E_LIMIT", "segments must be between 3 and 128")

    if not cap_bevel:
        return [(radius, 0.0), (radius, height)]

    w = float(cap_bevel.get("width", 0.0))
    bs = int(cap_bevel.get("segments", 1))
    max_w = min(radius, height) / 2.0
    if w < 0.0 or w > max_w + 1e-9:
        raise GeometryError(
            "E_PROFILE",
            f"cap_bevel width {w} out of range [0, {max_w}]",
            hint=f"maximum allowed width is {max_w:.6f}",
        )
    if bs < 1 or bs > 16:
        raise GeometryError("E_LIMIT", "cap_bevel segments must be between 1 and 16")
    if w <= 1e-12:
        return [(radius, 0.0), (radius, height)]

    w = min(w, max_w)
    rings: list[tuple[float, float]] = []

    # Bottom bevel quarter-arc centered at (radius - w, w)
    for k in range(bs + 1):
        theta = -math.pi / 2.0 + (math.pi / 2.0) * (k / bs)
        r = (radius - w) + w * math.cos(theta)
        z = w + w * math.sin(theta)
        if r > 1e-9:
            rings.append((r, z))

    # Top bevel quarter-arc centered at (radius - w, height - w)
    for k in range(bs + 1):
        theta = (math.pi / 2.0) * (k / bs)
        r = (radius - w) + w * math.cos(theta)
        z = (height - w) + w * math.sin(theta)
        if r > 1e-9:
            if rings and abs(rings[-1][0] - r) <= 1e-9 and abs(rings[-1][1] - z) <= 1e-9:
                continue
            rings.append((r, z))

    return rings


def bounds_cylinder(
    radius: float,
    height: float,
    segments: int = 32,
    cap_bevel: dict | None = None,
) -> Bounds:
    rings = _cylinder_rings(radius, height, segments, cap_bevel)
    return bounds_closed_lathe(rings, 0.0, height, segments)


def estimate_cylinder_triangles(
    radius: float,
    height: float,
    segments: int = 32,
    cap_bevel: dict | None = None,
) -> int:
    rings = _cylinder_rings(radius, height, segments, cap_bevel)
    return 2 * len(rings) * segments


def build_cylinder(
    radius: float,
    height: float,
    segments: int = 32,
    cap_bevel: dict | None = None,
    crease_deg: float = 30.0,
) -> MeshData:
    rings = _cylinder_rings(radius, height, segments, cap_bevel)
    return build_closed_lathe(rings, 0.0, height, segments, crease_deg)
