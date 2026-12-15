from __future__ import annotations

from typing import Any

from .bounds import compute_bounds
from .cache import MeshCache, mesh_digest
from .cone import build_cone
from .cylinder import build_cylinder
from .estimate import estimate_triangles
from .extrude import build_extrude
from .modifiers import apply_array, apply_mirror, apply_modifiers, apply_orient, apply_rotate_deg
from .revolve import build_revolve
from .rounded_box import build_rounded_box
from .types import Bounds, GeometryError, MeshData
from .verify import verify_mesh

KERNEL_VERSION = "0.1.0"


def build_mesh(op: str, args: dict, modifiers: dict[str, Any] | None = None) -> MeshData:
    crease_deg = float(args.get("crease_deg", 30.0))
    if op == "rounded_box":
        mesh = build_rounded_box(
            tuple(args["size"]),
            float(args.get("radius", 0.0)),
            int(args.get("fillet_segments", 6)),
            crease_deg,
        )
    elif op == "cylinder":
        mesh = build_cylinder(
            float(args["radius"]),
            float(args["height"]),
            int(args.get("segments", 32)),
            args.get("cap_bevel"),
            crease_deg,
        )
    elif op == "cone":
        mesh = build_cone(
            float(args["radius"]),
            float(args["height"]),
            float(args.get("top_radius", 0.0)),
            int(args.get("segments", 32)),
            args.get("cap_bevel"),
            crease_deg,
        )
    elif op == "revolve":
        mesh = build_revolve(
            args["profile"],
            int(args.get("segments", 32)),
            float(args.get("fillet", 0.0)),
            int(args.get("fillet_segments", 6)),
            crease_deg,
        )
    elif op == "extrude":
        mesh = build_extrude(
            args["profile"],
            float(args["depth"]),
            args.get("holes"),
            float(args.get("fillet", 0.0)),
            int(args.get("fillet_segments", 6)),
            crease_deg,
            cap_bevel=args.get("cap_bevel"),
            pockets=args.get("pockets"),
            scale_end=args.get("scale_end"),
        )
    else:
        raise GeometryError("E_UNKNOWN_OP", f"unknown op '{op}'")

    return apply_modifiers(mesh, modifiers, crease_deg=crease_deg)


__all__ = [
    "KERNEL_VERSION",
    "Bounds",
    "GeometryError",
    "MeshCache",
    "MeshData",
    "apply_array",
    "apply_mirror",
    "apply_modifiers",
    "apply_orient",
    "apply_rotate_deg",
    "build_mesh",
    "compute_bounds",
    "estimate_triangles",
    "mesh_digest",
    "verify_mesh",
]
