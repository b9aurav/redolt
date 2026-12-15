from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any

from .fillet import fillet_closed_polygon
from .normals import compute_corner_normals
from .triangulate import (
    Vec2,
    normalize_outer_and_holes,
    point_strictly_in_polygon,
    polygons_touch_or_intersect,
    signed_area_2d,
    triangulate_polygon_with_holes,
    validate_polygon_2d,
)
from .types import Bounds, GeometryError, MeshData, Tri, Vec3, clean_vec3

_POCKET_CLEARANCE_M = 0.0001


@dataclass(frozen=True)
class _PocketSpec:
    cw: list[Vec2]
    ccw: list[Vec2]
    depth: float
    side: str


@dataclass(frozen=True)
class _ExtrudePrepared:
    bot_outer: list[Vec2]
    top_outer: list[Vec2]
    norm_holes: list[list[Vec2]]
    top_pockets: list[_PocketSpec]
    bot_pockets: list[_PocketSpec]
    bevel_width: float
    bevel_segments: int
    has_mid_wall: bool
    depth: float


def _polygon_centroid_2d(poly: list[Vec2]) -> Vec2:
    area2 = 2.0 * signed_area_2d(poly)
    if abs(area2) <= 1e-15:
        n = float(len(poly))
        return (sum(p[0] for p in poly) / n, sum(p[1] for p in poly) / n)
    cx = 0.0
    cy = 0.0
    n = len(poly)
    for i in range(n):
        x0, y0 = poly[i]
        x1, y1 = poly[(i + 1) % n]
        cross = x0 * y1 - x1 * y0
        cx += (x0 + x1) * cross
        cy += (y0 + y1) * cross
    inv = 1.0 / (3.0 * area2)
    return (cx * inv, cy * inv)


def _scale_poly_about(poly: list[Vec2], center: Vec2, sx: float, sy: float) -> list[Vec2]:
    cx, cy = center
    return [(cx + (x - cx) * sx, cy + (y - cy) * sy) for x, y in poly]


def _check_convex_ccw(poly: list[Vec2]) -> None:
    n = len(poly)
    for i in range(n):
        ax, ay = poly[(i - 1) % n]
        bx, by = poly[i]
        cx, cy = poly[(i + 1) % n]
        cross = (bx - ax) * (cy - by) - (by - ay) * (cx - bx)
        if cross < -1e-9:
            raise GeometryError("E_PROFILE", "cap_bevel on extrude requires a convex outer profile")


def _inward_normals_ccw(poly: list[Vec2]) -> list[Vec2]:
    normals: list[Vec2] = []
    n = len(poly)
    for i in range(n):
        x0, y0 = poly[i]
        x1, y1 = poly[(i + 1) % n]
        dx, dy = x1 - x0, y1 - y0
        length = math.hypot(dx, dy)
        if length <= 1e-12:
            raise GeometryError("E_PROFILE", "degenerate zero-length edge in extrude profile")
        normals.append((-dy / length, dx / length))
    return normals


def _clip_convex_halfplane(poly: list[Vec2], origin: Vec2, normal: Vec2) -> list[Vec2]:
    if not poly:
        return []
    ox, oy = origin
    nx, ny = normal

    def sd(p: Vec2) -> float:
        return (p[0] - ox) * nx + (p[1] - oy) * ny

    out: list[Vec2] = []
    n = len(poly)
    for i in range(n):
        a = poly[i]
        b = poly[(i + 1) % n]
        da = sd(a)
        db = sd(b)
        if da >= -1e-12:
            out.append(a)
            if db < -1e-12:
                t = da / (da - db)
                out.append((a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])))
        elif db >= -1e-12:
            t = da / (da - db)
            out.append((a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])))
    return out


def _convex_inradius(poly: list[Vec2]) -> float:
    normals = _inward_normals_ccw(poly)
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    hi = 0.5 * max(max(xs) - min(xs), max(ys) - min(ys))
    lo = 0.0
    for _ in range(44):
        mid = 0.5 * (lo + hi)
        clipped = list(poly)
        for pt, nrm in zip(poly, normals):
            clipped = _clip_convex_halfplane(clipped, (pt[0] + mid * nrm[0], pt[1] + mid * nrm[1]), nrm)
            if len(clipped) < 3:
                break
        if len(clipped) >= 3 and abs(signed_area_2d(clipped)) > 1e-18:
            lo = mid
        else:
            hi = mid
    return lo


