from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class MeshRecipeBounds(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min: tuple[float, float, float]
    max: tuple[float, float, float]


class MeshRecipeModifiers(BaseModel):
    model_config = ConfigDict(extra="forbid")

    orient: str | dict[str, Any] | None = None
    rotate_deg: tuple[float, float, float] | None = None
    mirror: dict[str, Any] | None = None
    array: dict[str, Any] | None = None


class MeshRecipeGeometry(BaseModel):
    """IR geometry payload for a parametric model part (ARCHITECTURE.md Section 28.8)."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["mesh_recipe"] = "mesh_recipe"
    model: str = Field(..., pattern=r"^[a-z][a-z0-9_]*$")
    model_version: str = Field(
        ..., pattern=r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$"
    )
    part: str = Field(..., pattern=r"^[a-z][a-z0-9_]*$")
    op: str = Field(..., min_length=1)
    args: dict[str, Any]
    modifiers: MeshRecipeModifiers = Field(default_factory=MeshRecipeModifiers)
    kernel_version: str = Field(
        ..., pattern=r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$"
    )
    recipe_hash: str = Field(..., pattern=r"^sha256:[0-9a-f]{64}$")
    bounds: MeshRecipeBounds
    triangles: int = Field(..., ge=1)

    @field_validator("bounds")
    @classmethod
    def _validate_bounds_order(cls, v: MeshRecipeBounds) -> MeshRecipeBounds:
        for lo, hi in zip(v.min, v.max):
            if lo > hi + 1e-9:
                raise ValueError(f"bounds.min {v.min} exceeds bounds.max {v.max}")
        return v


def validate_custom_anchors(anchors: dict[str, list[float]] | None) -> dict[str, tuple[float, float, float]] | None:
    """Validate optional custom anchors dict on a root group IR node."""
    if anchors is None:
        return None
    out: dict[str, tuple[float, float, float]] = {}
    for name, coords in anchors.items():
        if len(coords) != 3:
            raise ValueError(f"anchor '{name}' must have 3 coordinates")
        out[name] = (float(coords[0]), float(coords[1]), float(coords[2]))
    return out
