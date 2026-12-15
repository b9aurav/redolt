from __future__ import annotations

import math

from ._lathe import bounds_closed_lathe, build_closed_lathe
from .fillet import fillet_open_profile
from .triangulate import has_self_intersection
from .types import Bounds, GeometryError, MeshData


def _prepare_revolve_profile(
    profile: list[list[float]] | list[tuple[float, float]],
    segments: int = 32,
    fillet: float = 0.0,
    fillet_segments: int = 6,
) -> tuple[list[tuple[float, float]], float, float]:
    if segments < 3 or segments > 128:
        raise GeometryError("E_LIMIT", "segments must be between 3 and 128")
    if len(profile) < 3:
        raise GeometryError("E_PROFILE", "revolve profile must have at least 3 points")
    if len(profile) > 256:
        raise GeometryError("E_LIMIT", "revolve profile exceeds 256 points limit")

    pts: list[tuple[float, float]] = []
    for idx, p in enumerate(profile):
        if len(p) != 2:
            raise GeometryError("E_PROFILE", f"revolve profile point {idx} must be [r, z]")
        r, z = float(p[0]), float(p[1])
        if r < -1e-9 or z < -1e-9:
            raise GeometryError("E_PROFILE", f"revolve profile point {idx} has negative r or z: [{r}, {z}]")
        r = 0.0 if abs(r) <= 1e-9 else r
        z = 0.0 if abs(z) <= 1e-9 else z
        if pts and math.hypot(r - pts[-1][0], z - pts[-1][1]) <= 1e-9:
            raise GeometryError("E_PROFILE", f"consecutive duplicate point at index {idx} in revolve profile")
        pts.append((r, z))

    if pts[0][0] != 0.0 or pts[-1][0] != 0.0:
        raise GeometryError("E_PROFILE", "first and last points of revolve profile must lie on axis (r = 0)")

    # Reject interior r == 0 pinch points that would create non-manifold poles
    for idx in range(1, len(pts) - 1):
        if pts[idx][0] == 0.0:
            raise GeometryError("E_PROFILE", f"interior point {idx} lies on revolve axis (r = 0)")

    if has_self_intersection(pts, closed=False):
        raise GeometryError("E_PROFILE", "revolve profile is self-intersecting")

    # Apply 2D fillets to interior corners (skipping r == 0 axis corners)
    if fillet and fillet > 1e-12:
        pts = fillet_open_profile(pts, float(fillet), int(fillet_segments), skip_axis_r0=True)
        if has_self_intersection(pts, closed=False):
            raise GeometryError("E_PROFILE", "filleted revolve profile is self-intersecting")

    # Ensure profile runs bottom-to-top (outward normals) by checking signed area in (r, z)
    # For a closed loop from (0, z0) -> rings -> (0, z_end) -> (0, z0),
    # positive area in (r, z) corresponds to going up along the outer wall (CCW in r-z plane).
    area = 0.0
    for i in range(len(pts)):
        r1, z1 = pts[i]
        r2, z2 = pts[(i + 1) % len(pts)]
        area += r1 * z2 - r2 * z1
    if area < 0.0:
        pts.reverse()

    z_bottom = pts[0][1]
    z_top = pts[-1][1]
    interior_rings = pts[1:-1]
    if not interior_rings:
        raise GeometryError("E_PROFILE", "revolve profile must have at least one point with r > 0")
    return interior_rings, z_bottom, z_top


def bounds_revolve(
    profile: list[list[float]] | list[tuple[float, float]],
    segments: int = 32,
    fillet: float = 0.0,
    fillet_segments: int = 6,
) -> Bounds:
    rings, z_bottom, z_top = _prepare_revolve_profile(profile, segments, fillet, fillet_segments)
    return bounds_closed_lathe(rings, z_bottom, z_top, segments)


def estimate_revolve_triangles(
    profile: list[list[float]] | list[tuple[float, float]],
    segments: int = 32,
    fillet: float = 0.0,
    fillet_segments: int = 6,
) -> int:
    rings, _, _ = _prepare_revolve_profile(profile, segments, fillet, fillet_segments)
    return 2 * len(rings) * segments


def build_revolve(
    profile: list[list[float]] | list[tuple[float, float]],
    segments: int = 32,
    fillet: float = 0.0,
    fillet_segments: int = 6,
    crease_deg: float = 30.0,
) -> MeshData:
    rings, z_bottom, z_top = _prepare_revolve_profile(profile, segments, fillet, fillet_segments)
    return build_closed_lathe(rings, z_bottom, z_top, segments, crease_deg)
