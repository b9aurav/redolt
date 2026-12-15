from __future__ import annotations

from typing import Any

from .cone import estimate_cone_triangles
from .cylinder import estimate_cylinder_triangles
from .extrude import estimate_extrude_triangles
from .loft import estimate_loft_triangles
from .revolve import estimate_revolve_triangles
from .rounded_box import estimate_rounded_box_triangles
from .sdf import estimate_sdf_triangles
from .tube import estimate_tube_triangles
from .types import GeometryError


def estimate_triangles(op: str, args: dict, modifiers: dict[str, Any] | None = None) -> int:
    if op == "rounded_box":
        count = estimate_rounded_box_triangles(
            tuple(args["size"]),
            float(args.get("radius", 0.0)),
            int(args.get("fillet_segments", 6)),
        )
    elif op == "cylinder":
        count = estimate_cylinder_triangles(
            float(args["radius"]),
            float(args["height"]),
            int(args.get("segments", 32)),
            args.get("cap_bevel"),
        )
    elif op == "cone":
        count = estimate_cone_triangles(
            float(args["radius"]),
            float(args["height"]),
            float(args.get("top_radius", 0.0)),
            int(args.get("segments", 32)),
            args.get("cap_bevel"),
        )
    elif op == "revolve":
        count = estimate_revolve_triangles(
            args["profile"],
            int(args.get("segments", 32)),
            float(args.get("fillet", 0.0)),
            int(args.get("fillet_segments", 6)),
        )
    elif op == "extrude":
        count = estimate_extrude_triangles(
            args["profile"],
            float(args["depth"]),
            args.get("holes"),
            float(args.get("fillet", 0.0)),
            int(args.get("fillet_segments", 6)),
            cap_bevel=args.get("cap_bevel"),
            pockets=args.get("pockets"),
            scale_end=args.get("scale_end"),
        )
    elif op == "tube":
        count = estimate_tube_triangles(
            args["path"],
            radius=args.get("radius"),
            radii=args.get("radii"),
            segments=int(args.get("segments", 16)),
            path_segments=int(args.get("path_segments", 8)),
            cap=str(args.get("cap", "flat")),
        )
    elif op == "loft":
        count = estimate_loft_triangles(
            args["sections"],
            twist_deg=float(args.get("twist_deg", 0.0)),
        )
    elif op == "sdf":
        count = estimate_sdf_triangles(
            args["shapes"],
            blend=float(args.get("blend", 0.02)),
            grid=args.get("grid"),
            subtract=args.get("subtract"),
        )
    else:
        raise GeometryError("E_UNKNOWN_OP", f"unknown op '{op}'")

    if modifiers:
        mirror = modifiers.get("mirror")
        if mirror is not None:
            # Upper-bound / exact when no coplanar seam faces are dropped
            count *= 2
        array = modifiers.get("array")
        if array is not None:
            ac = int(array["count"])
            if ac < 1 or ac > 256:
                raise GeometryError("E_LIMIT", f"array.count {ac} must be between 1 and 256")
            count *= ac
    return count
