"""Canonical 5-layer Geometry IR models, safety validators, and bounds estimators."""

from __future__ import annotations

import math
from typing import Annotated, Any, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .mesh_recipe import MeshRecipeBounds

MIN_SEGMENTS = 3
MAX_SEGMENTS = 128
MAX_MESH_VERTICES = 50_000
MAX_SDF_VOXELS = 262_144
MAX_TREE_DEPTH = 16
ALLOWED_ASSET_SCHEMES = ("local://", "preset://")


class GeometryIRValidationError(ValueError):
    """Agent-readable validation error carrying node_id, field path, and expected range/type."""

    def __init__(
        self,
        node_id: str,
        field_path: str,
        expected: str,
        message: str,
        code: str = "E_SCHEMA",
    ) -> None:
        self.node_id = node_id
        self.field_path = field_path
        self.expected = expected
        self.code = code
        full_msg = f"[{node_id}] {field_path}: {message} (expected {expected})"
        self.message = full_msg
        super().__init__(full_msg)


def _r6(val: float) -> float:
    r = round(float(val), 6)
    return 0.0 if r == 0.0 else r


def _r6_vec3(v: tuple[float, float, float]) -> tuple[float, float, float]:
    return (_r6(v[0]), _r6(v[1]), _r6(v[2]))


def _r6_vec2(v: tuple[float, float]) -> tuple[float, float]:
    return (_r6(v[0]), _r6(v[1]))