def _compute_miters_ccw(poly: list[Vec2]) -> list[Vec2]:
    normals = _inward_normals_ccw(poly)
    n = len(poly)
    miters: list[Vec2] = []
    for i in range(n):
        n0 = normals[(i - 1) % n]
        n1 = normals[i]
        denom = 1.0 + n0[0] * n1[0] + n0[1] * n1[1]
        if denom <= 1e-12:
            raise GeometryError("E_PROFILE", "cap_bevel cannot offset 180-degree spike corner")
        miters.append(((n0[0] + n1[0]) / denom, (n0[1] + n1[1]) / denom))
    return miters


def _offset_convex_ccw(poly: list[Vec2], miters: list[Vec2], dist: float) -> list[Vec2]:
    if dist <= 1e-12:
        return list(poly)
    return [(p[0] + dist * m[0], p[1] + dist * m[1]) for p, m in zip(poly, miters)]


def _validate_inset_no_collapse(poly: list[Vec2], inset: list[Vec2]) -> None:
    n = len(poly)
    for i in range(n):
        a0, b0 = poly[i], poly[(i + 1) % n]
        a1, b1 = inset[i], inset[(i + 1) % n]
        dx0, dy0 = b0[0] - a0[0], b0[1] - a0[1]
        dx1, dy1 = b1[0] - a1[0], b1[1] - a1[1]
        if math.hypot(dx1, dy1) <= 1e-9 or (dx0 * dx1 + dy0 * dy1) <= 1e-12:
            raise GeometryError(
                "E_PROFILE",
                "cap_bevel.width causes a profile edge to collapse; reduce width or increase corner fillet",
            )


def _polygons_overlap_2d(p1: list[Vec2], p2: list[Vec2]) -> bool:
    return (
        polygons_touch_or_intersect(p1, p2)
        or point_strictly_in_polygon(p1[0], p2)
        or point_strictly_in_polygon(p2[0], p1)
    )


def _parse_scale_end(scale_end: float | list[float] | tuple[float, float] | None) -> tuple[float, float]:
    if scale_end is None:
        return (1.0, 1.0)
    if isinstance(scale_end, (int, float)) and not isinstance(scale_end, bool):
        sx = sy = float(scale_end)
    elif isinstance(scale_end, (list, tuple)) and len(scale_end) == 2:
        sx, sy = float(scale_end[0]), float(scale_end[1])
    else:
        raise GeometryError("E_PROFILE", f"extrude scale_end must be a number or [sx, sy], got {scale_end!r}")
    if sx <= 0.0 or sy <= 0.0:
        raise GeometryError("E_PROFILE", "extrude scale_end factors must be positive")
    return (sx, sy)


