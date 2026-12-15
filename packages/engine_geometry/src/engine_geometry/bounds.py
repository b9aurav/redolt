from __future__ import annotations

from typing import Any

from .cone import bounds_cone
from .cylinder import bounds_cylinder
from .extrude import bounds_extrude
from .modifiers import bounds_with_modifiers
from .revolve import bounds_revolve
from .rounded_box import bounds_rounded_box
from .types import Bounds, GeometryError


def compute_bounds(op: str, args: dict, modifiers: dict[str, Any] | None = None) -> Bounds:
    if op == "rounded_box":
        base = bounds_rounded_box(tuple(args["size"]))
    elif op == "cylinder":
        base = bounds_cylinder(
            float(args["radius"]),
            float(args["height"]),
            int(args.get("segments", 32)),
            args.get("cap_bevel"),
        )
    elif op == "cone":
        base = bounds_cone(
            float(args["radius"]),
            float(args["height"]),
            float(args.get("top_radius", 0.0)),
            int(args.get("segments", 32)),
            args.get("cap_bevel"),
        )
    elif op == "revolve":
        base = bounds_revolve(
            args["profile"],
            int(args.get("segments", 32)),
            float(args.get("fillet", 0.0)),
            int(args.get("fillet_segments", 6)),
        )
    elif op == "extrude":
        base = bounds_extrude(
            args["profile"],
            float(args["depth"]),
            args.get("holes"),
            float(args.get("fillet", 0.0)),
            int(args.get("fillet_segments", 6)),
            cap_bevel=args.get("cap_bevel"),
            pockets=args.get("pockets"),
            scale_end=args.get("scale_end"),
        )
    else:
        raise GeometryError("E_UNKNOWN_OP", f"unknown op '{op}'")

    return bounds_with_modifiers(base, modifiers)
