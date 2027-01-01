"""Pydantic v2 config schema and multi-error validator for Stage 1."""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal, Optional, Union

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Discriminator,
    Field,
    PrivateAttr,
    Tag,
    ValidationError,
    field_validator,
    model_validator,
)

from engine_ir.geometry_ir import (
    GeometryIRValidationError,
    validate_and_lower_geometry,
    validate_asset_src,
)

from ..errors import SourceLocation, Stage1Diagnostic, Stage1Error
from ..parse import ParsedDocument

IDENT_PATTERN = r"^[a-z][a-z0-9_]*$"
IDENT_RE = re.compile(IDENT_PATTERN)
PARAM_REF_RE = re.compile(r"^\$[a-z][a-z0-9_]*$")
LENGTH_S_RE = re.compile(r"^([0-9]+(?:\.[0-9]+)?)s$")
AT_TIME_S_RE = re.compile(r"^([0-9]+(?:\.[0-9]+)?)s$")
SIZE_WXH_RE = re.compile(r"^([1-9][0-9]*)x([1-9][0-9]*)$")
PERCENT_RE = re.compile(r"^([0-9]+(?:\.[0-9]+)?)%$")
TIME_RANGE_RE = re.compile(r"^(-?[0-9]+(?:\.[0-9]+)?)-(-?[0-9]+(?:\.[0-9]+)?)s$")
DO_CALL_RE = re.compile(r"^([a-z][a-z0-9_]*)(?:\(([^)]*)\))?$")

TOP_LEVEL_KEYS = frozenset(
    {"video", "import", "actions", "objects", "story", "scene", "camera", "cameras", "post", "audio", "output"}
)
RESERVED_TOP_KEYS = frozenset({"text", "advanced", "effects"})
ACTION_CHANNEL_KEYS = frozenset(
    {"up", "move", "turn", "turn_x", "turn_y", "scale_by", "rotate_to", "scale_to", "color", "lens"}
)

PositionWord = Literal["center", "left", "right", "front", "back"]
SideWord = Literal["left", "right", "front", "back", "center"]
ShapeName = Literal["box", "sphere", "cylinder", "cone"]
QualityName = Literal["low", "medium", "high"]
ViewName = Literal["front", "back", "left", "right", "top", "three_quarter"]
ShotName = Literal["close", "medium", "wide"]
FitMode = Literal["sphere", "box"]
AxisName = Literal["x", "y", "z"]
ControlType = Literal["rotate", "bend", "move", "scale", "color", "shape"]
ViewTransformName = Literal["AgX", "Standard", "Filmic"]


def _no_bool_int(v: Any) -> int:
    if isinstance(v, bool) or not isinstance(v, int):
        raise ValueError("expected integer")
    return v


def _no_bool_float(v: Any) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValueError("expected number")
    return float(v)


def _strict_bool(v: Any) -> bool:
    if not isinstance(v, bool):
        raise ValueError("expected boolean")
    return v


StrictInt = Annotated[int, BeforeValidator(_no_bool_int)]
StrictFloat = Annotated[float, BeforeValidator(_no_bool_float)]
StrictBool = Annotated[bool, BeforeValidator(_strict_bool)]
Identifier = Annotated[str, Field(pattern=IDENT_PATTERN)]
ScalarOrParam = Union[StrictFloat, Annotated[str, Field(pattern=PARAM_REF_RE.pattern)]]
Vec3OrParam = tuple[ScalarOrParam, ScalarOrParam, ScalarOrParam]


class StrictConfigModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class VideoConfig(StrictConfigModel):
    length: str
    fps: StrictInt = Field(..., ge=1)
    size: str
    quality: QualityName
    seed: StrictInt = 0

    @field_validator("length")
    @classmethod
    def _check_length(cls, v: str) -> str:
        m = LENGTH_S_RE.match(v)
        if not m or float(m.group(1)) <= 0.0:
            raise ValueError("video.length must be a positive duration like '8s'")
        return v

    @field_validator("size")
    @classmethod
    def _check_size(cls, v: str) -> str:
        if not SIZE_WXH_RE.match(v):
            raise ValueError("video.size must be formatted as '<width>x<height>' with positive integers")
        return v


class EmissionConfig(StrictConfigModel):
    color: str
    strength: StrictFloat = Field(default=1.0, ge=0.0)