def _prepare_extrude(
    profile: list[list[float]] | list[tuple[float, float]],
    depth: float,
    holes: list[list[list[float]]] | None = None,
    fillet: float = 0.0,
    fillet_segments: int = 6,
    cap_bevel: dict[str, Any] | None = None,
    pockets: list[dict[str, Any]] | None = None,
    scale_end: float | list[float] | tuple[float, float] | None = None,
) -> _ExtrudePrepared:
    if depth <= 0.0:
        raise GeometryError("E_PROFILE", "extrude depth must be positive")
    if len(profile) > 256:
        raise GeometryError("E_LIMIT", "extrude profile exceeds 256 points limit")

    sx, sy = _parse_scale_end(scale_end)
    has_taper = scale_end is not None

    raw_outer = [(float(p[0]), float(p[1])) for p in profile]
    raw_holes: list[list[Vec2]] = []
    if holes:
        if has_taper:
            raise GeometryError("E_PROFILE", "extrude scale_end cannot be combined with holes in H1")
        if len(holes) > 64:
            raise GeometryError("E_LIMIT", "extrude holes exceed 64 limit")
        for idx, h in enumerate(holes):
            if len(h) > 256:
                raise GeometryError("E_LIMIT", f"extrude hole[{idx}] exceeds 256 points limit")
            raw_holes.append([(float(p[0]), float(p[1])) for p in h])

    if pockets:
        if has_taper:
            raise GeometryError("E_PROFILE", "extrude scale_end cannot be combined with pockets in H1")
        if len(pockets) > 64:
            raise GeometryError("E_LIMIT", "extrude pockets exceed 64 limit")

    outer, norm_holes = normalize_outer_and_holes(raw_outer, raw_holes)

    if fillet and fillet > 1e-12:
        outer = fillet_closed_polygon(outer, float(fillet), int(fillet_segments))
        norm_holes = [
            fillet_closed_polygon(h, float(fillet), int(fillet_segments)) for h in norm_holes
        ]
        outer, norm_holes = normalize_outer_and_holes(outer, norm_holes)

    if has_taper:
        centroid = _polygon_centroid_2d(outer)
        top_outer = _scale_poly_about(outer, centroid, sx, sy)
    else:
        top_outer = list(outer)

    bevel_width = 0.0
    bevel_segments = 0
    cap_bound_bot = outer
    cap_bound_top = top_outer
    has_mid_wall = True

    if cap_bevel is not None:
        bevel_width = float(cap_bevel["width"])
        bevel_segments = int(cap_bevel.get("segments", 1))
        if bevel_width < 0.0:
            raise GeometryError("E_PROFILE", "cap_bevel.width must be non-negative")
        if bevel_segments < 1 or bevel_segments > 16:
            raise GeometryError("E_LIMIT", f"cap_bevel.segments {bevel_segments} must be between 1 and 16")
        if bevel_width > 1e-12:
            _check_convex_ccw(outer)
            if bevel_width > 0.5 * depth + 1e-9:
                raise GeometryError(
                    "E_PROFILE",
                    f"cap_bevel.width ({bevel_width}) exceeds half extrude depth ({0.5 * depth})",
                )
            for label, poly in (("bottom", outer), ("top", top_outer)):
                inrad = _convex_inradius(poly)
                if bevel_width > 0.5 * inrad + 1e-9:
                    raise GeometryError(
                        "E_PROFILE",
                        f"cap_bevel.width ({bevel_width}) exceeds half the {label} profile inradius ({0.5 * inrad:.6f})",
                    )
            bot_miters = _compute_miters_ccw(outer)
            cap_bound_bot = _offset_convex_ccw(outer, bot_miters, bevel_width)
            _validate_inset_no_collapse(outer, cap_bound_bot)

            if has_taper:
                _check_convex_ccw(top_outer)
                top_miters = _compute_miters_ccw(top_outer)
                cap_bound_top = _offset_convex_ccw(top_outer, top_miters, bevel_width)
                _validate_inset_no_collapse(top_outer, cap_bound_top)
            else:
                cap_bound_top = cap_bound_bot

            for idx, h in enumerate(norm_holes):
                if polygons_touch_or_intersect(cap_bound_bot, h) or not all(
                    point_strictly_in_polygon(pt, cap_bound_bot) for pt in h
                ):
                    raise GeometryError(
                        "E_PROFILE",
                        f"hole[{idx}] does not lie strictly inside cap_bevel inset polygon",
                    )

            has_mid_wall = (depth - 2.0 * bevel_width) > 1e-9
        else:
            bevel_width = 0.0
            bevel_segments = 0

    top_pockets: list[_PocketSpec] = []
    bot_pockets: list[_PocketSpec] = []
    if pockets:
        for idx, p_raw in enumerate(pockets):
            side = str(p_raw.get("side", "top"))
            if side not in ("top", "bottom"):
                raise GeometryError("E_POCKET", f"pocket[{idx}] side must be 'top' or 'bottom', got {side!r}")
            p_depth = float(p_raw["depth"])
            if p_depth <= 0.0:
                raise GeometryError("E_POCKET", f"pocket[{idx}] depth must be positive")
            if p_depth >= depth - _POCKET_CLEARANCE_M:
                raise GeometryError(
                    "E_POCKET",
                    f"pocket[{idx}] depth ({p_depth}) must be < extrude depth - {_POCKET_CLEARANCE_M} ({depth - _POCKET_CLEARANCE_M:.6f})",
                )
            raw_p_pts = [(float(pt[0]), float(pt[1])) for pt in p_raw["profile"]]
            if len(raw_p_pts) > 256:
                raise GeometryError("E_LIMIT", f"pocket[{idx}] profile exceeds 256 points limit")

            p_ccw = list(validate_polygon_2d(raw_p_pts, f"pocket[{idx}]"))
            if signed_area_2d(p_ccw) < 0.0:
                p_ccw.reverse()
            p_fillet = float(p_raw.get("fillet", 0.0))
            p_fseg = int(p_raw.get("fillet_segments", 6))
            if p_fillet > 1e-12:
                p_ccw = fillet_closed_polygon(p_ccw, p_fillet, p_fseg)
                p_ccw = list(validate_polygon_2d(p_ccw, f"pocket[{idx}]"))
                if signed_area_2d(p_ccw) < 0.0:
                    p_ccw.reverse()
            p_cw = list(reversed(p_ccw))

            cap_outer_check = cap_bound_top if side == "top" else cap_bound_bot
            if polygons_touch_or_intersect(cap_outer_check, p_cw) or not all(
                point_strictly_in_polygon(pt, cap_outer_check) for pt in p_cw
            ):
                raise GeometryError(
                    "E_POCKET",
                    f"pocket[{idx}] on '{side}' does not lie strictly inside the cap boundary",
                )

            for h_idx, h in enumerate(norm_holes):
                if _polygons_overlap_2d(p_cw, h):
                    raise GeometryError("E_POCKET", f"pocket[{idx}] overlaps or touches hole[{h_idx}]")

            spec = _PocketSpec(cw=p_cw, ccw=p_ccw, depth=p_depth, side=side)
            if side == "top":
                for prev_idx, prev in enumerate(top_pockets):
                    if _polygons_overlap_2d(p_cw, prev.cw):
                        raise GeometryError("E_POCKET", f"top pocket[{idx}] overlaps or touches top pocket[{prev_idx}]")
                top_pockets.append(spec)
            else:
                for prev_idx, prev in enumerate(bot_pockets):
                    if _polygons_overlap_2d(p_cw, prev.cw):
                        raise GeometryError("E_POCKET", f"bottom pocket[{idx}] overlaps or touches bottom pocket[{prev_idx}]")
                bot_pockets.append(spec)

        for t_idx, tp in enumerate(top_pockets):
            for b_idx, bp in enumerate(bot_pockets):
                if _polygons_overlap_2d(tp.cw, bp.cw) and (tp.depth + bp.depth >= depth - _POCKET_CLEARANCE_M):
                    raise GeometryError(
                        "E_POCKET",
                        f"overlapping top pocket[{t_idx}] and bottom pocket[{b_idx}] combined depth "
                        f"({tp.depth + bp.depth:.6f}) must be < extrude depth - {_POCKET_CLEARANCE_M}",
                    )

    return _ExtrudePrepared(
        bot_outer=outer,
        top_outer=top_outer,
        norm_holes=norm_holes,
        top_pockets=top_pockets,
        bot_pockets=bot_pockets,
        bevel_width=bevel_width,
        bevel_segments=bevel_segments,
        has_mid_wall=has_mid_wall,
        depth=float(depth),
    )


