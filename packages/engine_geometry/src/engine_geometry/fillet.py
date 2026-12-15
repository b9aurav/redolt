from __future__ import annotations

import math

from .types import GeometryError

Vec2 = tuple[float, float]


def _dist(a: Vec2, b: Vec2) -> float:
    return math.hypot(b[0] - a[0], b[1] - a[1])


def _fillet_corner(
    p_prev: Vec2,
    p_curr: Vec2,
    p_next: Vec2,
    radius: float,
    fillet_segments: int,
) -> list[Vec2]:
    """Replace corner p_curr with an arc of fillet_segments segments (fillet_segments + 1 points)."""
    v1x, v1y = p_prev[0] - p_curr[0], p_prev[1] - p_curr[1]
    v2x, v2y = p_next[0] - p_curr[0], p_next[1] - p_curr[1]
    len1 = math.hypot(v1x, v1y)
    len2 = math.hypot(v2x, v2y)
    if len1 <= 1e-12 or len2 <= 1e-12:
        raise GeometryError("E_PROFILE", "consecutive duplicate points in profile")

    max_r = 0.5 * min(len1, len2)
    if radius > max_r + 1e-9:
        raise GeometryError(
            "E_PROFILE",
            f"fillet radius {radius} exceeds half of shorter adjacent segment ({max_r:.6f})",
            hint=f"maximum allowed fillet radius is {max_r:.6f}",
        )

    u1x, u1y = v1x / len1, v1y / len1
    u2x, u2y = v2x / len2, v2y / len2
    dot = max(-1.0, min(1.0, u1x * u2x + u1y * u2y))
    angle = math.acos(dot)

    # Nearly straight (180 deg) -> keep corner as-is
    if abs(math.pi - angle) < 1e-6:
        return [p_curr]
    # Nearly 0 deg (hairpin fold)
    if angle < 1e-6:
        raise GeometryError("E_PROFILE", "degenerate hairpin corner in profile")

    half_angle = angle / 2.0
    tan_dist = radius / math.tan(half_angle)
    if tan_dist > max_r + 1e-9:
        allowed = max_r * math.tan(half_angle)
        raise GeometryError(
            "E_PROFILE",
            f"fillet tangent distance {tan_dist:.6f} exceeds half of shorter segment ({max_r:.6f})",
            hint=f"maximum allowed fillet radius for this corner is {allowed:.6f}",
        )

    # Bisector unit vector
    bx, by = u1x + u2x, u1y + u2y
    blen = math.hypot(bx, by)
    if blen <= 1e-12:
        return [p_curr]
    bx, by = bx / blen, by / blen

    center_dist = radius / math.sin(half_angle)
    cx = p_curr[0] + bx * center_dist
    cy = p_curr[1] + by * center_dist

    t1 = (p_curr[0] + u1x * tan_dist, p_curr[1] + u1y * tan_dist)
    t2 = (p_curr[0] + u2x * tan_dist, p_curr[1] + u2y * tan_dist)

    a1 = math.atan2(t1[1] - cy, t1[0] - cx)
    a2 = math.atan2(t2[1] - cy, t2[0] - cx)

    # Shortest angular sweep from a1 to a2
    da = a2 - a1
    while da > math.pi:
        da -= 2.0 * math.pi
    while da < -math.pi:
        da += 2.0 * math.pi

    pts: list[Vec2] = []
    for k in range(fillet_segments + 1):
        a = a1 + da * (k / fillet_segments)
        pts.append((cx + radius * math.cos(a), cy + radius * math.sin(a)))
    return pts


def fillet_open_profile(
    points: list[Vec2],
    radius: float,
    fillet_segments: int = 6,
    skip_axis_r0: bool = True,
) -> list[Vec2]:
    """Fillet interior corners of an open 2D polyline (used by revolve)."""
    if radius <= 1e-12:
        return list(points)
    if fillet_segments < 1 or fillet_segments > 16:
        raise GeometryError("E_LIMIT", "fillet_segments must be between 1 and 16")

    out: list[Vec2] = [points[0]]
    for i in range(1, len(points) - 1):
        p = points[i]
        if skip_axis_r0 and abs(p[0]) <= 1e-9:
            out.append(p)
            continue
        arc = _fillet_corner(points[i - 1], p, points[i + 1], radius, fillet_segments)
        for pt in arc:
            if not out or _dist(out[-1], pt) > 1e-9:
                out.append(pt)
    if not out or _dist(out[-1], points[-1]) > 1e-9:
        out.append(points[-1])
    return out


def fillet_closed_polygon(
    points: list[Vec2],
    radius: float,
    fillet_segments: int = 6,
) -> list[Vec2]:
    """Fillet all corners of a closed 2D polygon (used by extrude)."""
    if radius <= 1e-12:
        return list(points)
    if fillet_segments < 1 or fillet_segments > 16:
        raise GeometryError("E_LIMIT", "fillet_segments must be between 1 and 16")

    n = len(points)
    out: list[Vec2] = []
    for i in range(n):
        arc = _fillet_corner(
            points[(i - 1) % n],
            points[i],
            points[(i + 1) % n],
            radius,
            fillet_segments,
        )
        for pt in arc:
            if not out or _dist(out[-1], pt) > 1e-9:
                out.append(pt)
    if len(out) > 1 and _dist(out[0], out[-1]) <= 1e-9:
        out.pop()
    return out