class RoughnessVariationConfig(StrictConfigModel):
    amount: StrictFloat = Field(..., ge=0.0, le=1.0)
    scale: StrictFloat = Field(default=5.0, gt=0.0)
    seed: Optional[StrictInt] = None


class BumpConfig(StrictConfigModel):
    strength: StrictFloat = Field(..., ge=0.0, le=1.0)
    scale: StrictFloat = Field(default=10.0, gt=0.0)
    seed: Optional[StrictInt] = None


class BevelConfig(StrictConfigModel):
    width: StrictFloat = Field(..., gt=0.0)
    segments: StrictInt = Field(default=2, ge=1, le=8)
    angle_limit_deg: StrictFloat = Field(default=30.0, gt=0.0, le=180.0)
    clamp_overlap: StrictBool = True


class NormalizeConfig(StrictConfigModel):
    height: StrictFloat = Field(..., gt=0.0)


class MaterialOverrideConfig(StrictConfigModel):
    material: Optional[str] = None
    color: Optional[str] = None
    roughness: Optional[StrictFloat] = Field(default=None, ge=0.0, le=1.0)
    metallic: Optional[StrictFloat] = Field(default=None, ge=0.0, le=1.0)
    emission: Optional[Union[str, EmissionConfig]] = None
    transmission: Optional[StrictFloat] = Field(default=None, ge=0.0, le=1.0)
    ior: Optional[StrictFloat] = Field(default=None, ge=1.0, le=3.0)
    roughness_variation: Optional[Union[StrictFloat, RoughnessVariationConfig]] = None
    anisotropy: Optional[StrictFloat] = Field(default=None, ge=0.0, le=1.0)
    anisotropy_rotation: Optional[StrictFloat] = Field(default=None, ge=0.0, le=1.0)
    clearcoat: Optional[StrictFloat] = Field(default=None, ge=0.0, le=1.0)
    clearcoat_roughness: Optional[StrictFloat] = Field(default=None, ge=0.0, le=1.0)
    sheen: Optional[StrictFloat] = Field(default=None, ge=0.0, le=1.0)
    subsurface: Optional[StrictFloat] = Field(default=None, ge=0.0, le=1.0)
    bump: Optional[Union[StrictFloat, BumpConfig]] = None


