from __future__ import annotations

from .bounds import compute_bounds
from .cone import build_cone
from .cylinder import build_cylinder
from .estimate import estimate_triangles
from .extrude import build_extrude
from .revolve import build_revolve
from .rounded_box import build_rounded_box
from .types import Bounds, GeometryError, MeshData
from .verify import verify_mesh

KERNEL_VERSION = "0.1.0"


def build_mesh(op: str, args: dict) -> MeshData:
    crease_deg = float(args.get("crease_deg", 30.0))
    if op == "rounded_box":
        return build_rounded_box(
            tuple(args["size"]),
            float(args.get("radius", 0.0)),
            int(args.get("fillet_segments", 6)),
            crease_deg,
        )
    if op == "cylinder":
        return build_cylinder(
            float(args["radius"]),
            float(args["height"]),
            int(args.get("segments", 32)),
            args.get("cap_bevel"),
            crease_deg,
        )
    if op == "cone":
        return build_cone(
            float(args["radius"]),
            float(args["height"]),
            float(args.get("top_radius", 0.0)),
            int(args.get("segments", 32)),
            args.get("cap_bevel"),
            crease_deg,
        )
    if op == "revolve":
        return build_revolve(
            args["profile"],
            int(args.get("segments", 32)),
            float(args.get("fillet", 0.0)),
            int(args.get("fillet_segments", 6)),
            crease_deg,
        )
    if op == "extrude":
        return build_extrude(
            args["profile"],
            float(args["depth"]),
            args.get("holes"),
            float(args.get("fillet", 0.0)),
            int(args.get("fillet_segments", 6)),
            crease_deg,
        )
    raise GeometryError("E_UNKNOWN_OP", f"unknown op '{op}'")


__all__ = [
    "KERNEL_VERSION",
    "Bounds",
    "GeometryError",
    "MeshData",
    "build_mesh",
    "compute_bounds",
    "estimate_triangles",
    "verify_mesh",
]
