from __future__ import annotations

import math

from .types import GeometryError

Vec2 = tuple[float, float]


def signed_area_2d(poly: list[Vec2]) -> float:
    area = 0.0
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        area += x1 * y2 - x2 * y1
    return 0.5 * area


def _cross2(a: Vec2, b: Vec2, c: Vec2) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _on_segment(a: Vec2, b: Vec2, p: Vec2, eps: float = 1e-9) -> bool:
    if abs(_cross2(a, b, p)) > eps:
        return False
    return (
        min(a[0], b[0]) - eps <= p[0] <= max(a[0], b[0]) + eps
        and min(a[1], b[1]) - eps <= p[1] <= max(a[1], b[1]) + eps
    )


def segments_intersect(a1: Vec2, a2: Vec2, b1: Vec2, b2: Vec2, eps: float = 1e-9) -> bool:
    """True if closed segments a1-a2 and b1-b2 intersect or touch."""
    d1 = _cross2(b1, b2, a1)
    d2 = _cross2(b1, b2, a2)
    d3 = _cross2(a1, a2, b1)
    d4 = _cross2(a1, a2, b2)

    if ((d1 > eps and d2 < -eps) or (d1 < -eps and d2 > eps)) and (
        (d3 > eps and d4 < -eps) or (d3 < -eps and d4 > eps)
    ):
        return True
    if abs(d1) <= eps and _on_segment(b1, b2, a1, eps):
        return True
    if abs(d2) <= eps and _on_segment(b1, b2, a2, eps):
        return True
    if abs(d3) <= eps and _on_segment(a1, a2, b1, eps):
        return True
    if abs(d4) <= eps and _on_segment(a1, a2, b2, eps):
        return True
    return False


def has_self_intersection(points: list[Vec2], closed: bool) -> bool:
    n = len(points)
    edge_count = n if closed else n - 1
    for i in range(edge_count):
        a1, a2 = points[i], points[(i + 1) % n]
        for j in range(i + 2, edge_count):
            if closed and i == 0 and j == edge_count - 1:
                continue
            b1, b2 = points[j], points[(j + 1) % n]
            if segments_intersect(a1, a2, b1, b2):
                return True
    return False


def point_strictly_in_polygon(pt: Vec2, poly: list[Vec2]) -> bool:
    """Ray-casting check; returns False if pt is on the boundary or outside."""
    n = len(poly)
    px, py = pt
    for i in range(n):
        if _on_segment(poly[i], poly[(i + 1) % n], pt):
            return False
    inside = False
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > py) != (y2 > py):
            x_int = x1 + (py - y1) * (x2 - x1) / (y2 - y1)
            if px < x_int:
                inside = not inside
    return inside


def polygons_touch_or_intersect(p1: list[Vec2], p2: list[Vec2]) -> bool:
    n1, n2 = len(p1), len(p2)
    for i in range(n1):
        a1, a2 = p1[i], p1[(i + 1) % n1]
        for j in range(n2):
            b1, b2 = p2[j], p2[(j + 1) % n2]
            if segments_intersect(a1, a2, b1, b2):
                return True
    return False


def validate_polygon_2d(pts: list[Vec2], label: str = "profile") -> list[Vec2]:
    if len(pts) < 3:
        raise GeometryError("E_PROFILE", f"{label} must have at least 3 points")
    for i in range(len(pts)):
        a = pts[i]
        b = pts[(i + 1) % len(pts)]
        if math.hypot(b[0] - a[0], b[1] - a[1]) <= 1e-9:
            raise GeometryError("E_PROFILE", f"consecutive duplicate points in {label}")
    if abs(signed_area_2d(pts)) <= 1e-12:
        raise GeometryError("E_PROFILE", f"zero-area {label}")
    if has_self_intersection(pts, closed=True):
        raise GeometryError("E_PROFILE", f"self-intersecting {label}")
    return pts