class PartConfig(StrictConfigModel):
    _recipe: Optional[dict[str, Any]] = PrivateAttr(default=None)

    kind: Optional[Literal["extrude", "lathe", "tube", "mesh", "csg", "sdf", "asset"]] = None
    shape: Optional[Union[ShapeName, dict[str, StrictFloat]]] = None
    asset: Optional[str] = None
    src: Optional[str] = None
    fit_height: Optional[StrictFloat] = Field(default=None, gt=0.0)
    pivot: Optional[Literal["bottom_center", "center", "origin"]] = None
    material_override: Optional[dict[str, Union[str, MaterialOverrideConfig]]] = None
    text: Optional[str] = None
    font: Optional[str] = None
    extrude: StrictFloat = Field(default=0.02, ge=0.0)
    align: Literal["left", "center", "right"] = "center"
    normalize: Optional[NormalizeConfig] = None
    size: Optional[Union[StrictFloat, tuple[StrictFloat, StrictFloat, StrictFloat]]] = None
    contours: Optional[list[Any]] = None
    profile: Optional[list[Any]] = None
    holes: Optional[list[Any]] = None
    height: Optional[StrictFloat] = None
    depth: Optional[StrictFloat] = None
    divisions: Optional[StrictInt] = None
    twist_deg: Optional[StrictFloat] = None
    scale_top: Optional[Any] = None
    center: Optional[StrictBool] = None
    smooth_angle: Optional[StrictFloat] = Field(default=None, ge=0.0, le=180.0)
    revolve_deg: Optional[StrictFloat] = None
    path: Optional[list[Any]] = None
    radius: Optional[StrictFloat] = None
    radii: Optional[list[StrictFloat]] = None
    radial_segments: Optional[StrictInt] = None
    tubular_segments: Optional[StrictInt] = None
    path_segments: Optional[StrictInt] = None
    cap: Optional[Literal["flat", "round"]] = None
    closed: Optional[StrictBool] = None
    vertices: Optional[list[Any]] = None
    faces: Optional[list[Any]] = None
    tree: Optional[dict[str, Any]] = None
    op: Optional[str] = None
    children: Optional[list[Any]] = None
    root: Optional[dict[str, Any]] = None
    bounds: Optional[Any] = None
    edge_length: Optional[StrictFloat] = None
    material: Optional[str] = None
    color: Optional[str] = None
    roughness: Optional[StrictFloat] = Field(default=None, ge=0.0, le=1.0)
    metallic: Optional[StrictFloat] = Field(default=None, ge=0.0, le=1.0)
    emission: Optional[Union[str, EmissionConfig]] = None
    transmission: Optional[StrictFloat] = Field(default=None, ge=0.0, le=1.0)
    ior: Optional[StrictFloat] = Field(default=None, ge=1.0, le=3.0)
    roughness_variation: Optional[Union[StrictFloat, RoughnessVariationConfig]] = None
    anisotropy: Optional[StrictFloat] = Field(default=None, ge=0.0, le=1.0)
    anisotropy_rotation: Optional[StrictFloat] = Field(default=None, ge=0.0, le=1.0)
    clearcoat: Optional[StrictFloat] = Field(default=None, ge=0.0, le=1.0)
    clearcoat_roughness: Optional[StrictFloat] = Field(default=None, ge=0.0, le=1.0)
    sheen: Optional[StrictFloat] = Field(default=None, ge=0.0, le=1.0)
    subsurface: Optional[StrictFloat] = Field(default=None, ge=0.0, le=1.0)
    bump: Optional[Union[StrictFloat, BumpConfig]] = None
    smooth: Optional[StrictBool] = None
    bevel: Optional[Union[Literal["none"], StrictFloat, BevelConfig]] = None
    elevation: StrictFloat = 0.0
    offset: tuple[StrictFloat, StrictFloat] = (0.0, 0.0)
    segments: Optional[StrictInt] = Field(default=None, ge=1)
    attach_to: Optional[str] = None

    @property
    def recipe(self) -> dict[str, Any] | None:
        return self._recipe

    @classmethod
    def from_recipe(cls, recipe: dict[str, Any], **kwargs: Any) -> "PartConfig":
        part = cls.model_construct(**kwargs)
        part._recipe = recipe
        return part

    @field_validator("size")
    @classmethod
    def _check_size_positive(cls, v):
        if v is None:
            return v
        if isinstance(v, tuple):
            if any(x <= 0.0 for x in v):
                raise ValueError("part.size extents must be > 0")
        elif v <= 0.0:
            raise ValueError("part.size must be > 0")
        return v

    @model_validator(mode="after")
    def _check_shape_or_asset(self) -> "PartConfig":
        is_prim_shape = isinstance(self.shape, str)
        is_asset_shape = isinstance(self.shape, dict)
        is_procedural_kind = self.kind in ("extrude", "lathe", "tube", "mesh", "csg", "sdf")
        is_uri_asset = self.kind == "asset" or self.src is not None
        kinds_set = sum(
            1
            for x in (
                is_prim_shape,
                self.asset is not None,
                self.text is not None,
                is_procedural_kind,
                is_uri_asset and self.asset is None,
            )
            if x
        )
        if kinds_set != 1:
            raise ValueError("part requires exactly one of 'shape', 'asset', 'text', 'kind', or 'src'")
        if is_uri_asset and self.asset is None:
            if not self.src:
                raise ValueError("part with kind 'asset' requires 'src' or 'asset'")
            try:
                self.src = validate_asset_src(self.src, node_id="<part>", field_path="part.src")
            except GeometryIRValidationError as exc:
                raise ValueError(f"[{exc.code}] {exc.message}") from exc
        if is_procedural_kind and self.kind is not None:
            raw_payload = self.model_dump(exclude_none=True)
            try:
                lowered = validate_and_lower_geometry(self.kind, raw_payload, node_id="<part>", field_path="part")
            except GeometryIRValidationError as exc:
                raise ValueError(f"[{exc.code}] {exc.message}") from exc
            self._recipe = lowered.model_dump(mode="json")
        if is_asset_shape and self.asset is None:
            raise ValueError("'shape' mapping is only supported on asset parts")
        if is_prim_shape and self.size is None:
            raise ValueError("part with 'shape' requires 'size'")
        if self.text is not None and isinstance(self.size, tuple):
            raise ValueError("part with 'text' expects scalar 'size' (height in meters)")
        if self.asset is None and self.normalize is not None:
            raise ValueError("'normalize' is only supported on asset parts")
        if self.asset is None and self.material_override is not None:
            raise ValueError("'material_override' is only supported on asset parts")
        if self.text is None and self.font is not None:
            raise ValueError("'font' is only supported on text parts")
        if self.attach_to is not None and "." not in self.attach_to:
            raise ValueError("part.attach_to must be formatted as '<part>.<anchor>'")
        if not is_prim_shape and (self.bevel is not None or self.smooth is not None):
            raise ValueError("'bevel' and 'smooth' are only supported on primitive parts")
        return self


