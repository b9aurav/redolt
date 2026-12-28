"""Shared pure-Python structured SDF math evaluator (mirrored identically in JS & Blender)."""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

Vec3 = tuple[float, float, float]


def _smin_quad(a: float, b: float, k: float) -> float:
    """Quadratic polynomial smooth minimum matching Inigo Quilez / JS sdf-eval."""
    if k <= 1e-12:
        return a if a < b else b
    diff = abs(a - b)
    if diff >= k:
        return a if a < b else b
    h = (k - diff) / k
    m = a if a < b else b
    return m - h * h * k * 0.25


def _inverse_transform_point(
    x: float,
    y: float,
    z: float,
    translate: Sequence[float] | None,
    rotate_deg: Sequence[float] | None,
    scale: Sequence[float] | None,
) -> tuple[float, float, float, float]:
    """Applies inverse of (scale -> extrinsic XYZ rotate -> translate) and returns (lx, ly, lz, scale_factor)."""
    px = x - float(translate[0]) if translate is not None else x
    py = y - float(translate[1]) if translate is not None else y
    pz = z - float(translate[2]) if translate is not None else z

    if rotate_deg is not None:
        rx = -math.radians(float(rotate_deg[0]))
        ry = -math.radians(float(rotate_deg[1]))
        rz = -math.radians(float(rotate_deg[2]))
        if rz != 0.0:
            cz, sz = math.cos(rz), math.sin(rz)
            px, py = px * cz - py * sz, px * sz + py * cz
        if ry != 0.0:
            cy, sy = math.cos(ry), math.sin(ry)
            px, pz = px * cy + pz * sy, -px * sy + pz * cy
        if rx != 0.0:
            cx, sx = math.cos(rx), math.sin(rx)
            py, pz = py * cx - pz * sx, py * sx + pz * cx

    scale_factor = 1.0
    if scale is not None:
        sx = float(scale[0])
        sy = float(scale[1])
        sz = float(scale[2])
        px /= sx
        py /= sy
        pz /= sz
        scale_factor = min(abs(sx), abs(sy), abs(sz))

    return px, py, pz, scale_factor


def eval_sdf(node: Mapping[str, Any], x: float, y: float, z: float) -> float:
    """Evaluates a structured SDF op tree at world point `(x, y, z)`.

    Negative values are inside the solid; positive values are outside.
    """
    lx, ly, lz, scale_factor = _inverse_transform_point(
        float(x),
        float(y),
        float(z),
        node.get("translate"),
        node.get("rotate_deg"),
        node.get("scale"),
    )

    op = str(node["op"])
    if op == "sphere":
        r = float(node["radius"])
        d = math.sqrt(lx * lx + ly * ly + lz * lz) - r
        return d * scale_factor

    if op == "box":
        sz = node["size"]
        r = float(node.get("radius") or 0.0)
        hx = 0.5 * float(sz[0]) - r
        hy = 0.5 * float(sz[1]) - r
        hz = 0.5 * float(sz[2]) - r
        qx = abs(lx) - hx
        qy = abs(ly) - hy
        qz = abs(lz) - hz
        ox = qx if qx > 0.0 else 0.0
        oy = qy if qy > 0.0 else 0.0
        oz = qz if qz > 0.0 else 0.0
        inside = min(max(qx, max(qy, qz)), 0.0)
        d = math.sqrt(ox * ox + oy * oy + oz * oz) + inside - r
        return d * scale_factor

    if op == "cylinder":
        r = float(node["radius"])
        h = float(node["height"])
        dx = math.hypot(lx, ly) - r
        dy = abs(lz) - 0.5 * h
        ox = dx if dx > 0.0 else 0.0
        oy = dy if dy > 0.0 else 0.0
        d = min(max(dx, dy), 0.0) + math.hypot(ox, oy)
        return d * scale_factor

    if op == "capsule":
        r = float(node["radius"])
        if "a" in node and node["a"] is not None and "b" in node and node["b"] is not None:
            ax, ay, az = float(node["a"][0]), float(node["a"][1]), float(node["a"][2])
            bx, by, bz = float(node["b"][0]), float(node["b"][1]), float(node["b"][2])
        else:
            half_h = 0.5 * float(node.get("height") or 0.0)
            ax, ay, az = 0.0, 0.0, -half_h
            bx, by, bz = 0.0, 0.0, half_h
        pax, pay, paz = lx - ax, ly - ay, lz - az
        bax, bay, baz = bx - ax, by - ay, bz - az
        ba2 = bax * bax + bay * bay + baz * baz
        if ba2 <= 1e-18:
            d = math.sqrt(pax * pax + pay * pay + paz * paz) - r
        else:
            t = (pax * bax + pay * bay + paz * baz) / ba2
            if t < 0.0:
                t = 0.0
            elif t > 1.0:
                t = 1.0
            rx, ry, rz = pax - bax * t, pay - bay * t, paz - baz * t
            d = math.sqrt(rx * rx + ry * ry + rz * rz) - r
        return d * scale_factor

    children = node["children"]
    k = float(node.get("k") if node.get("k") is not None else 0.05)
    acc = eval_sdf(children[0], lx, ly, lz)
    if op == "smooth_union":
        for child in children[1:]:
            acc = _smin_quad(acc, eval_sdf(child, lx, ly, lz), k)
        return acc * scale_factor
    if op == "smooth_subtract":
        for child in children[1:]:
            b_val = eval_sdf(child, lx, ly, lz)
            acc = -_smin_quad(-acc, b_val, k)
        return acc * scale_factor
    if op == "smooth_intersect":
        for child in children[1:]:
            b_val = eval_sdf(child, lx, ly, lz)
            acc = -_smin_quad(-acc, -b_val, k)
        return acc * scale_factor

    raise ValueError(f"Unsupported SDF op: {op!r}")
