"""Pydantic v2 models for the explicit intermediate representation (`scene_ir.json`)."""

from __future__ import annotations

from typing import Annotated, Any, Literal, Optional, Union
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from .geometry_ir import (
    CsgGeometryIR,
    ExtrudeGeometryIR,
    GeometryIRValidationError,
    LatheGeometryIR,
    MeshGeometryIR,
    SdfGeometryIR,
    clamp_sdf_edge_length,
    clamp_segments,
    lower_tube_to_mesh_ir,
    normalize_sdf_bounds,
    validate_and_lower_geometry,
    validate_asset_src,
)
from .mesh_recipe import MeshRecipeBounds, MeshRecipeGeometry, MeshRecipeModifiers


ID_PATTERN = r"^[a-z][a-z0-9_.]*$"
ANCHOR_NAME_PATTERN = r"^[a-z][a-z0-9_]*$"
SEMVER_PATTERN = r"^\d+\.\d+\.\d+$"

AnchorName = Literal[
    "top",
    "bottom",
    "left_edge",
    "right_edge",
    "front_edge",
    "back_edge",
    "center",
]

FixedChannelName = Literal[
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
    "camera.lens_mm",
]
ChannelName = Union[
    FixedChannelName,
    Annotated[str, Field(pattern=r"^shape_key\.[^\s]+$")],
]

EasingName = Literal[
    "linear",
    "ease_in",
    "ease_out",
    "ease_in_out",
    "step",
]

RotationOrder = Literal["XYZ", "XZY", "YXZ", "YZX", "ZXY", "ZYX"]
DecalFacing = Literal["+z", "-z", "+x", "-x", "+y", "-y"]
LightShape = Literal["SQUARE", "RECTANGLE", "DISK", "ELLIPSE"]


def round_ir_float(val: float) -> float:
    """Rounds IR floats to 6 decimal places and normalizes -0.0 to 0.0."""
    r = round(float(val), 6)
    return 0.0 if r == 0.0 else r


def _round_vec3(v: tuple[float, float, float]) -> tuple[float, float, float]:
    return (round_ir_float(v[0]), round_ir_float(v[1]), round_ir_float(v[2]))