class ControlConfig(StrictConfigModel):
    part: str
    type: ControlType
    axis: Optional[AxisName] = None
    pivot: Optional[str] = None
    key: Optional[str] = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def _check_control_fields(self) -> "ControlConfig":
        if self.type in ("rotate", "bend", "move") and self.axis is None:
            raise ValueError(f"control of type '{self.type}' requires 'axis'")
        if self.type in ("color", "shape") and self.axis is not None:
            raise ValueError(f"control of type '{self.type}' does not allow 'axis'")
        if self.type not in ("rotate", "bend") and self.pivot is not None:
            raise ValueError(f"'pivot' is only allowed on 'rotate' or 'bend' controls, not '{self.type}'")
        if self.type != "shape" and self.key is not None:
            raise ValueError(f"'key' is only allowed on 'shape' controls, not '{self.type}'")
        return self


class ObjectConfig(StrictConfigModel):
    use: Optional[str] = None
    params: dict[str, Any] = Field(default_factory=dict)
    parts: dict[Identifier, PartConfig] = Field(default_factory=dict)
    position: Optional[Union[PositionWord, tuple[StrictFloat, StrictFloat, StrictFloat]]] = None
    on_top_of: Optional[str] = None
    attach_to: Optional[str] = None
    side: Optional[SideWord] = None
    controls: dict[Identifier, ControlConfig] = Field(default_factory=dict)
    states: dict[Identifier, dict[str, Any]] = Field(default_factory=dict)
    allow_overlap: Optional[Union[bool, list[Identifier]]] = None

    @model_validator(mode="after")
    def _check_placement_and_model_use(self) -> "ObjectConfig":
        if self.use is None and len(self.parts) == 0:
            raise ValueError("object requires non-empty 'parts' unless 'use' is specified")
        if self.use is not None and not self.use.strip():
            raise ValueError("object 'use' must be a non-empty model name")
        if self.use is None and self.params:
            raise ValueError("'params' is only valid together with 'use'")
        placement_modes = sum(
            1 for cond in (self.position is not None, self.on_top_of is not None, self.attach_to is not None) if cond
        )
        if placement_modes > 1:
            raise ValueError(
                "[E_PLACEMENT_CONFLICT] object cannot combine more than one of 'position', 'on_top_of', or 'attach_to'"
            )
        if self.side is not None and self.on_top_of is None:
            raise ValueError("'side' is only valid together with 'on_top_of'")
        if self.attach_to is not None and len(self.attach_to.split(".")) != 3:
            raise ValueError("object 'attach_to' must be formatted as '<object>.<part>.<anchor>'")
        return self


class ActionStepConfig(StrictConfigModel):
    at: str
    ease: Optional[str] = None
    up: Optional[ScalarOrParam] = None
    move: Optional[Vec3OrParam] = None
    turn: Optional[ScalarOrParam] = None
    turn_x: Optional[ScalarOrParam] = None
    turn_y: Optional[ScalarOrParam] = None
    scale_by: Optional[Union[ScalarOrParam, Vec3OrParam]] = None
    rotate_to: Optional[Vec3OrParam] = None
    scale_to: Optional[Union[ScalarOrParam, Vec3OrParam]] = None
    color: Optional[str] = None
    lens: Optional[ScalarOrParam] = None

    @field_validator("at")
    @classmethod
    def _check_at(cls, v: str) -> str:
        m = PERCENT_RE.match(v)
        if not m:
            raise ValueError("step 'at' must be a percentage like '50%'")
        pct = float(m.group(1))
        if pct < 0.0 or pct > 100.0:
            raise ValueError("step 'at' percentage must be in [0%, 100%]")
        return v

    @model_validator(mode="after")
    def _check_has_channel(self) -> "ActionStepConfig":
        has_any = any(getattr(self, k) is not None for k in ACTION_CHANNEL_KEYS)
        if not has_any:
            raise ValueError("action step must specify at least one channel keyword")
        return self


