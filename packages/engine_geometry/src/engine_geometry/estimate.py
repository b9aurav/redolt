from __future__ import annotations

from .cone import estimate_cone_triangles
from .cylinder import estimate_cylinder_triangles
from .extrude import estimate_extrude_triangles
from .revolve import estimate_revolve_triangles
from .rounded_box import estimate_rounded_box_triangles
from .types import GeometryError


def estimate_triangles(op: str, args: dict) -> int:
    if op == "rounded_box":
        return estimate_rounded_box_triangles(
            tuple(args["size"]),
            float(args.get("radius", 0.0)),
            int(args.get("fillet_segments", 6)),
        )
    if op == "cylinder":
        return estimate_cylinder_triangles(
            float(args["radius"]),
            float(args["height"]),
            int(args.get("segments", 32)),
            args.get("cap_bevel"),
        )
    if op == "cone":
        return estimate_cone_triangles(
            float(args["radius"]),
            float(args["height"]),
            float(args.get("top_radius", 0.0)),
            int(args.get("segments", 32)),
            args.get("cap_bevel"),
        )
    if op == "revolve":
        return estimate_revolve_triangles(
            args["profile"],
            int(args.get("segments", 32)),
            float(args.get("fillet", 0.0)),
            int(args.get("fillet_segments", 6)),
        )
    if op == "extrude":
        return estimate_extrude_triangles(
            args["profile"],
            float(args["depth"]),
            args.get("holes"),
            float(args.get("fillet", 0.0)),
            int(args.get("fillet_segments", 6)),
        )
    raise GeometryError("E_UNKNOWN_OP", f"unknown op '{op}'")
