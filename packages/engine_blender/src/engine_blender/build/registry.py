"""Stage 2 registry mapping IR geometry kinds and track channels to executor handlers."""

from __future__ import annotations

from typing import Any, Callable
from .errors import EngineBlenderError
from .primitives import create_primitive_mesh

SUPPORTED_GEOMETRY_KINDS: tuple[str, ...] = (
    "group",
    "primitive",
    "asset",
)

SUPPORTED_CHANNELS: tuple[str, ...] = (
    "location.x",
    "location.y",
    "location.z",
    "rotation_euler.x",
    "rotation_euler.y",
    "rotation_euler.z",
    "scale.x",
    "scale.y",
    "scale.z",
    "deform.bend.angle",
    "material.color.r",
    "material.color.g",
    "material.color.b",
)


def build_group_object(node: dict[str, Any]):
    """Builds an Empty object for an IR `group` node."""
    import bpy

    return bpy.data.objects.new(node["id"], None)


def build_primitive_object(node: dict[str, Any]):
    """Builds a Mesh object for an IR `primitive` node."""
    import bpy

    geom = node["geometry"]
    mesh = create_primitive_mesh(
        name=f"{node['id']}_mesh",
        shape=geom["shape"],
        size=geom["size"],
        segments=int(geom["segments"]),
        src=node.get("src"),
    )
    return bpy.data.objects.new(node["id"], mesh)


def build_asset_object(node: dict[str, Any]):
    """Placeholder until M6 asset import is implemented."""
    raise EngineBlenderError(
        "X_ASSET_IMPORT_FAILED",
        f"Asset import is not implemented yet for node '{node['id']}'",
        src=node.get("src"),
    )


GEOMETRY_BUILDERS: dict[str, Callable[[dict[str, Any]], Any]] = {
    "group": build_group_object,
    "primitive": build_primitive_object,
    "asset": build_asset_object,
}