def _round_vec4(v: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    return (
        round_ir_float(v[0]),
        round_ir_float(v[1]),
        round_ir_float(v[2]),
        round_ir_float(v[3]),
    )


class StrictIRModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProducerInfo(StrictIRModel):
    name: Literal["engine-core"] = "engine-core"
    version: str = Field(..., pattern=SEMVER_PATTERN)


class SourceInfo(StrictIRModel):
    entry: str = Field(..., min_length=1)
    sha256: str = Field(..., min_length=1)


class CanonicalSpec(StrictIRModel):
    up: Literal["Z"] = "Z"
    handedness: Literal["right"] = "right"
    unit: Literal["m"] = "m"
    angle: Literal["rad"] = "rad"
    rotation_order: Literal["XYZ"] = "XYZ"
    frame_base: Literal[0] = 0


class VideoIR(StrictIRModel):
    fps: int = Field(..., ge=1)
    width: int = Field(..., ge=1)
    height: int = Field(..., ge=1)
    frame_start: int = Field(default=0, ge=0)
    frame_end: int = Field(..., ge=0)

    @model_validator(mode="after")
    def _check_frame_order(self) -> "VideoIR":
        if self.frame_end < self.frame_start:
            raise ValueError("video.frame_end must be >= video.frame_start")
        return self


class AssetIR(StrictIRModel):
    id: str = Field(..., pattern=ID_PATTERN)
    path: str = Field(..., min_length=1)
    sha256: str = Field(..., min_length=1)


class SourceLoc(StrictIRModel):
    file: str = Field(..., min_length=1)
    line: int = Field(..., ge=1)
    column: int = Field(..., ge=1)
    yaml_path: str = Field(..., min_length=1)


class AttachIR(StrictIRModel):
    to: str = Field(..., pattern=ID_PATTERN)
    anchor: str = Field(..., pattern=ANCHOR_NAME_PATTERN)
    mode: Literal["rigid"] = "rigid"


class GroupGeometry(StrictIRModel):
    kind: Literal["group"] = "group"


class PrimitiveGeometry(StrictIRModel):
    kind: Literal["primitive"] = "primitive"
    shape: Literal["box", "sphere", "cylinder", "cone"]
    size: tuple[float, float, float]
    segments: int = Field(..., ge=1)

    @field_validator("size")
    @classmethod
    def _validate_size(cls, v: tuple[float, float, float]) -> tuple[float, float, float]:
        if any(s <= 0.0 for s in v):
            raise ValueError("primitive size extents must be > 0")
        return _round_vec3(v)


class AssetGeometry(StrictIRModel):
    kind: Literal["asset"] = "asset"
    asset_id: Optional[str] = Field(default=None, pattern=ID_PATTERN)
    src: Optional[str] = None
    fit_height: Optional[float] = Field(default=None, gt=0.0)
    pivot: Optional[Literal["bottom_center", "center", "origin"]] = None
    shape_keys: Optional[dict[str, float]] = None
    material_overrides: Optional[dict[str, "MaterialIR"]] = None

    @field_validator("src")
    @classmethod
    def _check_src(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        return validate_asset_src(v, node_id="<asset>", field_path="geometry.src")

    @field_validator("fit_height")
    @classmethod
    def _round_fit_height(cls, v: Optional[float]) -> Optional[float]:
        return round_ir_float(v) if v is not None else None

    @field_validator("shape_keys")
    @classmethod
    def _round_shape_keys(cls, v: Optional[dict[str, float]]) -> Optional[dict[str, float]]:
        if v is None:
            return None
        return {k: round_ir_float(val) for k, val in v.items()}

    @model_validator(mode="after")
    def _require_asset_ref(self) -> "AssetGeometry":
        if self.asset_id is None and self.src is None:
            raise ValueError("asset geometry requires either 'asset_id' or 'src'")
        return self


class CameraDofIR(StrictIRModel):
    focus_on: str = Field(..., pattern=ID_PATTERN)
    fstop: float = Field(..., gt=0.0)

    @field_validator("fstop")
    @classmethod
    def _round_fstop(cls, v: float) -> float:
        return round_ir_float(v)


class CameraGeometry(StrictIRModel):
    kind: Literal["camera"] = "camera"
    lens_mm: float = Field(..., gt=0.0)
    sensor_width_mm: float = Field(..., gt=0.0)
    clip_start_m: Optional[float] = Field(default=None, gt=0.0)
    clip_end_m: Optional[float] = Field(default=None, gt=0.0)
    dof: Optional[CameraDofIR] = None

    @field_validator("lens_mm", "sensor_width_mm", "clip_start_m", "clip_end_m")
    @classmethod
    def _round_cam_geom_scalars(cls, v: Optional[float]) -> Optional[float]:
        return round_ir_float(v) if v is not None else None

    @model_validator(mode="after")
    def _check_clip_range(self) -> "CameraGeometry":
        if self.clip_start_m is not None and self.clip_end_m is not None and self.clip_end_m <= self.clip_start_m:
            raise ValueError("camera clip_end_m must be > clip_start_m")
        return self


class TextGeometry(StrictIRModel):
    kind: Literal["text"] = "text"
    text: str = Field(..., min_length=1)
    font_asset: Optional[str] = Field(default=None, pattern=ID_PATTERN)
    size_m: float = Field(default=0.5, gt=0.0)
    extrude_m: float = Field(default=0.02, ge=0.0)
    align: Literal["left", "center", "right"] = "center"

    @field_validator("size_m", "extrude_m")
    @classmethod
    def _round_text_scalars(cls, v: float) -> float:
        return round_ir_float(v)


class DecalGeometry(StrictIRModel):
    kind: Literal["decal"] = "decal"
    asset_id: str = Field(..., pattern=ID_PATTERN)
    size: tuple[float, float]
    facing: DecalFacing = "+z"
    emission_strength: float = Field(default=0.0, ge=0.0)
    roughness: float = Field(default=0.5, ge=0.0, le=1.0)

    @field_validator("size")
    @classmethod
    def _validate_size(cls, v: tuple[float, float]) -> tuple[float, float]:
        if any(s <= 0.0 for s in v):
            raise ValueError("decal size extents must be > 0")
        return (round_ir_float(v[0]), round_ir_float(v[1]))

    @field_validator("emission_strength", "roughness")
    @classmethod
    def _round_decal_scalars(cls, v: float) -> float:
        return round_ir_float(v)


class BooleanOperandIR(StrictIRModel):
    op: str = Field(..., min_length=1)
    args: dict[str, Any]
    modifiers: MeshRecipeModifiers = Field(default_factory=MeshRecipeModifiers)
    offset: tuple[float, float] = (0.0, 0.0)
    elevation: float = 0.0
    bounds: MeshRecipeBounds

    @field_validator("offset")
    @classmethod
    def _round_op_offset(cls, v: tuple[float, float]) -> tuple[float, float]:
        return (round_ir_float(v[0]), round_ir_float(v[1]))

    @field_validator("elevation")
    @classmethod
    def _round_op_elev(cls, v: float) -> float:
        return round_ir_float(v)


class BooleanGeometry(StrictIRModel):
    kind: Literal["boolean"] = "boolean"
    op: Literal["difference"] = "difference"
    source: BooleanOperandIR
    cutters: list[BooleanOperandIR] = Field(..., min_length=1)
    kernel_version: str = Field(..., pattern=SEMVER_PATTERN)
    recipe_hash: str = Field(..., pattern=r"^sha256:[0-9a-f]{64}$")
    bounds: MeshRecipeBounds


GeometryIR = Annotated[
    Union[
        GroupGeometry,
        PrimitiveGeometry,
        AssetGeometry,
        CameraGeometry,
        TextGeometry,
        MeshRecipeGeometry,
        DecalGeometry,
        BooleanGeometry,
        ExtrudeGeometryIR,
        LatheGeometryIR,
        MeshGeometryIR,
        CsgGeometryIR,
        SdfGeometryIR,
    ],
    Field(discriminator="kind"),
]


class EmissionIR(StrictIRModel):
    color: tuple[float, float, float]
    strength: float = Field(default=1.0, ge=0.0)

    @field_validator("color")
    @classmethod
    def _validate_rgb(cls, v: tuple[float, float, float]) -> tuple[float, float, float]:
        if any(c < 0.0 or c > 1.0 for c in v):
            raise ValueError("emission.color linear RGB components must be in [0.0, 1.0]")
        return _round_vec3(v)

    @field_validator("strength")
    @classmethod
    def _round_strength(cls, v: float) -> float:
        return round_ir_float(v)


class RoughnessVariationIR(StrictIRModel):
    amount: float = Field(..., ge=0.0, le=1.0)
    scale: float = Field(default=5.0, gt=0.0)
    seed: int = 0

    @field_validator("amount", "scale")
    @classmethod
    def _round_vals(cls, v: float) -> float:
        return round_ir_float(v)


class BumpIR(StrictIRModel):
    strength: float = Field(default=0.1, ge=0.0, le=1.0)
    scale: float = Field(default=10.0, gt=0.0)
    seed: int = 0

    @field_validator("strength", "scale")
    @classmethod
    def _round_bump_vals(cls, v: float) -> float:
        return round_ir_float(v)


class MaterialIR(StrictIRModel):
    color: tuple[float, float, float, float]
    roughness: float = Field(default=0.5, ge=0.0, le=1.0)
    metallic: float = Field(default=0.0, ge=0.0, le=1.0)
    emission: Optional[EmissionIR] = None
    transmission: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    ior: Optional[float] = Field(default=None, ge=1.0, le=3.0)
    roughness_variation: Optional[RoughnessVariationIR] = None
    anisotropy: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    anisotropy_rotation: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    clearcoat: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    clearcoat_roughness: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    sheen: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    subsurface: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    bump: Optional[BumpIR] = None

    @field_validator("color")
    @classmethod
    def _validate_rgba(cls, v: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
        if any(c < 0.0 or c > 1.0 for c in v):
            raise ValueError("material.color linear RGBA components must be in [0.0, 1.0]")
        return _round_vec4(v)

    @field_validator("roughness", "metallic")
    @classmethod
    def _round_scalar(cls, v: float) -> float:
        return round_ir_float(v)

    @field_validator(
        "transmission",
        "ior",
        "anisotropy",
        "anisotropy_rotation",
        "clearcoat",
        "clearcoat_roughness",
        "sheen",
        "subsurface",
    )
    @classmethod
    def _round_opt_scalar(cls, v: Optional[float]) -> Optional[float]:
        return round_ir_float(v) if v is not None else None


class BevelIR(StrictIRModel):
    width_m: float = Field(..., gt=0.0)
    segments: int = Field(default=2, ge=1, le=8)
    angle_limit_rad: float = Field(default=0.523599, gt=0.0, le=3.141593)
    clamp_overlap: bool = True

    @field_validator("width_m", "angle_limit_rad")
    @classmethod
    def _round_bevel_scalars(cls, v: float) -> float:
        return round_ir_float(v)


class ShadingIR(StrictIRModel):
    smooth: bool = False
    bevel: Optional[BevelIR] = None


class BendDeformIR(StrictIRModel):
    axis: Literal["X", "Y", "Z"]
    angle: float = 0.0
    pivot: tuple[float, float, float]
    limit: Optional[tuple[float, float]] = None

    @field_validator("angle")
    @classmethod
    def _round_angle(cls, v: float) -> float:
        return round_ir_float(v)

    @field_validator("pivot")
    @classmethod
    def _round_pivot(cls, v: tuple[float, float, float]) -> tuple[float, float, float]:
        return _round_vec3(v)

    @field_validator("limit")
    @classmethod
    def _round_limit(cls, v: Optional[tuple[float, float]]) -> Optional[tuple[float, float]]:
        if v is None:
            return None
        return (round_ir_float(v[0]), round_ir_float(v[1]))


class DeformIR(StrictIRModel):
    bend: Optional[BendDeformIR] = None


class PreSubdivideIR(StrictIRModel):
    levels: int = Field(..., ge=1, le=4)
    mode: Literal["SIMPLE"] = "SIMPLE"


class TransformIR(StrictIRModel):
    location: tuple[float, float, float] = (0.0, 0.0, 0.0)
    rotation_euler: tuple[float, float, float] = (0.0, 0.0, 0.0)
    rotation_order: RotationOrder = "XYZ"
    scale: tuple[float, float, float] = (1.0, 1.0, 1.0)

    @field_validator("location", "rotation_euler", "scale")
    @classmethod
    def _round_vecs(cls, v: tuple[float, float, float]) -> tuple[float, float, float]:
        return _round_vec3(v)


class ObjectNodeIR(StrictIRModel):
    id: str = Field(..., pattern=ID_PATTERN)
    src: SourceLoc
    parent: Optional[str] = Field(default=None, pattern=ID_PATTERN)
    attach: Optional[AttachIR] = None
    pivot: Optional[tuple[float, float, float]] = None
    pre_subdivide: Optional[PreSubdivideIR] = None
    geometry: GeometryIR
    track_to: Optional[str] = Field(default=None, pattern=ID_PATTERN)
    material: Optional[MaterialIR] = None
    shading: Optional[ShadingIR] = None
    deform: DeformIR = Field(default_factory=DeformIR)
    transform: TransformIR = Field(default_factory=TransformIR)
    anchors: Optional[dict[str, tuple[float, float, float]]] = None

    @field_validator("pivot")
    @classmethod
    def _round_node_pivot(cls, v: Optional[tuple[float, float, float]]) -> Optional[tuple[float, float, float]]:
        return _round_vec3(v) if v is not None else None

    @field_validator("anchors")
    @classmethod
    def _round_node_anchors(
        cls, v: Optional[dict[str, tuple[float, float, float]]]
    ) -> Optional[dict[str, tuple[float, float, float]]]:
        if v is None:
            return None
        return {k: _round_vec3(coords) for k, coords in v.items()}

    @model_validator(mode="after")
    def _validate_node_invariants(self) -> "ObjectNodeIR":
        if self.attach is not None and self.parent != self.attach.to:
            raise ValueError(f"node '{self.id}': parent must equal attach.to when attach is non-null")
        if self.geometry.kind in ("group", "camera", "decal") and self.material is not None:
            raise ValueError(f"{self.geometry.kind} node '{self.id}' must have material=null")
        if self.geometry.kind == "primitive" and self.material is None:
            raise ValueError(f"primitive node '{self.id}' requires non-null material")
        if self.geometry.kind in ("mesh_recipe", "decal", "boolean") and self.shading is not None:
            raise ValueError(f"{self.geometry.kind} node '{self.id}' must have shading=null")
        if self.anchors is not None and self.geometry.kind != "group":
            raise ValueError(f"node '{self.id}': custom anchors are only valid on group nodes")
        if self.track_to is not None and self.geometry.kind != "camera":
            raise ValueError(f"node '{self.id}': track_to is only valid on camera nodes")
        return self


class TrackTargetIR(StrictIRModel):
    object: str = Field(..., pattern=ID_PATTERN)
    channel: ChannelName


class KeyframeIR(StrictIRModel):
    frame: int = Field(..., ge=0)
    value: float
    easing: EasingName = "linear"

    @field_validator("value")
    @classmethod
    def _round_key_value(cls, v: float) -> float:
        return round_ir_float(v)


class TrackIR(StrictIRModel):
    id: str = Field(..., pattern=ID_PATTERN)
    src: SourceLoc
    target: TrackTargetIR
    keys: list[KeyframeIR] = Field(..., min_length=1)

    @model_validator(mode="after")
    def _validate_key_frames(self) -> "TrackIR":
        for i in range(1, len(self.keys)):
            if self.keys[i].frame <= self.keys[i - 1].frame:
                raise ValueError(f"track '{self.id}': key frames must strictly increase")
        return self


class ClipIR(StrictIRModel):
    id: str = Field(..., pattern=ID_PATTERN)
    src: SourceLoc
    target: str = Field(..., pattern=ID_PATTERN)
    clip: str = Field(..., min_length=1)
    start_frame: int = Field(..., ge=0)
    duration_frames: int = Field(..., ge=1)
    repeat: int = Field(..., ge=1)
    end_frame: int = Field(..., ge=0)

    @model_validator(mode="after")
    def _check_frame_order(self) -> "ClipIR":
        if self.end_frame < self.start_frame:
            raise ValueError("clip end_frame must be >= start_frame")
        return self


class CameraCutIR(StrictIRModel):
    frame: int = Field(..., ge=0)
    camera: str = Field(..., pattern=ID_PATTERN)


class CameraIR(StrictIRModel):
    location: tuple[float, float, float]
    look_at: tuple[float, float, float]
    lens_mm: float = Field(..., gt=0.0)
    sensor_width_mm: float = Field(..., gt=0.0)
    clip_start_m: Optional[float] = Field(default=None, gt=0.0)
    clip_end_m: Optional[float] = Field(default=None, gt=0.0)

    @field_validator("location", "look_at")
    @classmethod
    def _round_cam_vecs(cls, v: tuple[float, float, float]) -> tuple[float, float, float]:
        return _round_vec3(v)

    @field_validator("lens_mm", "sensor_width_mm", "clip_start_m", "clip_end_m")
    @classmethod
    def _round_cam_scalars(cls, v: Optional[float]) -> Optional[float]:
        return round_ir_float(v) if v is not None else None

    @model_validator(mode="after")
    def _check_clip_range(self) -> "CameraIR":
        if self.clip_start_m is not None and self.clip_end_m is not None and self.clip_end_m <= self.clip_start_m:
            raise ValueError("camera clip_end_m must be > clip_start_m")
        return self


class LightIR(StrictIRModel):
    preset: str = Field(..., min_length=1)
    type: Literal["SUN", "POINT", "SPOT", "AREA"]
    color: tuple[float, float, float]
    energy: float = Field(..., ge=0.0)
    rotation_euler: tuple[float, float, float]
    location: Optional[tuple[float, float, float]] = None
    size_m: Optional[float] = Field(default=None, gt=0.0)
    size_y_m: Optional[float] = Field(default=None, gt=0.0)
    shape: Optional[LightShape] = None

    @field_validator("color", "rotation_euler")
    @classmethod
    def _round_light_vecs(cls, v: tuple[float, float, float]) -> tuple[float, float, float]:
        return _round_vec3(v)

    @field_validator("location")
    @classmethod
    def _round_light_loc(cls, v: Optional[tuple[float, float, float]]) -> Optional[tuple[float, float, float]]:
        return _round_vec3(v) if v is not None else None

    @field_validator("energy", "size_m", "size_y_m")
    @classmethod
    def _round_energy(cls, v: Optional[float]) -> Optional[float]:
        return round_ir_float(v) if v is not None else None


class FloorIR(StrictIRModel):
    color: tuple[float, float, float, float]
    size: float = Field(..., gt=0.0)

    @field_validator("color")
    @classmethod
    def _round_floor_col(cls, v: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
        return _round_vec4(v)

    @field_validator("size")
    @classmethod
    def _round_floor_sz(cls, v: float) -> float:
        return round_ir_float(v)


class ColorSkyIR(StrictIRModel):
    type: Literal["color"] = "color"
    color: tuple[float, float, float, float]

    @field_validator("color")
    @classmethod
    def _round_sky_color(cls, v: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
        if any(c < 0.0 or c > 1.0 for c in v):
            raise ValueError("sky.color linear RGBA components must be in [0.0, 1.0]")
        return _round_vec4(v)


class NishitaSkyIR(StrictIRModel):
    type: Literal["nishita"] = "nishita"
    sun_elevation_rad: float = Field(default=0.523599, ge=-1.570796, le=1.570796)
    sun_rotation_rad: float = 0.0
    air: float = Field(default=1.0, ge=0.0, le=10.0)
    dust: float = Field(default=1.0, ge=0.0, le=10.0)

    @field_validator("sun_elevation_rad", "sun_rotation_rad", "air", "dust")
    @classmethod
    def _round_nishita_vals(cls, v: float) -> float:
        return round_ir_float(v)


class HdriSkyIR(StrictIRModel):
    type: Literal["hdri"] = "hdri"
    asset_id: str = Field(..., pattern=ID_PATTERN)
    rotation_rad: float = 0.0
    strength: float = Field(default=1.0, ge=0.0)

    @field_validator("rotation_rad", "strength")
    @classmethod
    def _round_hdri_vals(cls, v: float) -> float:
        return round_ir_float(v)


SkyIR = Annotated[
    Union[ColorSkyIR, NishitaSkyIR, HdriSkyIR],
    Field(discriminator="type"),
]


class EnvironmentIR(StrictIRModel):
    floor: Optional[FloorIR] = None
    background: tuple[float, float, float, float]
    sky: Optional[SkyIR] = None

    @field_validator("background")
    @classmethod
    def _round_bg(cls, v: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
        return _round_vec4(v)


class RenderProfileIR(StrictIRModel):
    engine: Literal["fast", "quality"]
    width: int = Field(..., ge=1)
    height: int = Field(..., ge=1)
    samples: int = Field(..., ge=1)
    denoise: Optional[bool] = None


class ColorManagementIR(StrictIRModel):
    view_transform: Literal["AgX", "Standard", "Filmic"] = "AgX"
    look: str = Field(default="None", min_length=1)
    exposure: float = Field(default=0.0, ge=-10.0, le=10.0)

    @field_validator("exposure")
    @classmethod
    def _round_exposure(cls, v: float) -> float:
        return round_ir_float(v)


class OutputIR(StrictIRModel):
    path: str = Field(..., min_length=1)
    format: Literal["mp4", "png_sequence"]
    frame_start: int = Field(..., ge=0)
    frame_end: int = Field(..., ge=0)
    preview: RenderProfileIR
    final: RenderProfileIR
    color_management: Optional[ColorManagementIR] = None

    @field_validator("path")
    @classmethod
    def _validate_rel_path(cls, v: str) -> str:
        if v.startswith("/") or v.startswith("./") or "\\" in v or ".." in v.split("/"):
            raise ValueError("output.path must be normalized relative path without leading './', '\\', or '..'")
        return v


class GlarePostIR(StrictIRModel):
    type: Literal["fog_glow", "bloom"] = "fog_glow"
    threshold: float = Field(default=1.0, ge=0.0)
    strength: float = Field(default=0.5, ge=0.0, le=1.0)
    size: int = Field(default=7, ge=1, le=9)

    @field_validator("threshold", "strength")
    @classmethod
    def _round_glare_vals(cls, v: float) -> float:
        return round_ir_float(v)


class PostIR(StrictIRModel):
    glare: Optional[GlarePostIR] = None


class AudioIR(StrictIRModel):
    asset_id: str = Field(..., pattern=ID_PATTERN)
    start_frame: int = Field(default=0, ge=0)
    volume: float = Field(default=1.0, ge=0.0, le=2.0)

    @field_validator("volume")
    @classmethod
    def _round_vol(cls, v: float) -> float:
        return round_ir_float(v)


class SceneIR(StrictIRModel):
    ir_version: str = Field(..., pattern=SEMVER_PATTERN)
    features: list[str] = Field(default_factory=list)
    producer: ProducerInfo
    source: SourceInfo
    canonical: CanonicalSpec
    seed: int = 0
    video: VideoIR
    assets: list[AssetIR] = Field(default_factory=list)
    objects: list[ObjectNodeIR] = Field(..., min_length=1)
    tracks: list[TrackIR] = Field(default_factory=list)
    clips: Optional[list[ClipIR]] = None
    camera: Optional[CameraIR] = None
    cuts: Optional[list[CameraCutIR]] = None
    lights: list[LightIR] = Field(..., min_length=1)
    environment: EnvironmentIR
    post: Optional[PostIR] = None
    audio: list[AudioIR] = Field(default_factory=list)
    output: OutputIR

    @model_validator(mode="after")
    def _validate_cross_references(self) -> "SceneIR":
        seen_ids: set[str] = set()
        camera_ids: set[str] = set()
        for obj in self.objects:
            if obj.id in seen_ids:
                raise ValueError(f"duplicate object id '{obj.id}'")
            seen_ids.add(obj.id)
            if obj.geometry.kind == "camera":
                camera_ids.add(obj.id)

        if self.camera is None and not camera_ids:
            raise ValueError("SceneIR requires either top-level 'camera' or at least one camera node in 'objects'")

        asset_ids = {a.id for a in self.assets}
        for obj in self.objects:
            if obj.parent is not None and obj.parent not in seen_ids:
                raise ValueError(f"object '{obj.id}' references unknown parent '{obj.parent}'")
            if obj.track_to is not None and obj.track_to not in seen_ids:
                raise ValueError(f"camera '{obj.id}' references unknown track_to target '{obj.track_to}'")
            if obj.geometry.kind == "asset":
                if obj.geometry.asset_id is not None and obj.geometry.asset_id not in asset_ids:
                    raise ValueError(f"object '{obj.id}' references unknown asset '{obj.geometry.asset_id}'")
            elif obj.geometry.kind == "decal" and obj.geometry.asset_id not in asset_ids:
                raise ValueError(f"object '{obj.id}' references unknown asset '{obj.geometry.asset_id}'")
            if obj.geometry.kind == "text" and obj.geometry.font_asset is not None:
                if obj.geometry.font_asset not in asset_ids:
                    raise ValueError(f"object '{obj.id}' references unknown font_asset '{obj.geometry.font_asset}'")
            if obj.geometry.kind == "camera" and obj.geometry.dof is not None:
                if obj.geometry.dof.focus_on not in seen_ids:
                    raise ValueError(f"camera '{obj.id}' dof.focus_on references unknown object '{obj.geometry.dof.focus_on}'")

        if self.clips is not None:
            for clp in self.clips:
                if clp.target not in seen_ids:
                    raise ValueError(f"clip '{clp.id}' targets unknown object '{clp.target}'")

        if self.cuts is not None:
            if not self.cuts:
                raise ValueError("cuts must not be empty when specified")
            if self.cuts[0].frame != self.video.frame_start:
                raise ValueError(f"first cut must be at video.frame_start ({self.video.frame_start})")
            for idx, cut in enumerate(self.cuts):
                if cut.camera not in camera_ids:
                    raise ValueError(f"cut[{idx}] references unknown camera '{cut.camera}'")
                if idx > 0 and cut.frame <= self.cuts[idx - 1].frame:
                    raise ValueError("cut frames must strictly increase")

        if self.environment.sky is not None and self.environment.sky.type == "hdri":
            if self.environment.sky.asset_id not in asset_ids:
                raise ValueError(f"environment.sky references unknown asset '{self.environment.sky.asset_id}'")

        for aud in self.audio:
            if aud.asset_id not in asset_ids:
                raise ValueError(f"audio entry references unknown asset '{aud.asset_id}'")

        for trk in self.tracks:
            if trk.target.object not in seen_ids:
                raise ValueError(f"track '{trk.id}' targets unknown object '{trk.target.object}'")
            if trk.target.channel == "camera.lens_mm" and trk.target.object not in camera_ids:
                raise ValueError(f"track '{trk.id}' targets camera.lens_mm on non-camera '{trk.target.object}'")

        return self