def clamp_segments(value: Any, *, field_path: str = "segments", node_id: str = "<geometry>") -> int:
    """Validates integer type and deterministically clamps segment counts to [3, 128]."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise GeometryIRValidationError(
            node_id,
            field_path,
            f"integer in [{MIN_SEGMENTS}, {MAX_SEGMENTS}]",
            f"got {value!r}",
        )
    ival = int(round(float(value)))
    if ival < MIN_SEGMENTS:
        return MIN_SEGMENTS
    if ival > MAX_SEGMENTS:
        return MAX_SEGMENTS
    return ival


def normalize_sdf_bounds(
    bounds: Any,
    *,
    field_path: str = "bounds",
    node_id: str = "<sdf>",
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """Normalizes `[min, max]` or `{min, max}` bounds to strict `[(xmin, ymin, zmin), (xmax, ymax, zmax)]`."""
    if isinstance(bounds, dict) and "min" in bounds and "max" in bounds:
        raw_min, raw_max = bounds["min"], bounds["max"]
    elif isinstance(bounds, (list, tuple)) and len(bounds) == 2:
        raw_min, raw_max = bounds[0], bounds[1]
    elif isinstance(bounds, (list, tuple)) and len(bounds) == 6 and all(
        not isinstance(x, bool) and isinstance(x, (int, float)) for x in bounds
    ):
        raw_min, raw_max = bounds[:3], bounds[3:]
    else:
        raise GeometryIRValidationError(
            node_id,
            field_path,
            "[[xmin, ymin, zmin], [xmax, ymax, zmax]]",
            f"invalid SDF bounds {bounds!r}",
        )

    if (
        not isinstance(raw_min, (list, tuple))
        or len(raw_min) != 3
        or not isinstance(raw_max, (list, tuple))
        or len(raw_max) != 3
    ):
        raise GeometryIRValidationError(
            node_id,
            field_path,
            "[[xmin, ymin, zmin], [xmax, ymax, zmax]]",
            f"invalid SDF bounds shape {bounds!r}",
        )

    lo = _r6_vec3((float(raw_min[0]), float(raw_min[1]), float(raw_min[2])))
    hi = _r6_vec3((float(raw_max[0]), float(raw_max[1]), float(raw_max[2])))
    for axis, (a, b) in enumerate(zip(lo, hi)):
        if not (math.isfinite(a) and math.isfinite(b)):
            raise GeometryIRValidationError(
                node_id, field_path, "finite numbers", f"non-finite bound on axis {axis}"
            )
        if b <= a:
            raise GeometryIRValidationError(
                node_id,
                field_path,
                "max > min on every axis",
                f"bounds min[{axis}]={a} >= max[{axis}]={b}",
            )
    return (lo, hi)


def clamp_sdf_edge_length(
    bounds: tuple[tuple[float, float, float], tuple[float, float, float]],
    edge_length: Any,
    *,
    field_path: str = "edge_length",
    node_id: str = "<sdf>",
) -> float:
    """Clamps SDF `edge_length` so `(dx * dy * dz) / edge_length^3 <= 262_144`."""
    if isinstance(edge_length, bool) or not isinstance(edge_length, (int, float)) or float(edge_length) <= 0.0:
        raise GeometryIRValidationError(
            node_id,
            field_path,
            "positive number > 0",
            f"invalid edge_length {edge_length!r}",
        )
    lo, hi = bounds
    dx = max(1e-6, hi[0] - lo[0])
    dy = max(1e-6, hi[1] - lo[1])
    dz = max(1e-6, hi[2] - lo[2])
    vol = dx * dy * dz
    min_edge = (vol / float(MAX_SDF_VOXELS)) ** (1.0 / 3.0)
    clamped = max(float(edge_length), min_edge)
    # Round upward slightly to avoid float rounding dipping below the min_edge threshold
    if clamped < min_edge:
        clamped = min_edge
    r = _r6(clamped)
    if r <= 0.0 or (vol / (r ** 3)) > MAX_SDF_VOXELS:
        r = round(math.ceil(min_edge * 1_000_000.0) / 1_000_000.0, 6)
    return r


def validate_asset_src(
    src: Any,
    *,
    node_id: str = "<asset>",
    field_path: str = "src",
) -> str:
    """Restricts asset URI schemes strictly to `local://...` or `preset://...` without path traversal."""
    if not isinstance(src, str) or not src.strip():
        raise GeometryIRValidationError(
            node_id,
            field_path,
            "URI starting with 'local://' or 'preset://'",
            f"got {src!r}",
        )
    s = src.strip()
    if s.startswith("http://") or s.startswith("https://") or not s.startswith(ALLOWED_ASSET_SCHEMES):
        raise GeometryIRValidationError(
            node_id,
            field_path,
            "URI starting with 'local://' or 'preset://'",
            f"disallowed asset URL scheme in {s!r}",
            code="E_PATH_ESCAPE",
        )
    rel = s.split("://", 1)[1].replace("\\", "/")
    if not rel or rel.startswith("/") or ".." in rel.split("/"):
        raise GeometryIRValidationError(
            node_id,
            field_path,
            "relative asset name/path without '..'",
            f"invalid asset path {s!r}",
            code="E_PATH_ESCAPE",
        )
    return s


class _StrictGeoIRModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SolidTransformIR(_StrictGeoIRModel):
    """Canonical solid transform applied strictly in order: scale -> rotate -> translate."""

    scale: tuple[float, float, float] = (1.0, 1.0, 1.0)
    rotate_deg: tuple[float, float, float] = (0.0, 0.0, 0.0)
    translate: tuple[float, float, float] = (0.0, 0.0, 0.0)

    @field_validator("scale", "rotate_deg", "translate")
    @classmethod
    def _round_vec(cls, v: tuple[float, float, float]) -> tuple[float, float, float]:
        return _r6_vec3(v)


class ExtrudeGeometryIR(_StrictGeoIRModel):
    """Layer 1: Cross-section profile extrusion (evaluated via Manifold `CrossSection.evenOdd`)."""

    kind: Literal["extrude"] = "extrude"
    contours: list[list[tuple[float, float]]] = Field(..., min_length=1)
    height: float = Field(..., gt=0.0)
    divisions: int = Field(default=0, ge=0, le=128)
    twist_deg: float = 0.0
    scale_top: tuple[float, float] = (1.0, 1.0)
    center: bool = False
    smooth_angle: float = Field(default=35.0, ge=0.0, le=180.0)
    bounds: Optional[MeshRecipeBounds] = None

    @field_validator("contours")
    @classmethod
    def _check_contours(cls, contours: list[list[tuple[float, float]]]) -> list[list[tuple[float, float]]]:
        cleaned: list[list[tuple[float, float]]] = []
        for idx, c in enumerate(contours):
            if len(c) < 3:
                raise ValueError(f"extrude contours[{idx}] must have at least 3 points")
            cleaned.append([_r6_vec2((float(p[0]), float(p[1]))) for p in c])
        return cleaned

    @field_validator("height", "twist_deg", "smooth_angle")
    @classmethod
    def _round_scalars(cls, v: float) -> float:
        return _r6(v)

    @field_validator("scale_top")
    @classmethod
    def _round_scale_top(cls, v: tuple[float, float]) -> tuple[float, float]:
        return _r6_vec2(v)


class LatheGeometryIR(_StrictGeoIRModel):
    """Layer 1: 2D (radius, z) profile revolution about +Z axis via Manifold `revolve`."""

    kind: Literal["lathe"] = "lathe"
    contours: list[list[tuple[float, float]]] = Field(..., min_length=1)
    segments: int = Field(default=32, ge=MIN_SEGMENTS, le=MAX_SEGMENTS)
    revolve_deg: float = Field(default=360.0, gt=0.0, le=360.0)
    smooth_angle: float = Field(default=35.0, ge=0.0, le=180.0)
    bounds: Optional[MeshRecipeBounds] = None

    @field_validator("contours")
    @classmethod
    def _check_contours(cls, contours: list[list[tuple[float, float]]]) -> list[list[tuple[float, float]]]:
        cleaned: list[list[tuple[float, float]]] = []
        for idx, c in enumerate(contours):
            if len(c) < 3:
                raise ValueError(f"lathe contours[{idx}] must have at least 3 points")
            pts: list[tuple[float, float]] = []
            for p in c:
                r = float(p[0])
                if r < -1e-9:
                    raise ValueError(f"lathe contours[{idx}] radius must be >= 0, got {r}")
                pts.append(_r6_vec2((max(0.0, r), float(p[1]))))
            cleaned.append(pts)
        return cleaned

    @field_validator("revolve_deg", "smooth_angle")
    @classmethod
    def _round_scalars(cls, v: float) -> float:
        return _r6(v)


class MeshGeometryIR(_StrictGeoIRModel):
    """Layer 2 (and Python-lowered `tube`): Explicit indexed triangle mesh in canonical +Z up metres."""

    kind: Literal["mesh"] = "mesh"
    vertices: list[tuple[float, float, float]] = Field(..., min_length=3, max_length=MAX_MESH_VERTICES)
    faces: list[tuple[int, int, int]] = Field(..., min_length=1)
    smooth_angle: float = Field(default=35.0, ge=0.0, le=180.0)
    bounds: Optional[MeshRecipeBounds] = None

    @field_validator("vertices")
    @classmethod
    def _round_verts(cls, verts: list[tuple[float, float, float]]) -> list[tuple[float, float, float]]:
        return [_r6_vec3(v) for v in verts]

    @field_validator("smooth_angle")
    @classmethod
    def _round_smooth(cls, v: float) -> float:
        return _r6(v)

    @model_validator(mode="after")
    def _validate_face_indices(self) -> "MeshGeometryIR":
        n_verts = len(self.vertices)
        for fi, tri in enumerate(self.faces):
            a, b, c = tri
            if a < 0 or b < 0 or c < 0 or a >= n_verts or b >= n_verts or c >= n_verts:
                raise ValueError(
                    f"faces[{fi}] index {tri} out of bounds [0, {n_verts - 1}]"
                )
            if a == b or b == c or a == c:
                raise ValueError(f"faces[{fi}] has duplicate vertex indices {tri}")
        return self


class SdfPrimitiveNodeIR(_StrictGeoIRModel):
    op: Literal["sphere", "box", "cylinder", "capsule"]
    radius: Optional[float] = Field(default=None, ge=0.0)
    size: Optional[tuple[float, float, float]] = None
    height: Optional[float] = Field(default=None, gt=0.0)
    a: Optional[tuple[float, float, float]] = None
    b: Optional[tuple[float, float, float]] = None
    scale: tuple[float, float, float] = (1.0, 1.0, 1.0)
    rotate_deg: tuple[float, float, float] = (0.0, 0.0, 0.0)
    translate: tuple[float, float, float] = (0.0, 0.0, 0.0)

    @model_validator(mode="after")
    def _check_fields(self) -> "SdfPrimitiveNodeIR":
        if self.op == "sphere":
            if self.radius is None or self.radius <= 0.0:
                raise ValueError("sdf sphere requires radius > 0")
        elif self.op == "box":
            if self.size is None or any(s <= 0.0 for s in self.size):
                raise ValueError("sdf box requires size [x, y, z] with extents > 0")
        elif self.op == "cylinder":
            if self.radius is None or self.radius <= 0.0 or self.height is None or self.height <= 0.0:
                raise ValueError("sdf cylinder requires radius > 0 and height > 0")
        elif self.op == "capsule":
            if self.radius is None or self.radius <= 0.0:
                raise ValueError("sdf capsule requires radius > 0")
            if (self.a is None or self.b is None) and self.height is None:
                raise ValueError("sdf capsule requires either [a, b] endpoints or height")
        return self


class SdfBoolNodeIR(_StrictGeoIRModel):
    op: Literal["smooth_union", "smooth_subtract", "smooth_intersect"]
    k: float = Field(default=0.05, ge=0.0)
    children: list["SdfNodeIR"] = Field(..., min_length=2)
    scale: tuple[float, float, float] = (1.0, 1.0, 1.0)
    rotate_deg: tuple[float, float, float] = (0.0, 0.0, 0.0)
    translate: tuple[float, float, float] = (0.0, 0.0, 0.0)


SdfNodeIR = Annotated[
    Union[SdfPrimitiveNodeIR, SdfBoolNodeIR],
    Field(discriminator="op"),
]


class SdfGeometryIR(_StrictGeoIRModel):
    """Layer 4: Structured SDF op tree evaluated via Manifold `levelSet` / `level_set`."""

    kind: Literal["sdf"] = "sdf"
    root: SdfNodeIR
    bounds: tuple[tuple[float, float, float], tuple[float, float, float]]
    edge_length: float = Field(..., gt=0.0)
    smooth_angle: float = Field(default=45.0, ge=0.0, le=180.0)

    @model_validator(mode="after")
    def _check_depth_and_bounds(self) -> "SdfGeometryIR":
        _check_tree_depth(self.root, node_id="<sdf>", field_path="root")
        norm_b = normalize_sdf_bounds(self.bounds, node_id="<sdf>", field_path="bounds")
        self.bounds = norm_b
        self.edge_length = clamp_sdf_edge_length(norm_b, self.edge_length, node_id="<sdf>")
        return self


class CsgSolidBoxIR(_StrictGeoIRModel):
    op: Literal["box"] = "box"
    size: tuple[float, float, float]
    center: bool = True
    scale: tuple[float, float, float] = (1.0, 1.0, 1.0)
    rotate_deg: tuple[float, float, float] = (0.0, 0.0, 0.0)
    translate: tuple[float, float, float] = (0.0, 0.0, 0.0)

    @field_validator("size")
    @classmethod
    def _check_size(cls, v: tuple[float, float, float]) -> tuple[float, float, float]:
        if any(x <= 0.0 for x in v):
            raise ValueError("csg box size extents must be > 0")
        return _r6_vec3(v)


class CsgSolidCylinderIR(_StrictGeoIRModel):
    op: Literal["cylinder"] = "cylinder"
    radius: float = Field(..., gt=0.0)
    top_radius: Optional[float] = Field(default=None, ge=0.0)
    height: float = Field(..., gt=0.0)
    segments: int = Field(default=32, ge=MIN_SEGMENTS, le=MAX_SEGMENTS)
    center: bool = True
    scale: tuple[float, float, float] = (1.0, 1.0, 1.0)
    rotate_deg: tuple[float, float, float] = (0.0, 0.0, 0.0)
    translate: tuple[float, float, float] = (0.0, 0.0, 0.0)


class CsgSolidConeIR(_StrictGeoIRModel):
    op: Literal["cone"] = "cone"
    radius: float = Field(..., gt=0.0)
    top_radius: float = Field(default=0.0, ge=0.0)
    height: float = Field(..., gt=0.0)
    segments: int = Field(default=32, ge=MIN_SEGMENTS, le=MAX_SEGMENTS)
    center: bool = True
    scale: tuple[float, float, float] = (1.0, 1.0, 1.0)
    rotate_deg: tuple[float, float, float] = (0.0, 0.0, 0.0)
    translate: tuple[float, float, float] = (0.0, 0.0, 0.0)


class CsgSolidSphereIR(_StrictGeoIRModel):
    op: Literal["sphere"] = "sphere"
    radius: float = Field(..., gt=0.0)
    segments: int = Field(default=32, ge=MIN_SEGMENTS, le=MAX_SEGMENTS)
    scale: tuple[float, float, float] = (1.0, 1.0, 1.0)
    rotate_deg: tuple[float, float, float] = (0.0, 0.0, 0.0)
    translate: tuple[float, float, float] = (0.0, 0.0, 0.0)


class CsgSolidExtrudeIR(_StrictGeoIRModel):
    op: Literal["extrude"] = "extrude"
    contours: list[list[tuple[float, float]]] = Field(..., min_length=1)
    height: float = Field(..., gt=0.0)
    divisions: int = Field(default=0, ge=0, le=128)
    twist_deg: float = 0.0
    scale_top: tuple[float, float] = (1.0, 1.0)
    center: bool = False
    scale: tuple[float, float, float] = (1.0, 1.0, 1.0)
    rotate_deg: tuple[float, float, float] = (0.0, 0.0, 0.0)
    translate: tuple[float, float, float] = (0.0, 0.0, 0.0)


class CsgSolidLatheIR(_StrictGeoIRModel):
    op: Literal["lathe"] = "lathe"
    contours: list[list[tuple[float, float]]] = Field(..., min_length=1)
    segments: int = Field(default=32, ge=MIN_SEGMENTS, le=MAX_SEGMENTS)
    revolve_deg: float = Field(default=360.0, gt=0.0, le=360.0)
    scale: tuple[float, float, float] = (1.0, 1.0, 1.0)
    rotate_deg: tuple[float, float, float] = (0.0, 0.0, 0.0)
    translate: tuple[float, float, float] = (0.0, 0.0, 0.0)


class CsgSolidMeshIR(_StrictGeoIRModel):
    op: Literal["mesh"] = "mesh"
    vertices: list[tuple[float, float, float]] = Field(..., min_length=3, max_length=MAX_MESH_VERTICES)
    faces: list[tuple[int, int, int]] = Field(..., min_length=1)
    scale: tuple[float, float, float] = (1.0, 1.0, 1.0)
    rotate_deg: tuple[float, float, float] = (0.0, 0.0, 0.0)
    translate: tuple[float, float, float] = (0.0, 0.0, 0.0)

    @model_validator(mode="after")
    def _validate_faces(self) -> "CsgSolidMeshIR":
        n_verts = len(self.vertices)
        for fi, tri in enumerate(self.faces):
            a, b, c = tri
            if a < 0 or b < 0 or c < 0 or a >= n_verts or b >= n_verts or c >= n_verts:
                raise ValueError(f"faces[{fi}] index {tri} out of bounds [0, {n_verts - 1}]")
            if a == b or b == c or a == c:
                raise ValueError(f"faces[{fi}] has duplicate vertex indices {tri}")
        return self


class CsgSolidSdfIR(_StrictGeoIRModel):
    op: Literal["sdf"] = "sdf"
    root: SdfNodeIR
    bounds: tuple[tuple[float, float, float], tuple[float, float, float]]
    edge_length: float = Field(..., gt=0.0)
    scale: tuple[float, float, float] = (1.0, 1.0, 1.0)
    rotate_deg: tuple[float, float, float] = (0.0, 0.0, 0.0)
    translate: tuple[float, float, float] = (0.0, 0.0, 0.0)


class CsgBoolNodeIR(_StrictGeoIRModel):
    op: Literal["union", "subtract", "intersect"]
    children: list["CsgNodeIR"] = Field(..., min_length=1)
    scale: tuple[float, float, float] = (1.0, 1.0, 1.0)
    rotate_deg: tuple[float, float, float] = (0.0, 0.0, 0.0)
    translate: tuple[float, float, float] = (0.0, 0.0, 0.0)

    @model_validator(mode="after")
    def _check_min_children(self) -> "CsgBoolNodeIR":
        if self.op in ("subtract", "intersect") and len(self.children) < 2:
            raise ValueError(f"csg '{self.op}' requires at least 2 children")
        return self


CsgNodeIR = Annotated[
    Union[
        CsgBoolNodeIR,
        CsgSolidBoxIR,
        CsgSolidCylinderIR,
        CsgSolidConeIR,
        CsgSolidSphereIR,
        CsgSolidExtrudeIR,
        CsgSolidLatheIR,
        CsgSolidMeshIR,
        CsgSolidSdfIR,
    ],
    Field(discriminator="op"),
]


class CsgGeometryIR(_StrictGeoIRModel):
    """Layer 3: Watertight recursive CSG solid tree evaluated via Manifold."""

    kind: Literal["csg"] = "csg"
    tree: CsgNodeIR
    smooth_angle: float = Field(default=35.0, ge=0.0, le=180.0)
    bounds: Optional[MeshRecipeBounds] = None

    @model_validator(mode="after")
    def _check_depth(self) -> "CsgGeometryIR":
        _check_tree_depth(self.tree, node_id="<csg>", field_path="tree")
        return self


SdfBoolNodeIR.model_rebuild()
SdfGeometryIR.model_rebuild()
CsgBoolNodeIR.model_rebuild()
CsgGeometryIR.model_rebuild()


def _check_tree_depth(node: Any, *, node_id: str, field_path: str, depth: int = 1) -> int:
    if depth > MAX_TREE_DEPTH:
        raise GeometryIRValidationError(
            node_id,
            field_path,
            f"recursion depth <= {MAX_TREE_DEPTH}",
            f"recursion depth {depth} exceeds max {MAX_TREE_DEPTH}",
            code="E_LIMIT",
        )
    max_seen = depth
    children = node.get("children") if isinstance(node, dict) else getattr(node, "children", None)
    if children is not None:
        for idx, ch in enumerate(children):
            max_seen = max(
                max_seen,
                _check_tree_depth(
                    ch,
                    node_id=node_id,
                    field_path=f"{field_path}.children[{idx}]",
                    depth=depth + 1,
                ),
            )
    nested_root = node.get("root") if isinstance(node, dict) else getattr(node, "root", None)
    if nested_root is not None:
        max_seen = max(
            max_seen,
            _check_tree_depth(
                nested_root,
                node_id=node_id,
                field_path=f"{field_path}.root",
                depth=depth + 1,
            ),
        )
    return max_seen


def _normalize_transform_fields(raw: dict[str, Any], node_id: str, field_path: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if "scale" in raw and raw["scale"] is not None:
        s = raw["scale"]
        if isinstance(s, (int, float)) and not isinstance(s, bool):
            sv = float(s)
            out["scale"] = (_r6(sv), _r6(sv), _r6(sv))
        elif isinstance(s, (list, tuple)) and len(s) == 3:
            out["scale"] = _r6_vec3((float(s[0]), float(s[1]), float(s[2])))
        else:
            raise GeometryIRValidationError(node_id, f"{field_path}.scale", "number or [sx, sy, sz]", f"got {s!r}")
    if "rotate_deg" in raw and raw["rotate_deg"] is not None:
        r = raw["rotate_deg"]
        if isinstance(r, (list, tuple)) and len(r) == 3:
            out["rotate_deg"] = _r6_vec3((float(r[0]), float(r[1]), float(r[2])))
        else:
            raise GeometryIRValidationError(node_id, f"{field_path}.rotate_deg", "[rx, ry, rz]", f"got {r!r}")
    if "translate" in raw and raw["translate"] is not None:
        t = raw["translate"]
        if isinstance(t, (list, tuple)) and len(t) == 3:
            out["translate"] = _r6_vec3((float(t[0]), float(t[1]), float(t[2])))
        else:
            raise GeometryIRValidationError(node_id, f"{field_path}.translate", "[tx, ty, tz]", f"got {t!r}")
    return out


def _normalize_contours(raw_spec: dict[str, Any], node_id: str, field_path: str) -> list[list[tuple[float, float]]]:
    contours: list[list[tuple[float, float]]] = []
    if "contours" in raw_spec and raw_spec["contours"] is not None:
        raw_cs = raw_spec["contours"]
        if not isinstance(raw_cs, list) or len(raw_cs) == 0:
            raise GeometryIRValidationError(node_id, f"{field_path}.contours", "non-empty list of 2D point lists", f"got {raw_cs!r}")
        for ci, c in enumerate(raw_cs):
            if not isinstance(c, list) or len(c) < 3:
                raise GeometryIRValidationError(node_id, f"{field_path}.contours[{ci}]", ">= 3 [x, y] points", f"got {c!r}")
            contours.append([_r6_vec2((float(p[0]), float(p[1]))) for p in c])
    elif "profile" in raw_spec and raw_spec["profile"] is not None:
        prof = raw_spec["profile"]
        if not isinstance(prof, list) or len(prof) < 3:
            raise GeometryIRValidationError(node_id, f"{field_path}.profile", ">= 3 [x, y] points", f"got {prof!r}")
        contours.append([_r6_vec2((float(p[0]), float(p[1]))) for p in prof])
        if raw_spec.get("holes"):
            for hi, h in enumerate(raw_spec["holes"]):
                if not isinstance(h, list) or len(h) < 3:
                    raise GeometryIRValidationError(node_id, f"{field_path}.holes[{hi}]", ">= 3 [x, y] points", f"got {h!r}")
                contours.append([_r6_vec2((float(p[0]), float(p[1]))) for p in h])
    else:
        raise GeometryIRValidationError(node_id, field_path, "'contours' or 'profile'", "missing 2D contour data")
    return contours


def _clamp_sdf_tree_and_build(
    raw: Any,
    *,
    node_id: str,
    field_path: str,
    depth: int = 1,
) -> dict[str, Any]:
    if depth > MAX_TREE_DEPTH:
        raise GeometryIRValidationError(
            node_id, field_path, f"recursion depth <= {MAX_TREE_DEPTH}", f"depth {depth} > {MAX_TREE_DEPTH}", code="E_LIMIT"
        )
    if not isinstance(raw, dict):
        raise GeometryIRValidationError(node_id, field_path, "mapping", f"got {type(raw).__name__}")
    if "expr" in raw or "code" in raw or "eval" in raw:
        raise GeometryIRValidationError(
            node_id, field_path, "structured SDF op ('sphere'|'box'|'cylinder'|'capsule'|smooth_*)", "arbitrary SDF expressions/eval are forbidden"
        )
    op = raw.get("op") or raw.get("type")
    if op not in ("sphere", "box", "cylinder", "capsule", "smooth_union", "smooth_subtract", "smooth_intersect"):
        raise GeometryIRValidationError(
            node_id, f"{field_path}.op", "sphere|box|cylinder|capsule|smooth_union|smooth_subtract|smooth_intersect", f"got {op!r}"
        )

    out: dict[str, Any] = {"op": op}
    out.update(_normalize_transform_fields(raw, node_id, field_path))

    if op in ("smooth_union", "smooth_subtract", "smooth_intersect"):
        children = raw.get("children")
        if not isinstance(children, list) or len(children) < 2:
            raise GeometryIRValidationError(node_id, f"{field_path}.children", "list of >= 2 SDF nodes", f"got {children!r}")
        k_val = raw.get("k", raw.get("smoothness", 0.05))
        if isinstance(k_val, bool) or not isinstance(k_val, (int, float)) or float(k_val) < 0.0:
            raise GeometryIRValidationError(node_id, f"{field_path}.k", "number >= 0", f"got {k_val!r}")
        out["k"] = _r6(float(k_val))
        out["children"] = [
            _clamp_sdf_tree_and_build(c, node_id=node_id, field_path=f"{field_path}.children[{i}]", depth=depth + 1)
            for i, c in enumerate(children)
        ]
        return out

    if op == "sphere":
        r = raw.get("radius")
        if isinstance(r, bool) or not isinstance(r, (int, float)) or float(r) <= 0.0:
            raise GeometryIRValidationError(node_id, f"{field_path}.radius", "number > 0", f"got {r!r}")
        out["radius"] = _r6(float(r))
    elif op == "box":
        sz = raw.get("size")
        if not isinstance(sz, (list, tuple)) or len(sz) != 3 or any(isinstance(v, bool) or not isinstance(v, (int, float)) or float(v) <= 0.0 for v in sz):
            raise GeometryIRValidationError(node_id, f"{field_path}.size", "[sx, sy, sz] > 0", f"got {sz!r}")
        out["size"] = _r6_vec3((float(sz[0]), float(sz[1]), float(sz[2])))
        if "radius" in raw and raw["radius"] is not None:
            out["radius"] = _r6(float(raw["radius"]))
    elif op == "cylinder":
        r = raw.get("radius")
        h = raw.get("height")
        if isinstance(r, bool) or not isinstance(r, (int, float)) or float(r) <= 0.0:
            raise GeometryIRValidationError(node_id, f"{field_path}.radius", "number > 0", f"got {r!r}")
        if isinstance(h, bool) or not isinstance(h, (int, float)) or float(h) <= 0.0:
            raise GeometryIRValidationError(node_id, f"{field_path}.height", "number > 0", f"got {h!r}")
        out["radius"] = _r6(float(r))
        out["height"] = _r6(float(h))
    elif op == "capsule":
        r = raw.get("radius")
        if isinstance(r, bool) or not isinstance(r, (int, float)) or float(r) <= 0.0:
            raise GeometryIRValidationError(node_id, f"{field_path}.radius", "number > 0", f"got {r!r}")
        out["radius"] = _r6(float(r))
        if raw.get("a") is not None and raw.get("b") is not None:
            a, b = raw["a"], raw["b"]
            if not isinstance(a, (list, tuple)) or len(a) != 3 or not isinstance(b, (list, tuple)) or len(b) != 3:
                raise GeometryIRValidationError(node_id, field_path, "3D points [a, b]", f"got a={a!r}, b={b!r}")
            out["a"] = _r6_vec3((float(a[0]), float(a[1]), float(a[2])))
            out["b"] = _r6_vec3((float(b[0]), float(b[1]), float(b[2])))
        elif raw.get("height") is not None:
            h = float(raw["height"])
            if h < 0.0:
                raise GeometryIRValidationError(node_id, f"{field_path}.height", "number >= 0", f"got {h!r}")
            out["height"] = _r6(h)
        else:
            raise GeometryIRValidationError(node_id, field_path, "'a'+'b' or 'height'", "missing capsule span")
    return out


def _clamp_csg_tree_and_build(
    raw: Any,
    *,
    node_id: str,
    field_path: str,
    depth: int = 1,
) -> dict[str, Any]:
    if depth > MAX_TREE_DEPTH:
        raise GeometryIRValidationError(
            node_id, field_path, f"recursion depth <= {MAX_TREE_DEPTH}", f"depth {depth} > {MAX_TREE_DEPTH}", code="E_LIMIT"
        )
    if not isinstance(raw, dict):
        raise GeometryIRValidationError(node_id, field_path, "mapping", f"got {type(raw).__name__}")
    op = raw.get("op")
    out: dict[str, Any] = {"op": op}
    out.update(_normalize_transform_fields(raw, node_id, field_path))

    if op in ("union", "subtract", "intersect"):
        children = raw.get("children")
        if not isinstance(children, list) or len(children) < (1 if op == "union" else 2):
            raise GeometryIRValidationError(
                node_id,
                f"{field_path}.children",
                f"list of >= {1 if op == 'union' else 2} CSG nodes",
                f"got {children!r}",
            )
        out["children"] = [
            _clamp_csg_tree_and_build(c, node_id=node_id, field_path=f"{field_path}.children[{i}]", depth=depth + 1)
            for i, c in enumerate(children)
        ]
        return out

    if op == "box":
        sz = raw.get("size")
        if not isinstance(sz, (list, tuple)) or len(sz) != 3 or any(float(v) <= 0.0 for v in sz):
            raise GeometryIRValidationError(node_id, f"{field_path}.size", "[sx, sy, sz] > 0", f"got {sz!r}")
        out["size"] = _r6_vec3((float(sz[0]), float(sz[1]), float(sz[2])))
        out["center"] = bool(raw.get("center", True))
        return out

    if op in ("cylinder", "cone"):
        r = raw.get("radius")
        h = raw.get("height")
        if isinstance(r, bool) or not isinstance(r, (int, float)) or float(r) <= 0.0:
            raise GeometryIRValidationError(node_id, f"{field_path}.radius", "number > 0", f"got {r!r}")
        if isinstance(h, bool) or not isinstance(h, (int, float)) or float(h) <= 0.0:
            raise GeometryIRValidationError(node_id, f"{field_path}.height", "number > 0", f"got {h!r}")
        out["radius"] = _r6(float(r))
        if op == "cone" or raw.get("top_radius") is not None:
            tr = float(raw.get("top_radius", 0.0))
            if tr < 0.0:
                raise GeometryIRValidationError(node_id, f"{field_path}.top_radius", "number >= 0", f"got {tr!r}")
            out["top_radius"] = _r6(tr)
        out["height"] = _r6(float(h))
        out["segments"] = clamp_segments(raw.get("segments", 32), field_path=f"{field_path}.segments", node_id=node_id)
        out["center"] = bool(raw.get("center", True))
        return out

    if op == "sphere":
        r = raw.get("radius")
        if isinstance(r, bool) or not isinstance(r, (int, float)) or float(r) <= 0.0:
            raise GeometryIRValidationError(node_id, f"{field_path}.radius", "number > 0", f"got {r!r}")
        out["radius"] = _r6(float(r))
        out["segments"] = clamp_segments(raw.get("segments", 32), field_path=f"{field_path}.segments", node_id=node_id)
        return out

    if op == "extrude":
        contours = _normalize_contours(raw, node_id, field_path)
        h = raw.get("height", raw.get("depth"))
        if isinstance(h, bool) or not isinstance(h, (int, float)) or float(h) <= 0.0:
            raise GeometryIRValidationError(node_id, f"{field_path}.height", "number > 0", f"got {h!r}")
        out["contours"] = contours
        out["height"] = _r6(float(h))
        out["divisions"] = max(0, min(128, int(raw.get("divisions", 0))))
        out["twist_deg"] = _r6(float(raw.get("twist_deg", 0.0)))
        st = raw.get("scale_top", 1.0)
        if isinstance(st, (list, tuple)) and len(st) == 2:
            out["scale_top"] = _r6_vec2((float(st[0]), float(st[1])))
        else:
            sv = float(st)
            out["scale_top"] = _r6_vec2((sv, sv))
        out["center"] = bool(raw.get("center", False))
        return out

    if op == "lathe":
        contours = _normalize_contours(raw, node_id, field_path)
        out["contours"] = contours
        out["segments"] = clamp_segments(raw.get("segments", 32), field_path=f"{field_path}.segments", node_id=node_id)
        rdeg = float(raw.get("revolve_deg", 360.0))
        if rdeg <= 0.0 or rdeg > 360.0:
            raise GeometryIRValidationError(node_id, f"{field_path}.revolve_deg", "(0, 360]", f"got {rdeg!r}")
        out["revolve_deg"] = _r6(rdeg)
        return out

    if op == "mesh":
        mesh_ir = _build_mesh_ir(raw, node_id=node_id, field_path=field_path)
        out["vertices"] = mesh_ir.vertices
        out["faces"] = mesh_ir.faces
        return out

    if op == "sdf":
        sdf_root = _clamp_sdf_tree_and_build(raw.get("root", raw), node_id=node_id, field_path=f"{field_path}.root", depth=depth + 1)
        norm_b = normalize_sdf_bounds(raw.get("bounds"), field_path=f"{field_path}.bounds", node_id=node_id)
        clamped_edge = clamp_sdf_edge_length(norm_b, raw.get("edge_length", 0.05), field_path=f"{field_path}.edge_length", node_id=node_id)
        out["root"] = sdf_root
        out["bounds"] = norm_b
        out["edge_length"] = clamped_edge
        return out

    raise GeometryIRValidationError(
        node_id,
        f"{field_path}.op",
        "union|subtract|intersect|box|cylinder|cone|sphere|extrude|lathe|mesh|sdf",
        f"got {op!r}",
    )


def _mesh_bounds(vertices: list[tuple[float, float, float]]) -> MeshRecipeBounds:
    xs = [v[0] for v in vertices]
    ys = [v[1] for v in vertices]
    zs = [v[2] for v in vertices]
    return MeshRecipeBounds(
        min=_r6_vec3((min(xs), min(ys), min(zs))),
        max=_r6_vec3((max(xs), max(ys), max(zs))),
    )


def _build_mesh_ir(raw: dict[str, Any], *, node_id: str, field_path: str) -> MeshGeometryIR:
    verts_raw = raw.get("vertices")
    faces_raw = raw.get("faces")
    if not isinstance(verts_raw, list) or len(verts_raw) < 3:
        raise GeometryIRValidationError(node_id, f"{field_path}.vertices", f"list of [3..{MAX_MESH_VERTICES}] 3D vertices", f"got {len(verts_raw) if isinstance(verts_raw, list) else type(verts_raw).__name__}")
    if len(verts_raw) > MAX_MESH_VERTICES:
        raise GeometryIRValidationError(
            node_id,
            f"{field_path}.vertices",
            f"<= {MAX_MESH_VERTICES} vertices",
            f"mesh has {len(verts_raw)} vertices exceeding max {MAX_MESH_VERTICES}",
            code="E_LIMIT",
        )
    if not isinstance(faces_raw, list) or len(faces_raw) == 0:
        raise GeometryIRValidationError(node_id, f"{field_path}.faces", "non-empty list of [i0, i1, i2] triangles", f"got {faces_raw!r}")

    verts: list[tuple[float, float, float]] = []
    for vi, v in enumerate(verts_raw):
        if not isinstance(v, (list, tuple)) or len(v) != 3:
            raise GeometryIRValidationError(node_id, f"{field_path}.vertices[{vi}]", "[x, y, z]", f"got {v!r}")
        verts.append(_r6_vec3((float(v[0]), float(v[1]), float(v[2]))))

    faces: list[tuple[int, int, int]] = []
    n_verts = len(verts)
    for fi, f in enumerate(faces_raw):
        if not isinstance(f, (list, tuple)) or len(f) != 3:
            raise GeometryIRValidationError(node_id, f"{field_path}.faces[{fi}]", "triangle [i0, i1, i2]", f"got {f!r}")
        i0, i1, i2 = int(f[0]), int(f[1]), int(f[2])
        if min(i0, i1, i2) < 0 or max(i0, i1, i2) >= n_verts:
            raise GeometryIRValidationError(
                node_id,
                f"{field_path}.faces[{fi}]",
                f"indices in [0, {n_verts - 1}]",
                f"triangle index {(i0, i1, i2)} out of bounds",
            )
        if i0 == i1 or i1 == i2 or i0 == i2:
            raise GeometryIRValidationError(
                node_id, f"{field_path}.faces[{fi}]", "3 distinct vertex indices", f"degenerate face {(i0, i1, i2)}"
            )
        faces.append((i0, i1, i2))

    smooth_angle = float(raw.get("smooth_angle", 35.0))
    if not (0.0 <= smooth_angle <= 180.0):
        raise GeometryIRValidationError(node_id, f"{field_path}.smooth_angle", "number in [0, 180]", f"got {smooth_angle}")

    return MeshGeometryIR(
        kind="mesh",
        vertices=verts,
        faces=faces,
        smooth_angle=_r6(smooth_angle),
        bounds=_mesh_bounds(verts),
    )


def _estimate_extrude_bounds(contours: list[list[tuple[float, float]]], height: float, scale_top: tuple[float, float], center: bool) -> MeshRecipeBounds:
    xs = [p[0] for c in contours for p in c]
    ys = [p[1] for c in contours for p in c]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    sx = max(1.0, abs(scale_top[0]))
    sy = max(1.0, abs(scale_top[1]))
    cx = 0.5 * (min_x + max_x)
    cy = 0.5 * (min_y + max_y)
    half_x = max(abs(min_x), abs(max_x), abs(cx) + abs(max_x - min_x) * 0.5 * sx)
    half_y = max(abs(min_y), abs(max_y), abs(cy) + abs(max_y - min_y) * 0.5 * sy)
    z0, z1 = (-0.5 * height, 0.5 * height) if center else (0.0, height)
    return MeshRecipeBounds(
        min=_r6_vec3((min(min_x, -half_x), min(min_y, -half_y), z0)),
        max=_r6_vec3((max(max_x, half_x), max(max_y, half_y), z1)),
    )


def _estimate_lathe_bounds(contours: list[list[tuple[float, float]]]) -> MeshRecipeBounds:
    max_r = max(p[0] for c in contours for p in c)
    zs = [p[1] for c in contours for p in c]
    return MeshRecipeBounds(
        min=_r6_vec3((-max_r, -max_r, min(zs))),
        max=_r6_vec3((max_r, max_r, max(zs))),
    )


def _estimate_csg_node_bounds(node: dict[str, Any]) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    op = node["op"]
    if op == "box":
        sx, sy, sz = node["size"]
        if node.get("center", True):
            lo, hi = (-0.5 * sx, -0.5 * sy, -0.5 * sz), (0.5 * sx, 0.5 * sy, 0.5 * sz)
        else:
            lo, hi = (0.0, 0.0, 0.0), (sx, sy, sz)
    elif op in ("cylinder", "cone"):
        r = max(float(node["radius"]), float(node.get("top_radius") or 0.0))
        h = float(node["height"])
        if node.get("center", True):
            lo, hi = (-r, -r, -0.5 * h), (r, r, 0.5 * h)
        else:
            lo, hi = (-r, -r, 0.0), (r, r, h)
    elif op == "sphere":
        r = float(node["radius"])
        lo, hi = (-r, -r, -r), (r, r, r)
    elif op == "extrude":
        eb = _estimate_extrude_bounds(node["contours"], node["height"], tuple(node["scale_top"]), node.get("center", False))
        lo, hi = eb.min, eb.max
    elif op == "lathe":
        lb = _estimate_lathe_bounds(node["contours"])
        lo, hi = lb.min, lb.max
    elif op == "mesh":
        mb = _mesh_bounds(node["vertices"])
        lo, hi = mb.min, mb.max
    elif op == "sdf":
        lo, hi = node["bounds"]
    else:
        cboxes = [_estimate_csg_node_bounds(c) for c in node["children"]]
        if op == "subtract":
            lo, hi = cboxes[0]
        elif op == "intersect":
            lo = tuple(max(b[0][i] for b in cboxes) for i in range(3))  # type: ignore[assignment]
            hi = tuple(min(b[1][i] for b in cboxes) for i in range(3))  # type: ignore[assignment]
            if any(lo[i] > hi[i] for i in range(3)):
                lo, hi = cboxes[0]
        else:
            lo = tuple(min(b[0][i] for b in cboxes) for i in range(3))  # type: ignore[assignment]
            hi = tuple(max(b[1][i] for b in cboxes) for i in range(3))  # type: ignore[assignment]

    sx, sy, sz = node.get("scale", (1.0, 1.0, 1.0))
    rx, ry, rz = node.get("rotate_deg", (0.0, 0.0, 0.0))
    tx, ty, tz = node.get("translate", (0.0, 0.0, 0.0))
    corners = []
    rxr, ryr, rzr = math.radians(rx), math.radians(ry), math.radians(rz)
    cx, sx_r = math.cos(rxr), math.sin(rxr)
    cy, sy_r = math.cos(ryr), math.sin(ryr)
    cz, sz_r = math.cos(rzr), math.sin(rzr)
    for x in (lo[0], hi[0]):
        for y in (lo[1], hi[1]):
            for z in (lo[2], hi[2]):
                px, py, pz = x * sx, y * sy, z * sz
                if rxr:
                    py, pz = py * cx - pz * sx_r, py * sx_r + pz * cx
                if ryr:
                    px, pz = px * cy + pz * sy_r, -px * sy_r + pz * cy
                if rzr:
                    px, py = px * cz - py * sz_r, px * sz_r + py * cz
                corners.append((px + tx, py + ty, pz + tz))
    return (
        _r6_vec3((min(c[0] for c in corners), min(c[1] for c in corners), min(c[2] for c in corners))),
        _r6_vec3((max(c[0] for c in corners), max(c[1] for c in corners), max(c[2] for c in corners))),
    )


def lower_tube_to_mesh_ir(raw: dict[str, Any], *, node_id: str, field_path: str = "geometry") -> MeshGeometryIR:
    """Tessellates a declarative `tube` spec into a canonical indexed `MeshGeometryIR` using Bishop frames."""
    try:
        from engine_geometry.tube import build_tube
        from engine_geometry.types import GeometryError
    except ImportError as exc:  # pragma: no cover
        raise GeometryIRValidationError(node_id, field_path, "engine_geometry installed", str(exc)) from exc

    path = raw.get("path")
    if not isinstance(path, list) or len(path) < 2:
        raise GeometryIRValidationError(node_id, f"{field_path}.path", "list of >= 2 [x, y, z] points", f"got {path!r}")

    radial_raw = raw.get("radial_segments", raw.get("segments", 16))
    tubular_raw = raw.get("tubular_segments", raw.get("path_segments", 8))
    radial_segs = clamp_segments(radial_raw, field_path=f"{field_path}.radial_segments", node_id=node_id)
    tubular_segs = clamp_segments(tubular_raw, field_path=f"{field_path}.tubular_segments", node_id=node_id)

    smooth_angle = float(raw.get("smooth_angle", raw.get("crease_deg", 35.0)))
    if not (0.0 <= smooth_angle <= 180.0):
        raise GeometryIRValidationError(node_id, f"{field_path}.smooth_angle", "number in [0, 180]", f"got {smooth_angle}")

    closed = bool(raw.get("closed", False))
    cap = str(raw.get("cap", "flat"))
    radius = raw.get("radius")
    radii = raw.get("radii")

    try:
        mesh_data = build_tube(
            path,
            radius=float(radius) if radius is not None else None,
            radii=[float(r) for r in radii] if radii is not None else None,
            segments=radial_segs,
            path_segments=tubular_segs,
            cap=cap,
            crease_deg=smooth_angle,
            closed=closed,
            max_segments=MAX_SEGMENTS,
            max_path_segments=MAX_SEGMENTS,
        )
    except GeometryError as exc:
        raise GeometryIRValidationError(node_id, f"{field_path}.path", "valid non-degenerate tube path", exc.message, code=exc.code) from exc

    verts = [_r6_vec3(v) for v in mesh_data.vertices]
    if len(verts) > MAX_MESH_VERTICES:
        raise GeometryIRValidationError(
            node_id, field_path, f"<= {MAX_MESH_VERTICES} vertices", f"tessellated tube has {len(verts)} vertices", code="E_LIMIT"
        )
    faces = [(int(f[0]), int(f[1]), int(f[2])) for f in mesh_data.faces]
    return MeshGeometryIR(
        kind="mesh",
        vertices=verts,
        faces=faces,
        smooth_angle=_r6(smooth_angle),
        bounds=_mesh_bounds(verts),
    )


def validate_and_lower_geometry(
    kind: str,
    raw: dict[str, Any],
    *,
    node_id: str = "<part>",
    field_path: str = "part",
) -> Union[ExtrudeGeometryIR, LatheGeometryIR, MeshGeometryIR, CsgGeometryIR, SdfGeometryIR]:
    """Validates any of the 5-layer geometry kinds and lowers `tube` into `MeshGeometryIR`."""
    if kind == "extrude":
        contours = _normalize_contours(raw, node_id, field_path)
        h = raw.get("height", raw.get("depth"))
        if isinstance(h, bool) or not isinstance(h, (int, float)) or float(h) <= 0.0:
            raise GeometryIRValidationError(node_id, f"{field_path}.height", "number > 0", f"got {h!r}")
        st_raw = raw.get("scale_top", 1.0)
        if isinstance(st_raw, (list, tuple)) and len(st_raw) == 2:
            scale_top = _r6_vec2((float(st_raw[0]), float(st_raw[1])))
        else:
            sv = float(st_raw)
            scale_top = _r6_vec2((sv, sv))
        center = bool(raw.get("center", False))
        divisions = max(0, min(MAX_SEGMENTS, int(raw.get("divisions", 0))))
        twist_deg = _r6(float(raw.get("twist_deg", 0.0)))
        smooth_angle = _r6(float(raw.get("smooth_angle", 35.0)))
        bounds = _estimate_extrude_bounds(contours, float(h), scale_top, center)
        return ExtrudeGeometryIR(
            kind="extrude",
            contours=contours,
            height=_r6(float(h)),
            divisions=divisions,
            twist_deg=twist_deg,
            scale_top=scale_top,
            center=center,
            smooth_angle=smooth_angle,
            bounds=bounds,
        )

    if kind == "lathe":
        contours = _normalize_contours(raw, node_id, field_path)
        segs = clamp_segments(raw.get("segments", 32), field_path=f"{field_path}.segments", node_id=node_id)
        rdeg = float(raw.get("revolve_deg", 360.0))
        if rdeg <= 0.0 or rdeg > 360.0:
            raise GeometryIRValidationError(node_id, f"{field_path}.revolve_deg", "(0, 360]", f"got {rdeg!r}")
        smooth_angle = _r6(float(raw.get("smooth_angle", 35.0)))
        bounds = _estimate_lathe_bounds(contours)
        return LatheGeometryIR(
            kind="lathe",
            contours=contours,
            segments=segs,
            revolve_deg=_r6(rdeg),
            smooth_angle=smooth_angle,
            bounds=bounds,
        )

    if kind == "tube":
        return lower_tube_to_mesh_ir(raw, node_id=node_id, field_path=field_path)

    if kind == "mesh":
        return _build_mesh_ir(raw, node_id=node_id, field_path=field_path)

    if kind == "csg":
        tree_raw = raw.get("tree") if "tree" in raw else {"op": raw.get("op"), "children": raw.get("children")}
        tree_dict = _clamp_csg_tree_and_build(tree_raw, node_id=node_id, field_path=f"{field_path}.tree")
        bmin, bmax = _estimate_csg_node_bounds(tree_dict)
        smooth_angle = _r6(float(raw.get("smooth_angle", 35.0)))
        return CsgGeometryIR(
            kind="csg",
            tree=tree_dict,  # type: ignore[arg-type]
            smooth_angle=smooth_angle,
            bounds=MeshRecipeBounds(min=bmin, max=bmax),
        )

    if kind == "sdf":
        root_raw = raw.get("root") if "root" in raw else {"op": raw.get("op"), "children": raw.get("children"), **{k: raw[k] for k in ("radius", "size", "height", "a", "b", "k", "smoothness", "scale", "rotate_deg", "translate") if k in raw}}
        root_dict = _clamp_sdf_tree_and_build(root_raw, node_id=node_id, field_path=f"{field_path}.root")
        norm_b = normalize_sdf_bounds(raw.get("bounds"), field_path=f"{field_path}.bounds", node_id=node_id)
        clamped_edge = clamp_sdf_edge_length(
            norm_b,
            raw.get("edge_length", 0.05),
            field_path=f"{field_path}.edge_length",
            node_id=node_id,
        )
        smooth_angle = _r6(float(raw.get("smooth_angle", 45.0)))
        return SdfGeometryIR(
            kind="sdf",
            root=root_dict,  # type: ignore[arg-type]
            bounds=norm_b,
            edge_length=clamped_edge,
            smooth_angle=smooth_angle,
        )

    raise GeometryIRValidationError(node_id, field_path, "extrude|lathe|tube|mesh|csg|sdf", f"unsupported kind {kind!r}")