def bounds_extrude(
    profile: list[list[float]] | list[tuple[float, float]],
    depth: float,
    holes: list[list[list[float]]] | None = None,
    fillet: float = 0.0,
    fillet_segments: int = 6,
    cap_bevel: dict[str, Any] | None = None,
    pockets: list[dict[str, Any]] | None = None,
    scale_end: float | list[float] | tuple[float, float] | None = None,
) -> Bounds:
    prep = _prepare_extrude(
        profile,
        depth,
        holes=holes,
        fillet=fillet,
        fillet_segments=fillet_segments,
        cap_bevel=cap_bevel,
        pockets=pockets,
        scale_end=scale_end,
    )
    all_pts = prep.bot_outer + prep.top_outer
    xs = [p[0] for p in all_pts]
    ys = [p[1] for p in all_pts]
    return Bounds(
        min=clean_vec3((min(xs), min(ys), 0.0), 6),
        max=clean_vec3((max(xs), max(ys), float(depth)), 6),
    )


def estimate_extrude_triangles(
    profile: list[list[float]] | list[tuple[float, float]],
    depth: float,
    holes: list[list[list[float]]] | None = None,
    fillet: float = 0.0,
    fillet_segments: int = 6,
    cap_bevel: dict[str, Any] | None = None,
    pockets: list[dict[str, Any]] | None = None,
    scale_end: float | list[float] | tuple[float, float] | None = None,
) -> int:
    prep = _prepare_extrude(
        profile,
        depth,
        holes=holes,
        fillet=fillet,
        fillet_segments=fillet_segments,
        cap_bevel=cap_bevel,
        pockets=pockets,
        scale_end=scale_end,
    )
    if prep.bevel_width > 0.0:
        bot_cap_outer = _offset_convex_ccw(
            prep.bot_outer, _compute_miters_ccw(prep.bot_outer), prep.bevel_width
        )
        top_cap_outer = _offset_convex_ccw(
            prep.top_outer, _compute_miters_ccw(prep.top_outer), prep.bevel_width
        )
        outer_wall_tris = 2 * len(prep.bot_outer) * (2 * prep.bevel_segments + (1 if prep.has_mid_wall else 0))
    else:
        bot_cap_outer = prep.bot_outer
        top_cap_outer = prep.top_outer
        outer_wall_tris = 2 * len(prep.bot_outer)

    bot_holes = prep.norm_holes + [p.cw for p in prep.bot_pockets]
    top_holes = prep.norm_holes + [p.cw for p in prep.top_pockets]
    _, bot_cap_tris = triangulate_polygon_with_holes(bot_cap_outer, bot_holes)
    _, top_cap_tris = triangulate_polygon_with_holes(top_cap_outer, top_holes)

    hole_wall_tris = 2 * sum(len(h) for h in prep.norm_holes)
    pocket_tris = 0
    for p in prep.top_pockets + prep.bot_pockets:
        _, f_tris = triangulate_polygon_with_holes(p.ccw, [])
        pocket_tris += len(f_tris) + 2 * len(p.cw)

    return len(bot_cap_tris) + len(top_cap_tris) + outer_wall_tris + hole_wall_tris + pocket_tris