class ActionConfig(StrictConfigModel):
    params: list[Identifier] = Field(default_factory=list)
    repeat: Union[StrictInt, Annotated[str, Field(pattern=PARAM_REF_RE.pattern)]] = 1
    steps: list[ActionStepConfig] = Field(..., min_length=2)

    @field_validator("repeat")
    @classmethod
    def _check_repeat(cls, v: Union[int, str]) -> Union[int, str]:
        if isinstance(v, int) and v < 1:
            raise ValueError("action.repeat must be >= 1")
        return v

    @model_validator(mode="after")
    def _check_steps_order(self) -> "ActionConfig":
        pcts = [float(PERCENT_RE.match(s.at).group(1)) for s in self.steps]  # type: ignore[union-attr]
        if pcts[0] != 0.0:
            raise ValueError("first action step must be at '0%'")
        if pcts[-1] != 100.0:
            raise ValueError("last action step must be at '100%'")
        for i in range(1, len(pcts)):
            if pcts[i] <= pcts[i - 1]:
                raise ValueError("action step 'at' percentages must strictly increase")
        if self.steps[0].ease is not None:
            raise ValueError("first action step must not specify 'ease'")
        return self


def _validate_do_syntax_str(v: str) -> str:
    m = DO_CALL_RE.match(v.strip())
    if not m:
        raise ValueError(f"invalid 'do' invocation syntax: {v!r}")
    raw_args = m.group(2)
    if raw_args is not None and raw_args.strip() != "":
        for part in raw_args.split(","):
            try:
                float(part.strip())
            except ValueError as exc:
                raise ValueError(f"'do' arguments must be plain numbers, got {part.strip()!r}") from exc
    return v.strip()


class StoryDoConfig(StrictConfigModel):
    object: str
    do: str
    time: str

    @field_validator("do")
    @classmethod
    def _check_do_syntax(cls, v: str) -> str:
        return _validate_do_syntax_str(v)

    @field_validator("time")
    @classmethod
    def _check_time_syntax(cls, v: str) -> str:
        if not TIME_RANGE_RE.match(v.strip()):
            raise ValueError("story 'time' must be formatted as 'A-Bs'")
        return v.strip()


class StoryStateConfig(StrictConfigModel):
    object: str
    from_: Optional[str] = Field(default=None, alias="from")
    to: str
    time: str

    @field_validator("time")
    @classmethod
    def _check_time_syntax(cls, v: str) -> str:
        if not TIME_RANGE_RE.match(v.strip()):
            raise ValueError("story 'time' must be formatted as 'A-Bs'")
        return v.strip()


class StoryCameraConfig(StrictConfigModel):
    camera: str
    do: str
    time: str

    @field_validator("do")
    @classmethod
    def _check_do_syntax(cls, v: str) -> str:
        return _validate_do_syntax_str(v)

    @field_validator("time")
    @classmethod
    def _check_time_syntax(cls, v: str) -> str:
        if not TIME_RANGE_RE.match(v.strip()):
            raise ValueError("story 'time' must be formatted as 'A-Bs'")
        return v.strip()


class StoryCutConfig(StrictConfigModel):
    cut: str
    at: str

    @field_validator("at")
    @classmethod
    def _check_at_syntax(cls, v: str) -> str:
        if not AT_TIME_S_RE.match(v.strip()):
            raise ValueError("cut 'at' must be formatted as '<seconds>s' (e.g. '4s')")
        return v.strip()


class StoryPlayClipConfig(StrictConfigModel):
    object: str
    part: Optional[str] = None
    play: str = Field(..., min_length=1)
    time: str
    loop: StrictBool = False
    speed: StrictFloat = Field(default=1.0, gt=0.0)

    @field_validator("time")
    @classmethod
    def _check_time_syntax(cls, v: str) -> str:
        if not TIME_RANGE_RE.match(v.strip()):
            raise ValueError("story 'time' must be formatted as 'A-Bs'")
        return v.strip()


def _story_discriminator(v: Any) -> str:
    if isinstance(v, dict):
        if "cut" in v:
            return "cut"
        if "camera" in v:
            return "camera"
        if "play" in v:
            return "play"
        if ("to" in v or "from" in v) and "do" not in v:
            return "state"
    return "do"