def normalize_outer_and_holes(
    outer: list[Vec2],
    holes: list[list[Vec2]],
) -> tuple[list[Vec2], list[list[Vec2]]]:
    """Validate and normalize winding: outer CCW, holes CW; holes strictly inside & disjoint."""
    outer_v = list(validate_polygon_2d(outer, "outer profile"))
    if signed_area_2d(outer_v) < 0.0:
        outer_v.reverse()

    norm_holes: list[list[Vec2]] = []
    for idx, h in enumerate(holes):
        hv = list(validate_polygon_2d(h, f"hole[{idx}]"))
        if signed_area_2d(hv) > 0.0:
            hv.reverse()
        if polygons_touch_or_intersect(outer_v, hv):
            raise GeometryError("E_PROFILE", f"hole[{idx}] touches or intersects outer profile")
        if not all(point_strictly_in_polygon(pt, outer_v) for pt in hv):
            raise GeometryError("E_PROFILE", f"hole[{idx}] does not lie strictly inside outer profile")
        norm_holes.append(hv)

    for i in range(len(norm_holes)):
        for j in range(i + 1, len(norm_holes)):
            if polygons_touch_or_intersect(norm_holes[i], norm_holes[j]):
                raise GeometryError("E_PROFILE", f"hole[{i}] and hole[{j}] touch or overlap")
            if point_strictly_in_polygon(norm_holes[i][0], norm_holes[j]) or point_strictly_in_polygon(
                norm_holes[j][0], norm_holes[i]
            ):
                raise GeometryError("E_PROFILE", f"hole[{i}] and hole[{j}] are nested")

    return outer_v, norm_holes


def _point_in_tri(p: Vec2, a: Vec2, b: Vec2, c: Vec2) -> bool:
    c1 = _cross2(a, b, p)
    c2 = _cross2(b, c, p)
    c3 = _cross2(c, a, p)
    return c1 >= -1e-12 and c2 >= -1e-12 and c3 >= -1e-12


def _bridge_hole(
    ring: list[tuple[Vec2, int]],
    hole: list[tuple[Vec2, int]],
) -> list[tuple[Vec2, int]]:
    """Deterministically bridge a CW hole into a CCW ring using max-x vertex."""
    # Find hole vertex with max x (tie by index)
    m_idx = max(range(len(hole)), key=lambda i: (hole[i][0][0], -i))
    m_pt = hole[m_idx][0]

    # Ray from m_pt in +X direction to find closest intersection with ring edges
    best_x = float("inf")
    best_edge = -1
    n = len(ring)
    for i in range(n):
        a = ring[i][0]
        b = ring[(i + 1) % n][0]
        # Only upward edges (a.y <= m.y < b.y) bound the solid on the +X side
        if not (a[1] <= m_pt[1] < b[1]):
            continue
        t = (m_pt[1] - a[1]) / (b[1] - a[1])
        ix = a[0] + t * (b[0] - a[0])
        if ix >= m_pt[0] - 1e-12 and ix < best_x:
            best_x = ix
            best_edge = i

    if best_edge < 0:
        raise GeometryError("E_PROFILE", "failed to bridge hole to outer ring")

    a_idx = best_edge
    b_idx = (best_edge + 1) % n
    p_cand = a_idx if ring[a_idx][0][0] >= ring[b_idx][0][0] else b_idx
    p_pt = ring[p_cand][0]
    i_pt = (best_x, m_pt[1])

    # Check if any reflex vertex of ring lies inside triangle (m_pt, i_pt, p_pt)
    best_v = p_cand
    best_angle = float("inf")
    for idx in range(n):
        if idx == p_cand:
            continue
        v_pt = ring[idx][0]
        if v_pt == p_pt or v_pt[0] < m_pt[0] - 1e-12:
            continue
        # Check if inside triangle (orient CCW for _point_in_tri)
        if _cross2(m_pt, i_pt, p_pt) >= 0:
            inside = _point_in_tri(v_pt, m_pt, i_pt, p_pt)
        else:
            inside = _point_in_tri(v_pt, p_pt, i_pt, m_pt)
        if inside:
            ang = abs(math.atan2(v_pt[1] - m_pt[1], v_pt[0] - m_pt[0]))
            if ang < best_angle - 1e-12 or (
                abs(ang - best_angle) <= 1e-12
                and math.hypot(v_pt[0] - m_pt[0], v_pt[1] - m_pt[1])
                < math.hypot(ring[best_v][0][0] - m_pt[0], ring[best_v][0][1] - m_pt[1])
            ):
                best_angle = ang
                best_v = idx

    # If ring[best_v] appears multiple times (prior bridge), pick the occurrence whose interior sector contains m_pt
    target_pt = ring[best_v][0]
    occ = [k for k in range(n) if ring[k][0] == target_pt]
    if len(occ) > 1:
        a_ray = math.atan2(m_pt[1] - target_pt[1], m_pt[0] - target_pt[0])
        tau = 2.0 * math.pi
        for k in occ:
            prev_pt = ring[(k - 1) % n][0]
            next_pt = ring[(k + 1) % n][0]
            a_next = math.atan2(next_pt[1] - target_pt[1], next_pt[0] - target_pt[0])
            a_prev = math.atan2(prev_pt[1] - target_pt[1], prev_pt[0] - target_pt[0])
            sweep = (a_prev - a_next) % tau
            rel = (a_ray - a_next) % tau
            if 1e-9 < rel < sweep - 1e-9:
                best_v = k
                break

    # Splice hole into ring at best_v
    hole_rot = hole[m_idx:] + hole[:m_idx]
    return (
        ring[: best_v + 1]
        + hole_rot
        + [hole[m_idx], ring[best_v]]
        + ring[best_v + 1 :]
    )


