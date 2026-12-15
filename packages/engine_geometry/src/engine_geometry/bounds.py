from __future__ import annotations

from .cone import bounds_cone
from .cylinder import bounds_cylinder
from .rounded_box import bounds_rounded_box
from .types import Bounds, GeometryError


def compute_bounds(op: str, args: dict) -> Bounds:
    if op == "rounded_box":
        return bounds_rounded_box(tuple(args["size"]))
    if op == "cylinder":
        return bounds_cylinder(
            float(args["radius"]),
            float(args["height"]),
            int(args.get("segments", 32)),
            args.get("cap_bevel"),
        )
    if op == "cone":
        return bounds_cone(
            float(args["radius"]),
            float(args["height"]),
            float(args.get("top_radius", 0.0)),
            int(args.get("segments", 32)),
            args.get("cap_bevel"),
        )
    raise GeometryError("E_UNKNOWN_OP", f"unknown op '{op}'")