StoryEntryConfig = Annotated[
    Union[
        Annotated[StoryDoConfig, Tag("do")],
        Annotated[StoryStateConfig, Tag("state")],
        Annotated[StoryCameraConfig, Tag("camera")],
        Annotated[StoryCutConfig, Tag("cut")],
        Annotated[StoryPlayClipConfig, Tag("play")],
    ],
    Discriminator(_story_discriminator),
]


class FloorConfig(StrictConfigModel):
    color: str


class ColorSkyConfig(StrictConfigModel):
    type: Literal["color"] = "color"
    color: str


class NishitaSkyConfig(StrictConfigModel):
    type: Literal["nishita"] = "nishita"
    sun_elevation: StrictFloat = Field(default=30.0, ge=-90.0, le=90.0)
    sun_rotation: StrictFloat = 0.0
    air: StrictFloat = Field(default=1.0, ge=0.0, le=10.0)
    dust: StrictFloat = Field(default=1.0, ge=0.0, le=10.0)


class HdriSkyConfig(StrictConfigModel):
    type: Literal["hdri"] = "hdri"
    asset: str = Field(..., min_length=1)
    rotation: StrictFloat = 0.0
    strength: StrictFloat = Field(default=1.0, ge=0.0)


SkyObjectConfig = Annotated[
    Union[
        Annotated[ColorSkyConfig, Tag("color")],
        Annotated[NishitaSkyConfig, Tag("nishita")],
        Annotated[HdriSkyConfig, Tag("hdri")],
    ],
    Discriminator("type"),
]


class ColorManagementConfig(StrictConfigModel):
    view_transform: ViewTransformName = "AgX"
    look: str = Field(default="None", min_length=1)
    exposure: StrictFloat = Field(default=0.0, ge=-10.0, le=10.0)


class SceneSectionConfig(StrictConfigModel):
    floor: Optional[FloorConfig] = None
    background: str = "soft_blue"
    light: str = "studio"
    sky: Optional[Union[str, SkyObjectConfig]] = None
    color_management: Optional[ColorManagementConfig] = None


class CameraDofConfig(StrictConfigModel):
    focus_on: str
    fstop: StrictFloat = Field(default=2.8, gt=0.0)


class CameraConfig(StrictConfigModel):
    view: ViewName = "front"
    shot: ShotName = "medium"
    fit: FitMode = "sphere"
    fill: Optional[StrictFloat] = Field(default=None, ge=0.2, le=0.95)
    look_at: Optional[Union[str, tuple[StrictFloat, StrictFloat, StrictFloat]]] = None
    lens_mm: Optional[StrictFloat] = Field(default=None, gt=0.0)
    dof: Optional[CameraDofConfig] = None

    @model_validator(mode="after")
    def _validate_camera_fit(self) -> "CameraConfig":
        if self.fit == "box" and isinstance(self.look_at, tuple):
            raise ValueError("camera with 'fit: box' cannot use an explicit [x, y, z] look_at point")
        return self


class GlarePostConfig(StrictConfigModel):
    type: Literal["fog_glow", "bloom"] = "fog_glow"
    threshold: StrictFloat = Field(default=1.0, ge=0.0)
    strength: StrictFloat = Field(default=0.5, ge=0.0, le=1.0)
    size: StrictInt = Field(default=7, ge=1, le=9)


class PostSectionConfig(StrictConfigModel):
    glare: Optional[Union[Literal["fog_glow", "bloom"], GlarePostConfig]] = None


class AudioEntryConfig(StrictConfigModel):
    asset: str = Field(..., min_length=1)
    at: str = "0s"
    volume: StrictFloat = Field(default=1.0, ge=0.0, le=2.0)

    @field_validator("at")
    @classmethod
    def _check_audio_at(cls, v: str) -> str:
        if not AT_TIME_S_RE.match(v.strip()):
            raise ValueError("audio 'at' must be formatted as '<seconds>s' (e.g. '0s')")
        return v.strip()


class OutputObjectConfig(StrictConfigModel):
    path: str
    format: Literal["mp4", "png_sequence"]
    color_management: Optional[ColorManagementConfig] = None
    denoise: Optional[StrictBool] = None