def triangulate_polygon_with_holes(
    outer: list[Vec2],
    holes: list[list[Vec2]] | None = None,
) -> tuple[list[Vec2], list[tuple[int, int, int]]]:
    """Deterministic ear-clipping triangulation of a CCW outer polygon with CW holes.

    Returns (combined_2d_vertices, ccw_triangles).
    Vertex ordering: outer[0..N-1], then hole0[0..], hole1[0..], ...
    """
    holes = holes or []
    all_verts: list[Vec2] = list(outer)
    ring: list[tuple[Vec2, int]] = [(pt, i) for i, pt in enumerate(outer)]

    indexed_holes: list[tuple[float, int, list[tuple[Vec2, int]]]] = []
    offset = len(outer)
    for h_idx, h in enumerate(holes):
        h_ring = [(pt, offset + i) for i, pt in enumerate(h)]
        max_x = max(pt[0] for pt in h)
        indexed_holes.append((max_x, h_idx, h_ring))
        all_verts.extend(h)
        offset += len(h)

    # Process holes by maximum x descending, ties by index
    indexed_holes.sort(key=lambda item: (-item[0], item[1]))
    for _, _, h_ring in indexed_holes:
        ring = _bridge_hole(ring, h_ring)

    # Ear clipping
    tris: list[tuple[int, int, int]] = []
    work = list(ring)
    guard = 0
    max_iters = len(work) * len(work) + 100

    while len(work) > 3 and guard < max_iters:
        guard += 1
        ear_found = False
        m = len(work)
        for i in range(m):
            prev_pt, prev_id = work[(i - 1) % m]
            curr_pt, curr_id = work[i]
            next_pt, next_id = work[(i + 1) % m]

            # Must be strictly convex (CCW)
            if _cross2(prev_pt, curr_pt, next_pt) <= 1e-12:
                continue

            # No other vertex strictly inside or on edges of the ear triangle
            contains_other = False
            for j in range(m):
                pt, vid = work[j]
                if vid in (prev_id, curr_id, next_id):
                    continue
                if _point_in_tri(pt, prev_pt, curr_pt, next_pt):
                    contains_other = True
                    break
            if contains_other:
                continue

            tris.append((prev_id, curr_id, next_id))
            work.pop(i)
            ear_found = True
            break

        if not ear_found:
            # Degenerate collinear vertex cleanup (e.g. from bridge edges)
            removed = False
            for i in range(m):
                prev_pt, _ = work[(i - 1) % m]
                curr_pt, _ = work[i]
                next_pt, _ = work[(i + 1) % m]
                if abs(_cross2(prev_pt, curr_pt, next_pt)) <= 1e-12:
                    work.pop(i)
                    removed = True
                    break
            if not removed:
                raise GeometryError("E_PROFILE", "ear-clipping triangulation failed on profile")

    if len(work) == 3:
        a, b, c = work[0], work[1], work[2]
        if _cross2(a[0], b[0], c[0]) > 1e-12:
            tris.append((a[1], b[1], c[1]))

    return all_verts, tris