def _lerp_poly(a: list[Vec2], b: list[Vec2], t: float) -> list[Vec2]:
    if t <= 0.0:
        return list(a)
    if t >= 1.0:
        return list(b)
    return [(pa[0] + t * (pb[0] - pa[0]), pa[1] + t * (pb[1] - pa[1])) for pa, pb in zip(a, b)]


def _append_ring_quads(faces: list[Tri], ring_a: list[int], ring_b: list[int]) -> None:
    n = len(ring_a)
    for i in range(n):
        a0 = ring_a[i]
        a1 = ring_a[(i + 1) % n]
        b0 = ring_b[i]
        b1 = ring_b[(i + 1) % n]
        faces.append((a0, a1, b1))
        faces.append((a0, b1, b0))


def build_extrude(
    profile: list[list[float]] | list[tuple[float, float]],
    depth: float,
    holes: list[list[list[float]]] | None = None,
    fillet: float = 0.0,
    fillet_segments: int = 6,
    crease_deg: float = 30.0,
    cap_bevel: dict[str, Any] | None = None,
    pockets: list[dict[str, Any]] | None = None,
    scale_end: float | list[float] | tuple[float, float] | None = None,
) -> MeshData:
    prep = _prepare_extrude(
        profile,
        depth,
        holes=holes,
        fillet=fillet,
        fillet_segments=fillet_segments,
        cap_bevel=cap_bevel,
        pockets=pockets,
        scale_end=scale_end,
    )

    vertices: list[Vec3] = []
    faces: list[Tri] = []
    n_outer = len(prep.bot_outer)
    bw = prep.bevel_width
    bseg = prep.bevel_segments
    d = prep.depth

    def _add_ring_2d(pts: list[Vec2], z_val: float) -> list[int]:
        start = len(vertices)
        for x, y in pts:
            vertices.append(clean_vec3((x, y, z_val)))
        return list(range(start, start + len(pts)))

    # Outer rings from z = 0 up to z = depth (bottom cap ring -> bottom bevel -> top bevel -> top cap ring)
    outer_rings: list[list[int]] = []
    if bw > 0.0:
        for k in range(bseg, 0, -1):
            theta = (0.5 * math.pi) * (k / bseg)
            dz = bw * (1.0 - math.sin(theta))
            dk = bw * (1.0 - math.cos(theta))
            base_poly = _lerp_poly(prep.bot_outer, prep.top_outer, dz / d)
            miters = _compute_miters_ccw(base_poly)
            outer_rings.append(_add_ring_2d(_offset_convex_ccw(base_poly, miters, dk), dz))

        # k = 0 bottom wall edge at z = bw
        wall_bot_poly = _lerp_poly(prep.bot_outer, prep.top_outer, bw / d)
        outer_rings.append(_add_ring_2d(wall_bot_poly, bw))

        if prep.has_mid_wall:
            wall_top_poly = _lerp_poly(prep.bot_outer, prep.top_outer, (d - bw) / d)
            outer_rings.append(_add_ring_2d(wall_top_poly, d - bw))

        for k in range(1, bseg + 1):
            theta = (0.5 * math.pi) * (k / bseg)
            dz = bw * (1.0 - math.sin(theta))
            z_ring = d - dz
            dk = bw * (1.0 - math.cos(theta))
            base_poly = _lerp_poly(prep.bot_outer, prep.top_outer, z_ring / d)
            miters = _compute_miters_ccw(base_poly)
            outer_rings.append(_add_ring_2d(_offset_convex_ccw(base_poly, miters, dk), z_ring))

        bot_cap_outer = _offset_convex_ccw(prep.bot_outer, _compute_miters_ccw(prep.bot_outer), bw)
        top_cap_outer = _offset_convex_ccw(prep.top_outer, _compute_miters_ccw(prep.top_outer), bw)
    else:
        outer_rings.append(_add_ring_2d(prep.bot_outer, 0.0))
        outer_rings.append(_add_ring_2d(prep.top_outer, d))
        bot_cap_outer = prep.bot_outer
        top_cap_outer = prep.top_outer

    for idx in range(len(outer_rings) - 1):
        _append_ring_quads(faces, outer_rings[idx], outer_rings[idx + 1])

    bot_outer_ring = outer_rings[0]
    top_outer_ring = outer_rings[-1]

    # Through-holes: shared between bottom & top caps
    hole_bot_rings: list[list[int]] = []
    hole_top_rings: list[list[int]] = []
    for h in prep.norm_holes:
        b_ring = _add_ring_2d(h, 0.0)
        t_ring = _add_ring_2d(h, d)
        hole_bot_rings.append(b_ring)
        hole_top_rings.append(t_ring)
        _append_ring_quads(faces, b_ring, t_ring)

    # Bottom pockets: rim at z = 0, walls upward to floor at z = p.depth
    bot_pocket_rim_rings: list[list[int]] = []
    for p in prep.bot_pockets:
        rim_cw = _add_ring_2d(p.cw, 0.0)
        flr_ccw = _add_ring_2d(p.ccw, p.depth)
        bot_pocket_rim_rings.append(rim_cw)

        flr_cw = list(reversed(flr_ccw))
        _append_ring_quads(faces, rim_cw, flr_cw)
        _, flr_tris = triangulate_polygon_with_holes(p.ccw, [])
        for a, b, c in flr_tris:
            faces.append((flr_ccw[a], flr_ccw[c], flr_ccw[b]))

    # Top pockets: rim at z = d, walls downward to floor at z = d - p.depth
    top_pocket_rim_rings: list[list[int]] = []
    for p in prep.top_pockets:
        rim_cw = _add_ring_2d(p.cw, d)
        flr_ccw = _add_ring_2d(p.ccw, d - p.depth)
        top_pocket_rim_rings.append(rim_cw)

        flr_cw = list(reversed(flr_ccw))
        _append_ring_quads(faces, flr_cw, rim_cw)
        _, flr_tris = triangulate_polygon_with_holes(p.ccw, [])
        for a, b, c in flr_tris:
            faces.append((flr_ccw[a], flr_ccw[b], flr_ccw[c]))

    # Bottom cap triangulation (outward normal = -Z -> reverse CCW tris)
    bot_holes_2d = prep.norm_holes + [p.cw for p in prep.bot_pockets]
    _, bot_cap_tris = triangulate_polygon_with_holes(bot_cap_outer, bot_holes_2d)
    bot_cap_map = list(bot_outer_ring)
    for r in hole_bot_rings:
        bot_cap_map.extend(r)
    for r in bot_pocket_rim_rings:
        bot_cap_map.extend(r)
    for a, b, c in bot_cap_tris:
        faces.append((bot_cap_map[a], bot_cap_map[c], bot_cap_map[b]))

    # Top cap triangulation (outward normal = +Z -> keep CCW tris)
    top_holes_2d = prep.norm_holes + [p.cw for p in prep.top_pockets]
    _, top_cap_tris = triangulate_polygon_with_holes(top_cap_outer, top_holes_2d)
    top_cap_map = list(top_outer_ring)
    for r in hole_top_rings:
        top_cap_map.extend(r)
    for r in top_pocket_rim_rings:
        top_cap_map.extend(r)
    for a, b, c in top_cap_tris:
        faces.append((top_cap_map[a], top_cap_map[b], top_cap_map[c]))

    del n_outer
    verts_t = tuple(vertices)
    faces_t = tuple(faces)
    return MeshData(
        vertices=verts_t,
        faces=faces_t,
        corner_normals=compute_corner_normals(verts_t, faces_t, crease_deg),
    )