def normalize_and_validate_output_path(raw_path: str, fmt: str) -> str:
    """Normalizes slashes / leading `./` and enforces project-root sandboxing."""
    if not raw_path or "://" in raw_path:
        raise ValueError(f"[E_PATH_ESCAPE] invalid output path: {raw_path!r}")
    norm = raw_path.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    if norm.startswith("/") or (len(norm) >= 2 and norm[1] == ":" and norm[0].isalpha()):
        raise ValueError(f"[E_PATH_ESCAPE] output path must be relative: {raw_path!r}")
    parts = [p for p in norm.split("/") if p != ""]
    if not parts or any(p == ".." for p in parts):
        raise ValueError(f"[E_PATH_ESCAPE] output path escapes project root: {raw_path!r}")
    clean = "/".join(parts)
    if fmt == "mp4" and not clean.endswith(".mp4"):
        raise ValueError("mp4 output path must end with '.mp4'")
    return clean


class ImportFragmentModel(StrictConfigModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    import_: Optional[Union[str, list[str]]] = Field(default=None, alias="import")
    actions: dict[Identifier, ActionConfig] = Field(default_factory=dict)
    objects: dict[Identifier, ObjectConfig] = Field(default_factory=dict)


class RootConfigModel(StrictConfigModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    import_: Optional[Union[str, list[str]]] = Field(default=None, alias="import")
    video: VideoConfig
    actions: dict[Identifier, ActionConfig] = Field(default_factory=dict)
    objects: dict[Identifier, ObjectConfig] = Field(default_factory=dict)
    story: list[StoryEntryConfig] = Field(default_factory=list)
    scene: SceneSectionConfig = Field(default_factory=SceneSectionConfig)
    camera: Optional[CameraConfig] = None
    cameras: Optional[dict[Identifier, CameraConfig]] = None
    post: Optional[PostSectionConfig] = None
    audio: list[AudioEntryConfig] = Field(default_factory=list)
    output: Union[str, OutputObjectConfig]

    @field_validator("output")
    @classmethod
    def _check_output(cls, v: Union[str, OutputObjectConfig]) -> Union[str, OutputObjectConfig]:
        if isinstance(v, str):
            return normalize_and_validate_output_path(v, "mp4")
        clean = normalize_and_validate_output_path(v.path, v.format)
        return OutputObjectConfig(path=clean, format=v.format, color_management=v.color_management, denoise=v.denoise)

    @model_validator(mode="after")
    def _check_objects_cameras_and_story_bounds(self) -> "RootConfigModel":
        if not self.objects and not self.import_:
            raise ValueError("objects must contain at least one object")
        if self.camera is not None and self.cameras is not None:
            raise ValueError("cannot specify both 'camera' and 'cameras'")
        if self.cameras is not None and not self.cameras:
            raise ValueError("cameras must contain at least one camera")

        vid_len = float(LENGTH_S_RE.match(self.video.length).group(1))  # type: ignore[union-attr]
        for idx, entry in enumerate(self.story):
            if isinstance(entry, StoryCutConfig):
                m_at = AT_TIME_S_RE.match(entry.at)
                if m_at:
                    t_at = float(m_at.group(1))
                    if t_at < 0.0 or t_at > vid_len:
                        raise ValueError(
                            f"[E_TIME_RANGE] story[{idx}].at '{entry.at}' outside [0, {vid_len}s]"
                        )
            else:
                m = TIME_RANGE_RE.match(entry.time)
                if m:
                    a, b = float(m.group(1)), float(m.group(2))
                    if a < 0.0 or b <= a or b > vid_len:
                        raise ValueError(
                            f"[E_TIME_RANGE] story[{idx}].time '{entry.time}' outside [0, {vid_len}s] or A >= B"
                        )
        return self


def get_config_json_schema() -> dict[str, Any]:
    """Returns the generated JSON Schema for the Stage 1 config language."""
    return RootConfigModel.model_json_schema()


def _loc_to_yaml_path(loc: tuple[Any, ...]) -> str:
    parts: list[str] = []
    for idx, elem in enumerate(loc):
        if isinstance(elem, int):
            if parts:
                parts[-1] = f"{parts[-1]}[{elem}]"
            else:
                parts.append(f"[{elem}]")
        else:
            s = str(elem)
            if s in (
                "StoryDoConfig",
                "StoryStateConfig",
                "StoryCameraConfig",
                "StoryCutConfig",
                "StoryPlayClipConfig",
                "str",
                "OutputObjectConfig",
                "ColorSkyConfig",
                "NishitaSkyConfig",
                "HdriSkyConfig",
                "EmissionConfig",
                "RoughnessVariationConfig",
                "BevelConfig",
                "NormalizeConfig",
                "GlarePostConfig",
            ):
                continue
            if s in ("do", "state", "camera", "cut", "play") and idx > 0 and isinstance(loc[idx - 1], int) and parts and parts[-1].startswith("story["):
                continue
            if s in ("color", "nishita", "hdri") and parts and parts[-1] == "sky":
                continue
            if s == "from_":
                s = "from"
            elif s == "import_":
                s = "import"
            parts.append(s)
    return ".".join(parts) if parts else "<root>"


def lookup_source_loc(source_map: dict[str, SourceLocation], yaml_path: str) -> SourceLocation:
    """Finds the closest matching `SourceLocation` for `yaml_path`."""
    if yaml_path in source_map:
        return source_map[yaml_path]
    cur = yaml_path
    while cur and cur != "<root>":
        if cur in source_map:
            loc = source_map[cur]
            return SourceLocation(file=loc.file, line=loc.line, column=loc.column, yaml_path=yaml_path)
        if "[" in cur and cur.endswith("]"):
            cur = cur[: cur.rfind("[")]
        elif "." in cur:
            cur = cur[: cur.rfind(".")]
        else:
            break
    root = source_map["<root>"]
    return SourceLocation(file=root.file, line=root.line, column=root.column, yaml_path=yaml_path)


def validate_config(parsed: ParsedDocument, model_cls: type[BaseModel] = RootConfigModel) -> Any:
    """Validates `parsed.data`, collecting all schema, reserved-key, and range errors."""
    diagnostics: list[Stage1Diagnostic] = []
    data = dict(parsed.data)
    allowed_keys = TOP_LEVEL_KEYS if model_cls is RootConfigModel else frozenset({"import", "actions", "objects"})

    for key in list(data.keys()):
        if key in RESERVED_TOP_KEYS:
            loc = lookup_source_loc(parsed.source_map, key)
            diagnostics.append(
                Stage1Diagnostic("E_RESERVED_KEY", f"Reserved key '{key}' is not supported in v1", loc)
            )
            data.pop(key)
        elif key not in allowed_keys:
            loc = lookup_source_loc(parsed.source_map, key)
            diagnostics.append(
                Stage1Diagnostic("E_SCHEMA", f"Unknown top-level key '{key}'", loc)
            )
            data.pop(key)

    try:
        model = model_cls.model_validate(data)
    except ValidationError as exc:
        for err in exc.errors():
            msg = str(err.get("msg", "validation error"))
            if msg.startswith("Value error, "):
                msg = msg[len("Value error, ") :]
            code = "E_SCHEMA"
            if msg.startswith("[") and "]" in msg:
                tag = msg[1 : msg.index("]")]
                if tag.startswith("E_"):
                    code = tag
                    msg = msg[msg.index("]") + 1 :].strip()
            ypath = _loc_to_yaml_path(tuple(err.get("loc", ())))
            if ypath == "<root>" and "story[" in msg:
                m_idx = re.search(r"story\[(\d+)\]\.(?:time|at)", msg)
                if m_idx:
                    ypath = f"story[{m_idx.group(1)}]"
            if err.get("type") == "literal_error":
                expected = (err.get("ctx") or {}).get("expected")
                if expected:
                    inp = err.get("input")
                    if inp is not None and ypath != "<root>":
                        msg = f"Invalid {ypath} {inp!r}. Allowed values: {expected}"
                    elif ypath != "<root>":
                        msg = f"Invalid {ypath}. Allowed values: {expected}"
                    else:
                        msg = f"{msg}. Allowed values: {expected}"
            loc = lookup_source_loc(parsed.source_map, ypath)
            hint: str | None = None
            if code == "E_PLACEMENT_CONFLICT":
                hint = "Use exactly one placement mode: position, on_top_of, or attach_to."
            elif (
                err.get("type") == "extra_forbidden"
                and ypath.startswith("objects.")
                and ".parts." not in ypath
                and ".controls." not in ypath
                and ".states." not in ypath
                and ".params." not in ypath
            ):
                hint = (
                    "Allowed object keys: use, params, parts, position, "
                    "on_top_of, attach_to, side, controls, states, allow_overlap."
                )
            diagnostics.append(Stage1Diagnostic(code, msg, loc, hint=hint))
        raise Stage1Error(diagnostics) from exc

    if diagnostics:
        raise Stage1Error(diagnostics)
    return model
