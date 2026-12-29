"""Stage 1 rest-pose layout: AABBs, anchors, height normalization, dynamic attach, and camera framing."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import math
from typing import Any

from engine_ir.models import round_ir_float

from .colors import parse_color_srgb_to_linear
from .data import deg_to_rad, get_constants, get_material_presets
from .errors import SourceLocation, Stage1Diagnostic, Stage1Error
from .resolve import ResolvedConfig
from .schema.config_schema import (
    BevelConfig,
    BumpConfig,
    CameraConfig,
    EmissionConfig,
    MaterialOverrideConfig,
    PartConfig,
    RoughnessVariationConfig,
    lookup_source_loc,
)

VIEW_DIRECTIONS: dict[str, tuple[float, float, float]] = {
    "front": (0.0, -1.0, 0.0),
    "back": (0.0, 1.0, 0.0),
    "left": (-1.0, 0.0, 0.0),
    "right": (1.0, 0.0, 0.0),
    "three_quarter": (0.707107, -0.707107, 0.0),
}

TOP_CAMERA_ROTATION_EULER: tuple[float, float, float] = (0.0, 0.0, 0.0)


def derive_roughness_noise_seed(scene_seed: int, node_id: str) -> int:
    """Derives deterministic noise seed from `<seed>:<node id>` (first 4 bytes of SHA-256, Section 22.1)."""
    digest = hashlib.sha256(f"{int(scene_seed)}:{node_id}".encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big")


@dataclass(frozen=True)
class AABB:
    """Axis-aligned bounding box in meters."""

    min_pt: tuple[float, float, float]
    max_pt: tuple[float, float, float]

    @property
    def center(self) -> tuple[float, float, float]:
        return (
            (self.min_pt[0] + self.max_pt[0]) / 2.0,
            (self.min_pt[1] + self.max_pt[1]) / 2.0,
            (self.min_pt[2] + self.max_pt[2]) / 2.0,
        )

    @property
    def size(self) -> tuple[float, float, float]:
        return (
            self.max_pt[0] - self.min_pt[0],
            self.max_pt[1] - self.min_pt[1],
            self.max_pt[2] - self.min_pt[2],
        )

    def translated(self, delta: tuple[float, float, float]) -> "AABB":
        return AABB(
            (self.min_pt[0] + delta[0], self.min_pt[1] + delta[1], self.min_pt[2] + delta[2]),
            (self.max_pt[0] + delta[0], self.max_pt[1] + delta[1], self.max_pt[2] + delta[2]),
        )

    def scaled_from_origin(self, scale_factor: float) -> "AABB":
        s = float(scale_factor)
        return AABB(
            (self.min_pt[0] * s, self.min_pt[1] * s, self.min_pt[2] * s),
            (self.max_pt[0] * s, self.max_pt[1] * s, self.max_pt[2] * s),
        )

    def anchor(self, name: str) -> tuple[float, float, float]:
        cx, cy, cz = self.center
        anchors = {
            "top": (cx, cy, self.max_pt[2]),
            "bottom": (cx, cy, self.min_pt[2]),
            "left_edge": (self.min_pt[0], cy, cz),
            "right_edge": (self.max_pt[0], cy, cz),
            "front_edge": (cx, self.min_pt[1], cz),
            "back_edge": (cx, self.max_pt[1], cz),
            "center": (cx, cy, cz),
        }
        return anchors[name]

    @staticmethod
    def union(boxes: list["AABB"]) -> "AABB":
        return AABB(
            (
                min(b.min_pt[0] for b in boxes),
                min(b.min_pt[1] for b in boxes),
                min(b.min_pt[2] for b in boxes),
            ),
            (
                max(b.max_pt[0] for b in boxes),
                max(b.max_pt[1] for b in boxes),
                max(b.max_pt[2] for b in boxes),
            ),
        )


@dataclass(frozen=True)
class LayoutNode:
    """Resolved object/part/camera IR-ready node from layout."""

    id: str
    src: SourceLocation
    parent: str | None
    attach: dict[str, str] | None
    pivot: tuple[float, float, float] | None
    geometry: dict[str, Any]
    material: dict[str, Any] | None
    location: tuple[float, float, float]
    deform: dict[str, Any]
    pre_subdivide: dict[str, Any] | None = None
    shading: dict[str, Any] | None = None
    track_to: str | None = None
    rotation_euler: tuple[float, float, float] = (0.0, 0.0, 0.0)
    scale: tuple[float, float, float] = (1.0, 1.0, 1.0)
    anchors: dict[str, tuple[float, float, float]] | None = None


@dataclass(frozen=True)
class CameraSpecResolved:
    """Resolved rest pose for one named camera."""

    id: str
    view: str
    shot: str
    location: tuple[float, float, float]
    look_at: tuple[float, float, float]
    lens_mm: float
    sensor_width_mm: float
    dof: dict[str, Any] | None
    is_top_view: bool
    src: SourceLocation
    framing_distance_m: float
    clip_start_m: float
    clip_end_m: float
    fit: str = "sphere"
    fill_achieved: tuple[float, float] | None = None


def _cross3(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _dot3(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _normalize3(v: tuple[float, float, float]) -> tuple[float, float, float]:
    mag = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    if mag <= 0.0:
        return (0.0, 0.0, 0.0)
    return (v[0] / mag, v[1] / mag, v[2] / mag)


def _box_corners(box: AABB) -> list[tuple[float, float, float]]:
    x0, y0, z0 = box.min_pt
    x1, y1, z1 = box.max_pt
    return [
        (cx, cy, cz)
        for cx in (x0, x1)
        for cy in (y0, y1)
        for cz in (z0, z1)
    ]


def compute_camera_clip(distance_m: float) -> tuple[float, float]:
    """Scales near/far clip planes to the camera framing distance."""
    clip_start = round(max(0.0005, 0.01 * distance_m), 6)
    clip_end = round(max(100.0, 20.0 * distance_m), 6)
    return clip_start, clip_end


def check_subpixel_features(
    part_bounds: list[tuple[str, tuple[float, float, float], SourceLocation]],
    distance_m: float,
    h_fov_rad: float,
    width_px: int,
) -> list[Stage1Diagnostic]:
    """Warns when a part's every dimension is smaller than one pixel."""
    if distance_m <= 0.0 or width_px <= 0:
        return []
    pixel_footprint = 2.0 * distance_m * math.tan(h_fov_rad / 2.0) / float(width_px)
    warnings: list[Stage1Diagnostic] = []
    for node_id, (sx, sy, sz), src in part_bounds:
        max_dim = max(sx, sy, sz)
        if max_dim < pixel_footprint:
            warnings.append(
                Stage1Diagnostic(
                    "W_SUBPIXEL_FEATURE",
                    f"part '{node_id}' max extent ({max_dim:.5f} m) is smaller than "
                    f"one pixel ({pixel_footprint:.5f} m) at framing distance {distance_m:.3f} m",
                    src,
                )
            )
    return warnings


def compute_pre_subdivide(segments_on_axis: int, src: SourceLocation) -> dict[str, Any] | None:
    """Computes `SIMPLE` pre-subdivision levels to reach >= 16 vertex rows, or raises `E_DENSITY_LOW`."""
    if segments_on_axis <= 0:
        raise Stage1Error(
            [
                Stage1Diagnostic(
                    "E_DENSITY_LOW",
                    f"Mesh has {segments_on_axis} vertex rows along bend axis; cannot subdivide to >= 16",
                    src,
                )
            ]
        )
    if segments_on_axis >= 16:
        return None
    levels = 0
    count = segments_on_axis
    while count < 16:
        levels += 1
        count *= 2
    if levels > 4:
        raise Stage1Error(
            [
                Stage1Diagnostic(
                    "E_DENSITY_LOW",
                    f"Mesh requires {levels} subdivision levels to reach 16 rows (max 4)",
                    src,
                )
            ]
        )
    return {"levels": levels, "mode": "SIMPLE"}


@dataclass(frozen=True)
class LayoutResult:
    """Complete rest-pose layout, world AABBs, rest scales, and camera framing."""

    nodes: list[LayoutNode]
    node_locations: dict[str, tuple[float, float, float]]
    node_pivots: dict[str, tuple[float, float, float] | None]
    node_scales: dict[str, tuple[float, float, float]]
    camera: dict[str, Any] | None
    cameras: dict[str, CameraSpecResolved] = field(default_factory=dict)
    default_camera_id: str = "main"
    warnings: list[Stage1Diagnostic] = field(default_factory=list)


def _part_size_vec(part: PartConfig) -> tuple[float, float, float]:
    assert part.size is not None
    if isinstance(part.size, tuple):
        return (float(part.size[0]), float(part.size[1]), float(part.size[2]))
    s = float(part.size)
    return (s, s, s)


def _default_segments(shape: str) -> int:
    if shape == "box":
        return 1
    return 32


_PBR2_SCALAR_FIELDS: tuple[str, ...] = (
    "anisotropy",
    "anisotropy_rotation",
    "clearcoat",
    "clearcoat_roughness",
    "sheen",
    "subsurface",
)

_MATERIAL_ATTRS: tuple[str, ...] = (
    "material",
    "color",
    "roughness",
    "metallic",
    "emission",
    "transmission",
    "ior",
    "roughness_variation",
    *_PBR2_SCALAR_FIELDS,
    "bump",
)


_P1_PART_ATTRS: tuple[str, ...] = (
    "material",
    "roughness",
    "metallic",
    "emission",
    "transmission",
    "ior",
    "roughness_variation",
    *_PBR2_SCALAR_FIELDS,
    "bump",
    "smooth",
    "bevel",
)


def _has_any_p1_features(resolved: ResolvedConfig) -> bool:
    """Returns True if the config uses any IR 0.2.0 look-dev features."""
    model = resolved.model
    if model.scene.sky is not None or model.scene.color_management is not None:
        return True
    if model.post is not None and model.post.glare is not None:
        return True
    if hasattr(model.output, "color_management") and model.output.color_management is not None:
        return True
    for obj in model.objects.values():
        for part in obj.parts.values():
            if any(getattr(part, attr) is not None for attr in _P1_PART_ATTRS):
                return True
    return False


def _resolve_noise_block(
    part_val: Any,
    preset_val: Any,
    primary_key: str,
    default_scale: float,
    derived_seed: int,
) -> dict[str, Any] | None:
    """Resolves seeded noise parameters (`roughness_variation` or `bump`) from part or preset."""
    if part_val is not None:
        if hasattr(part_val, primary_key):
            seed = part_val.seed if part_val.seed is not None else derived_seed
            return {
                primary_key: float(getattr(part_val, primary_key)),
                "scale": float(part_val.scale),
                "seed": int(seed),
            }
        return {
            primary_key: float(part_val),
            "scale": default_scale,
            "seed": int(derived_seed),
        }
    if isinstance(preset_val, dict):
        return {
            primary_key: float(preset_val[primary_key]),
            "scale": float(preset_val.get("scale", default_scale)),
            "seed": int(derived_seed),
        }
    return None


def _resolve_part_material(
    part: PartConfig | MaterialOverrideConfig,
    node_id: str,
    part_path: str,
    smap: dict[str, SourceLocation],
    material_presets: dict[str, Any],
    default_roughness: float,
    default_metallic: float,
    scene_seed: int,
) -> dict[str, Any]:
    """Resolves preset + explicit part material overrides into a canonical `MaterialIR` dict."""
    preset_spec: dict[str, Any] = dict(material_presets[part.material]) if part.material is not None else {}

    color_str = part.color if part.color is not None else str(preset_spec.get("color", "gray"))
    color_loc = lookup_source_loc(
        smap,
        f"{part_path}.color" if part.color is not None else (f"{part_path}.material" if part.material is not None else part_path),
    )
    rgba = parse_color_srgb_to_linear(color_str, color_loc)

    roughness = float(part.roughness) if part.roughness is not None else float(preset_spec.get("roughness", default_roughness))
    metallic = float(part.metallic) if part.metallic is not None else float(preset_spec.get("metallic", default_metallic))

    transmission: float | None = None
    if part.transmission is not None:
        transmission = float(part.transmission)
    elif preset_spec.get("transmission") is not None:
        transmission = float(preset_spec["transmission"])

    ior: float | None = None
    if part.ior is not None:
        ior = float(part.ior)
    elif preset_spec.get("ior") is not None:
        ior = float(preset_spec["ior"])

    emission_ir: dict[str, Any] | None = None
    if part.emission is not None:
        em_loc = lookup_source_loc(smap, f"{part_path}.emission")
        if isinstance(part.emission, EmissionConfig):
            em_rgb = parse_color_srgb_to_linear(part.emission.color, em_loc)[:3]
            em_strength = float(part.emission.strength)
        else:
            em_rgb = parse_color_srgb_to_linear(part.emission, em_loc)[:3]
            em_strength = 1.0
        emission_ir = {"color": em_rgb, "strength": em_strength}
    elif preset_spec.get("emission") is not None:
        pem = preset_spec["emission"]
        em_loc = lookup_source_loc(smap, f"{part_path}.material")
        em_rgb = parse_color_srgb_to_linear(pem["color"], em_loc)[:3]
        emission_ir = {"color": em_rgb, "strength": float(pem.get("strength", 1.0))}

    derived_seed = derive_roughness_noise_seed(scene_seed, node_id)
    rv_ir = _resolve_noise_block(
        part.roughness_variation,
        preset_spec.get("roughness_variation"),
        "amount",
        5.0,
        derived_seed,
    )
    bump_ir = _resolve_noise_block(
        part.bump,
        preset_spec.get("bump"),
        "strength",
        10.0,
        derived_seed,
    )

    mat_out: dict[str, Any] = {
        "color": rgba,
        "roughness": roughness,
        "metallic": metallic,
    }
    if emission_ir is not None:
        mat_out["emission"] = emission_ir
    if transmission is not None:
        mat_out["transmission"] = transmission
    if ior is not None:
        mat_out["ior"] = ior
    if rv_ir is not None:
        mat_out["roughness_variation"] = rv_ir
    for field_name in _PBR2_SCALAR_FIELDS:
        val = getattr(part, field_name)
        if val is not None:
            mat_out[field_name] = float(val)
        elif preset_spec.get(field_name) is not None:
            mat_out[field_name] = float(preset_spec[field_name])
    if bump_ir is not None:
        mat_out["bump"] = bump_ir
    return mat_out


def _resolve_part_shading(
    part: PartConfig,
    size_vec: tuple[float, float, float],
    enable_p1_defaults: bool,
) -> dict[str, Any] | None:
    """Resolves `ShadingIR` (`smooth` + `bevel`) for a primitive part (Section 22.5)."""
    if part.shape is None:
        return None
    if not enable_p1_defaults:
        return None

    if part.smooth is not None:
        smooth = bool(part.smooth)
    else:
        smooth = part.shape in ("sphere", "cylinder", "cone")

    bevel_ir: dict[str, Any] | None = None
    if part.bevel == "none":
        bevel_ir = None
    elif isinstance(part.bevel, BevelConfig):
        bevel_ir = {
            "width_m": float(part.bevel.width),
            "segments": int(part.bevel.segments),
            "angle_limit_rad": round_ir_float(deg_to_rad(part.bevel.angle_limit_deg)),
            "clamp_overlap": bool(part.bevel.clamp_overlap),
        }
    elif part.bevel is not None:
        bevel_ir = {
            "width_m": float(part.bevel),
            "segments": 2,
            "angle_limit_rad": 0.523599,
            "clamp_overlap": True,
        }
    elif part.shape == "box":
        default_w = round_ir_float(min(0.008, 0.1 * min(size_vec)))
        bevel_ir = {
            "width_m": default_w,
            "segments": 2,
            "angle_limit_rad": 0.523599,
            "clamp_overlap": True,
        }

    return {"smooth": smooth, "bevel": bevel_ir}


def _layout_object_parts(
    obj_name: str,
    parts: dict[str, PartConfig],
    part_pivots: dict[str, str],
    part_bends: dict[str, str],
    part_bend_pivots: dict[str, str],
    asset_infos: dict[str, tuple[str, dict[str, Any]]],
    font_asset_ids: dict[str, str],
    smap: dict[str, SourceLocation],
    material_presets: dict[str, Any],
    default_roughness: float,
    default_metallic: float,
    scene_seed: int,
    enable_p1_defaults: bool,
    decal_asset_ids: dict[str, str] | None = None,
    custom_anchors: dict[str, tuple[float, float, float]] | None = None,
) -> tuple[list[LayoutNode], AABB, dict[str, AABB], dict[str, tuple[float, float, float]]]:
    """Computes local transforms, rest scales, and object-frame AABBs for all parts of one object."""
    ordered_names: list[str] = []
    visited: set[str] = set()

    def visit(pname: str) -> None:
        if pname in visited:
            return
        att = parts[pname].attach_to
        if att is not None:
            target_part = att.split(".", 1)[0]
            visit(target_part)
        visited.add(pname)
        ordered_names.append(pname)

    for pname in parts:
        visit(pname)

    part_obj_boxes: dict[str, AABB] = {}
    part_obj_origins: dict[str, tuple[float, float, float]] = {}
    part_nodes_by_name: dict[str, LayoutNode] = {}

    for pname in ordered_names:
        part = parts[pname]
        part_key = f"{obj_name}.{pname}"
        part_path = f"objects.{obj_name}.parts.{pname}"
        part_loc_src = lookup_source_loc(smap, part_path)
        ox, oy = float(part.offset[0]), float(part.offset[1])
        elev = float(part.elevation)
        part_scale_vec: tuple[float, float, float] = (1.0, 1.0, 1.0)
        part_rot_euler: tuple[float, float, float] = (0.0, 0.0, 0.0)
        is_recipe = part.recipe is not None or part.src is not None

        if part.recipe is not None and part.recipe.get("kind") == "decal":
            bmin = part.recipe["bounds"]["min"]
            bmax = part.recipe["bounds"]["max"]
            local_box = AABB(
                (float(bmin[0]), float(bmin[1]), float(bmin[2])),
                (float(bmax[0]), float(bmax[1]), float(bmax[2])),
            )
            geometry_ir = {
                "kind": "decal",
                "asset_id": (decal_asset_ids or {})[part_key],
                "size": tuple(float(v) for v in part.recipe["size"]),
                "facing": part.recipe["facing"],
                "emission_strength": float(part.recipe["emission_strength"]),
                "roughness": float(part.recipe["roughness"]),
            }
            material_ir = None
            shading_ir = None
            pre_subdivide_ir = None
        elif part.recipe is not None:
            raw_bounds = part.recipe.get("bounds")
            if isinstance(raw_bounds, dict) and "min" in raw_bounds and "max" in raw_bounds:
                bmin = raw_bounds["min"]
                bmax = raw_bounds["max"]
            elif isinstance(raw_bounds, (list, tuple)) and len(raw_bounds) == 2:
                bmin, bmax = raw_bounds[0], raw_bounds[1]
            else:
                bmin = (-0.5, -0.5, -0.5)
                bmax = (0.5, 0.5, 0.5)
            local_box = AABB(
                (float(bmin[0]), float(bmin[1]), float(bmin[2])),
                (float(bmax[0]), float(bmax[1]), float(bmax[2])),
            )
            geometry_ir = dict(part.recipe)
            material_ir = _resolve_part_material(
                part,
                part_key,
                part_path,
                smap,
                material_presets,
                default_roughness,
                default_metallic,
                scene_seed,
            )
            shading_ir = None
            pre_subdivide_ir = None
        elif part.src is not None:
            h_est = float(part.fit_height) if part.fit_height is not None else 1.0
            r_est = 0.5 * h_est
            piv_mode = part.pivot or "bottom_center"
            if piv_mode == "bottom_center":
                local_box = AABB((-r_est, -r_est, 0.0), (r_est, r_est, h_est))
            else:
                local_box = AABB((-r_est, -r_est, -r_est), (r_est, r_est, r_est))
            geometry_ir = {
                "kind": "asset",
                "src": part.src,
                "fit_height": float(part.fit_height) if part.fit_height is not None else None,
                "pivot": piv_mode,
            }
            has_asset_mat = any(getattr(part, attr) is not None for attr in _MATERIAL_ATTRS)
            material_ir = (
                _resolve_part_material(
                    part,
                    part_key,
                    part_path,
                    smap,
                    material_presets,
                    default_roughness,
                    default_metallic,
                    scene_seed,
                )
                if has_asset_mat
                else None
            )
            shading_ir = None
            pre_subdivide_ir = None
        elif part.asset is not None:
            asset_id, sidecar = asset_infos[part_key]
            bmin = sidecar["bbox"]["min"]
            bmax = sidecar["bbox"]["max"]
            raw_box = AABB(
                (float(bmin[0]), float(bmin[1]), float(bmin[2])),
                (float(bmax[0]), float(bmax[1]), float(bmax[2])),
            )
            if part.normalize is not None:
                raw_h = raw_box.max_pt[2] - raw_box.min_pt[2]
                if raw_h <= 1e-9:
                    raise Stage1Error(
                        [
                            Stage1Diagnostic(
                                "E_SCHEMA",
                                f"Asset '{part_key}' has zero height along Z; cannot normalize to {part.normalize.height}m",
                                lookup_source_loc(smap, f"{part_path}.normalize"),
                            )
                        ]
                    )
                norm_s = float(part.normalize.height) / raw_h
                part_scale_vec = (norm_s, norm_s, norm_s)
                local_box = raw_box.scaled_from_origin(norm_s)
            else:
                local_box = raw_box

            geometry_ir = {"kind": "asset", "asset_id": asset_id}
            if isinstance(part.shape, dict):
                geometry_ir["shape_keys"] = {k: float(v) for k, v in part.shape.items()}
            if part.material_override:
                overrides_ir: dict[str, dict[str, Any]] = {}
                for slot_name, ov_spec in part.material_override.items():
                    ov_cfg = MaterialOverrideConfig(material=ov_spec) if isinstance(ov_spec, str) else ov_spec
                    ov_path = f"{part_path}.material_override.{slot_name}"
                    overrides_ir[slot_name] = _resolve_part_material(
                        ov_cfg,
                        f"{part_key}:{slot_name}",
                        ov_path,
                        smap,
                        material_presets,
                        default_roughness,
                        default_metallic,
                        scene_seed,
                    )
                geometry_ir["material_overrides"] = overrides_ir
            has_asset_mat_override = any(getattr(part, attr) is not None for attr in _MATERIAL_ATTRS)
            material_ir = (
                _resolve_part_material(
                    part,
                    part_key,
                    part_path,
                    smap,
                    material_presets,
                    default_roughness,
                    default_metallic,
                    scene_seed,
                )
                if has_asset_mat_override
                else None
            )
            shading_ir = None
            pre_subdivide_ir = None
            if pname in part_bends:
                segs_axis = int(sidecar["segments"][part_bends[pname].lower()])
                pre_subdivide_ir = compute_pre_subdivide(segs_axis, part_loc_src)
        elif part.text is not None:
            size_m = float(part.size) if isinstance(part.size, (int, float)) else 0.5
            extrude_m = float(part.extrude)
            lines = part.text.splitlines() or [part.text]
            est_w = max(0.2 * size_m, max(len(ln) for ln in lines) * 0.6 * size_m)
            est_h = max(size_m, len(lines) * 1.2 * size_m)
            est_d = max(0.01, extrude_m * 2.0)
            if part.align == "left":
                min_x, max_x = 0.0, est_w
            elif part.align == "right":
                min_x, max_x = -est_w, 0.0
            else:
                min_x, max_x = -est_w / 2.0, est_w / 2.0
            local_box = AABB((min_x, -est_d / 2.0, 0.0), (max_x, est_d / 2.0, est_h))
            part_rot_euler = (math.pi / 2.0, 0.0, 0.0)
            geometry_ir = {
                "kind": "text",
                "text": part.text,
                "font_asset": font_asset_ids.get(part_key),
                "size_m": size_m,
                "extrude_m": extrude_m,
                "align": part.align,
            }
            material_ir = _resolve_part_material(
                part,
                part_key,
                part_path,
                smap,
                material_presets,
                default_roughness,
                default_metallic,
                scene_seed,
            )
            shading_ir = None
            pre_subdivide_ir = None
        else:
            assert part.shape is not None
            sx, sy, sz = _part_size_vec(part)
            local_box = AABB((-sx / 2.0, -sy / 2.0, -sz / 2.0), (sx / 2.0, sy / 2.0, sz / 2.0))
            segs = int(part.segments) if part.segments is not None else _default_segments(part.shape)
            if pname in part_bends:
                min_bend_segs = 32 if part.shape == "sphere" else 16
                segs = max(segs, min_bend_segs)
            geometry_ir = {"kind": "primitive", "shape": part.shape, "size": (sx, sy, sz), "segments": segs}
            material_ir = _resolve_part_material(
                part,
                part_key,
                part_path,
                smap,
                material_presets,
                default_roughness,
                default_metallic,
                scene_seed,
            )
            shading_ir = _resolve_part_shading(part, (sx, sy, sz), enable_p1_defaults)
            pre_subdivide_ir = None

        cx, cy, _cz = local_box.center
        if part.attach_to is not None:
            target_part, anchor_name = part.attach_to.split(".", 1)
            tbox = part_obj_boxes[target_part]
            if anchor_name in ("top", "bottom", "left_edge", "right_edge", "front_edge", "back_edge", "center"):
                anchor_pt = tbox.anchor(anchor_name)
            elif custom_anchors and anchor_name in custom_anchors:
                anchor_pt = custom_anchors[anchor_name]
            else:
                raise Stage1Error(
                    [Stage1Diagnostic("E_UNKNOWN_ANCHOR", f"Unknown anchor '{anchor_name}'", part_loc_src)]
                )
            target_origin = part_obj_origins[target_part]
            if is_recipe:
                local_loc = (
                    anchor_pt[0] - target_origin[0] + ox,
                    anchor_pt[1] - target_origin[1] + oy,
                    anchor_pt[2] - target_origin[2] + elev,
                )
                obj_origin = (
                    anchor_pt[0] + ox,
                    anchor_pt[1] + oy,
                    anchor_pt[2] + elev,
                )
            else:
                local_loc = (
                    anchor_pt[0] - target_origin[0] + ox - cx,
                    anchor_pt[1] - target_origin[1] + oy - cy,
                    anchor_pt[2] - target_origin[2] + elev - local_box.min_pt[2],
                )
                obj_origin = (
                    anchor_pt[0] + ox - cx,
                    anchor_pt[1] + oy - cy,
                    anchor_pt[2] + elev - local_box.min_pt[2],
                )
            parent_id = f"{obj_name}.{target_part}"
            attach = {"to": parent_id, "anchor": anchor_name, "mode": "rigid"}
        else:
            if is_recipe:
                # Section 7.1 & 28.3: recipe part origin is placed at (offset.x, offset.y, elevation)
                local_loc = (ox, oy, elev)
            else:
                local_loc = (ox - cx, oy - cy, elev - local_box.min_pt[2])
            obj_origin = local_loc
            parent_id = obj_name
            attach = None

        part_obj_origins[pname] = obj_origin
        part_obj_boxes[pname] = local_box.translated(obj_origin)

        deform_spec: dict[str, Any] = {}
        if pname in part_bends:
            bend_pivot_name = part_bend_pivots.get(pname, "center")
            bend_entry: dict[str, Any] = {
                "axis": part_bends[pname].upper(),
                "angle": 0.0,
                "pivot": local_box.anchor(bend_pivot_name),
            }
            if bend_pivot_name == "bottom":
                bend_entry["limit"] = (0.0, 1.0)
            deform_spec = {"bend": bend_entry}

        pivot_vec: tuple[float, float, float] | None = None
        if pname in part_pivots:
            p_anchor = part_pivots[pname]
            if p_anchor in ("top", "bottom", "left_edge", "right_edge", "front_edge", "back_edge", "center"):
                anchor_local = local_box.anchor(p_anchor)
            elif custom_anchors and p_anchor in custom_anchors:
                # Model anchors are authored in the object's origin frame; convert to part-local coordinates
                # so pivot_group.position = obj.position + pivot lands on the exact model anchor.
                anchor_in_obj = custom_anchors[p_anchor]
                anchor_local = (
                    anchor_in_obj[0] - obj_origin[0],
                    anchor_in_obj[1] - obj_origin[1],
                    anchor_in_obj[2] - obj_origin[2],
                )
            else:
                raise Stage1Error(
                    [Stage1Diagnostic("E_UNKNOWN_ANCHOR", f"Unknown pivot anchor '{p_anchor}'", part_loc_src)]
                )
            if any(abs(c) > 1e-9 for c in anchor_local):
                pivot_vec = anchor_local

        part_nodes_by_name[pname] = LayoutNode(
            id=part_key,
            src=part_loc_src,
            parent=parent_id,
            attach=attach,
            pivot=pivot_vec,
            geometry=geometry_ir,
            material=material_ir,
            location=local_loc,
            rotation_euler=part_rot_euler,
            scale=part_scale_vec,
            deform=deform_spec,
            pre_subdivide=pre_subdivide_ir,
            shading=shading_ir,
        )

    ordered_nodes = [part_nodes_by_name[pname] for pname in ordered_names]
    combined_box = AABB.union(list(part_obj_boxes.values()))
    return ordered_nodes, combined_box, part_obj_boxes, part_obj_origins


def _frame_single_camera(
    cam_id: str,
    cam_cfg: CameraConfig,
    cam_src: SourceLocation,
    model_objects: dict[str, Any],
    root_world_boxes: dict[str, AABB],
    cam_const: dict[str, Any],
    width: int,
    height: int,
) -> CameraSpecResolved:
    """Computes rest-pose location, target, lens, and DoF for one `CameraConfig` (Section 7.4)."""
    lens_mm = float(cam_cfg.lens_mm) if cam_cfg.lens_mm is not None else float(cam_const["lens_mm"])
    sensor_width_mm = float(cam_const["sensor_width_mm"])
    elevation_deg = float(cam_const["elevation_deg"])
    shot_factor = float(cam_const["shot_factor"][cam_cfg.shot])
    default_radius_m = float(cam_const["default_radius_m"])

    look_at_cfg = cam_cfg.look_at
    target_box: AABB | None = None
    if isinstance(look_at_cfg, tuple):
        target_pt = (float(look_at_cfg[0]), float(look_at_cfg[1]), float(look_at_cfg[2]))
        radius = default_radius_m
    else:
        if isinstance(look_at_cfg, str):
            included = {look_at_cfg}
            changed = True
            while changed:
                changed = False
                for oname, obj in model_objects.items():
                    if oname not in included:
                        p_ref = obj.on_top_of or (obj.attach_to.split(".")[0] if obj.attach_to else None)
                        if p_ref in included:
                            included.add(oname)
                            changed = True
            target_boxes = [root_world_boxes[name] for name in included]
        else:
            target_boxes = list(root_world_boxes.values())

        target_box = AABB.union(target_boxes)
        target_pt = target_box.center
        dx, dy, dz = target_box.size
        radius = 0.5 * math.sqrt(dx * dx + dy * dy + dz * dz)
        if radius <= 0.0:
            radius = default_radius_m

    h_fov = 2.0 * math.atan(sensor_width_mm / (2.0 * lens_mm))
    aspect = float(width) / float(height)
    v_fov = 2.0 * math.atan(math.tan(h_fov / 2.0) / aspect)
    tan_h = math.tan(h_fov / 2.0)
    tan_v = math.tan(v_fov / 2.0)

    is_top = cam_cfg.view == "top"
    if is_top:
        f_vec = (0.0, 0.0, -1.0)
        up_world = (0.0, 1.0, 0.0)
    else:
        vx, vy, vz = VIEW_DIRECTIONS[cam_cfg.view]
        el_rad = deg_to_rad(elevation_deg)
        cos_el = math.cos(el_rad)
        sin_el = math.sin(el_rad)
        f_vec = (-(vx * cos_el), -(vy * cos_el), -(vz * cos_el + sin_el))
        up_world = (0.0, 0.0, 1.0)

    r_vec = _normalize3(_cross3(f_vec, up_world))
    u_vec = _cross3(r_vec, f_vec)

    if cam_cfg.fit == "box":
        assert target_box is not None
        fill_target = float(cam_cfg.fill) if cam_cfg.fill is not None else float(cam_const["shot_fill"][cam_cfg.shot])
        d_req = 0.0
        has_corner = False
        for cx, cy, cz in _box_corners(target_box):
            o_i = (cx - target_pt[0], cy - target_pt[1], cz - target_pt[2])
            x_i = _dot3(o_i, r_vec)
            y_i = _dot3(o_i, u_vec)
            z_i = _dot3(o_i, f_vec)
            d_x = abs(x_i) / (fill_target * tan_h) - z_i
            d_y = abs(y_i) / (fill_target * tan_v) - z_i
            d_front = -z_i + 0.001
            c_max = max(d_x, d_y, d_front)
            if not has_corner or c_max > d_req:
                d_req = c_max
                has_corner = True
        dist = d_req
        cam_loc = (
            target_pt[0] - dist * f_vec[0],
            target_pt[1] - dist * f_vec[1],
            target_pt[2] - dist * f_vec[2],
        )
    else:
        f_fov = min(h_fov, v_fov)
        dist = shot_factor * radius / math.sin(f_fov / 2.0)
        if is_top:
            cam_loc = (target_pt[0], target_pt[1], target_pt[2] + dist)
        else:
            vx, vy, vz = VIEW_DIRECTIONS[cam_cfg.view]
            el_rad = deg_to_rad(elevation_deg)
            cos_el = math.cos(el_rad)
            sin_el = math.sin(el_rad)
            cam_loc = (
                target_pt[0] + dist * (vx * cos_el),
                target_pt[1] + dist * (vy * cos_el),
                target_pt[2] + dist * (vz * cos_el + sin_el),
            )

    fill_achieved: tuple[float, float] | None = None
    if target_box is not None:
        max_fx = 0.0
        max_fy = 0.0
        valid_fill = True
        for cx, cy, cz in _box_corners(target_box):
            o_i = (cx - target_pt[0], cy - target_pt[1], cz - target_pt[2])
            x_i = _dot3(o_i, r_vec)
            y_i = _dot3(o_i, u_vec)
            z_i = _dot3(o_i, f_vec)
            depth = dist + z_i
            if depth <= 1e-9:
                valid_fill = False
                break
            max_fx = max(max_fx, abs(x_i) / (depth * tan_h))
            max_fy = max(max_fy, abs(y_i) / (depth * tan_v))
        if valid_fill:
            fill_achieved = (max_fx, max_fy)

    clip_start_m, clip_end_m = compute_camera_clip(dist)

    dof_ir: dict[str, Any] | None = None
    if cam_cfg.dof is not None:
        dof_ir = {
            "focus_on": cam_cfg.dof.focus_on,
            "fstop": float(cam_cfg.dof.fstop),
        }

    return CameraSpecResolved(
        id=cam_id,
        view=cam_cfg.view,
        shot=cam_cfg.shot,
        location=cam_loc,
        look_at=target_pt,
        lens_mm=lens_mm,
        sensor_width_mm=sensor_width_mm,
        dof=dof_ir,
        is_top_view=is_top,
        src=cam_src,
        framing_distance_m=dist,
        clip_start_m=clip_start_m,
        clip_end_m=clip_end_m,
        fit=cam_cfg.fit,
        fill_achieved=fill_achieved,
    )


def compute_layout(
    resolved: ResolvedConfig,
    width: int,
    height: int,
    object_custom_anchors: dict[str, dict[str, tuple[float, float, float]]] | None = None,
) -> LayoutResult:
    """Computes rest-pose placements, rest scales, world AABBs, and camera framing."""
    model = resolved.model
    smap = resolved.source_map
    constants = get_constants()
    material_presets = get_material_presets()
    positions_table = constants["positions"]
    sides_table = constants["sides"]
    def_mat = constants["default_material"]
    roughness = float(def_mat["roughness"])
    metallic = float(def_mat["metallic"])
    enable_p1_defaults = _has_any_p1_features(resolved)
    custom_anchors_map = object_custom_anchors or {}

    obj_parts: dict[str, list[LayoutNode]] = {}
    obj_local_boxes: dict[str, AABB] = {}
    obj_part_boxes: dict[str, dict[str, AABB]] = {}
    obj_part_origins: dict[str, dict[str, tuple[float, float, float]]] = {}
    for obj_name, obj in model.objects.items():
        part_pivots = {
            ctrl.part: (ctrl.pivot or "center")
            for ctrl in obj.controls.values()
            if ctrl.type == "rotate"
        }
        part_bends = {
            ctrl.part: ctrl.axis
            for ctrl in obj.controls.values()
            if ctrl.type == "bend" and ctrl.axis is not None
        }
        part_bend_pivots = {
            ctrl.part: (ctrl.pivot or "center")
            for ctrl in obj.controls.values()
            if ctrl.type == "bend"
        }
        p_nodes, local_box, p_boxes, p_origins = _layout_object_parts(
            obj_name,
            obj.parts,
            part_pivots,
            part_bends,
            part_bend_pivots,
            resolved.asset_infos,
            resolved.font_asset_ids,
            smap,
            material_presets,
            roughness,
            metallic,
            model.video.seed,
            enable_p1_defaults,
            decal_asset_ids=resolved.decal_asset_ids,
            custom_anchors=custom_anchors_map.get(obj_name),
        )
        obj_parts[obj_name] = p_nodes
        obj_local_boxes[obj_name] = local_box
        obj_part_boxes[obj_name] = p_boxes
        obj_part_origins[obj_name] = p_origins

    ordered_objs: list[str] = []
    visited_objs: set[str] = set()

    def visit_obj(oname: str) -> None:
        if oname in visited_objs:
            return
        obj_item = model.objects[oname]
        if obj_item.on_top_of is not None:
            visit_obj(obj_item.on_top_of)
        elif obj_item.attach_to is not None:
            visit_obj(obj_item.attach_to.split(".")[0])
        visited_objs.add(oname)
        ordered_objs.append(oname)

    for oname in model.objects:
        visit_obj(oname)

    root_world_origins: dict[str, tuple[float, float, float]] = {}
    root_world_boxes: dict[str, AABB] = {}
    root_nodes: dict[str, LayoutNode] = {}

    for oname in ordered_objs:
        obj = model.objects[oname]
        obj_src = lookup_source_loc(smap, f"objects.{oname}")
        if obj.on_top_of is not None:
            p_name = obj.on_top_of
            pb = obj_local_boxes[p_name]
            cb = obj_local_boxes[oname]
            side_name = obj.side or "center"
            sx_frac, sy_frac = sides_table[side_name]
            loc = (
                pb.center[0] + float(sx_frac) * pb.size[0] - cb.center[0],
                pb.center[1] + float(sy_frac) * pb.size[1] - cb.center[1],
                pb.max_pt[2] - cb.min_pt[2],
            )
            parent_id: str | None = p_name
            attach: dict[str, str] | None = {"to": p_name, "anchor": "top", "mode": "rigid"}
            p_origin = root_world_origins[p_name]
            world_origin = (p_origin[0] + loc[0], p_origin[1] + loc[1], p_origin[2] + loc[2])
        elif obj.attach_to is not None:
            ref_obj, ref_part, ref_anchor = obj.attach_to.split(".")
            ref_part_box_obj = obj_part_boxes[ref_obj][ref_part]
            p_origin = root_world_origins[ref_obj]
            if ref_anchor in ("top", "bottom", "left_edge", "right_edge", "front_edge", "back_edge", "center"):
                anchor_in_ref_obj = ref_part_box_obj.anchor(ref_anchor)
            elif ref_anchor in custom_anchors_map.get(ref_obj, {}):
                anchor_in_ref_obj = custom_anchors_map[ref_obj][ref_anchor]
            else:
                raise Stage1Error(
                    [Stage1Diagnostic("E_UNKNOWN_ANCHOR", f"Unknown anchor '{ref_anchor}'", obj_src)]
                )
            target_node_id = f"{ref_obj}.{ref_part}"
            ref_part_node = next(n for n in obj_parts[ref_obj] if n.id == target_node_id)
            cb = obj_local_boxes[oname]
            loc = (
                anchor_in_ref_obj[0] - ref_part_node.location[0] - cb.center[0],
                anchor_in_ref_obj[1] - ref_part_node.location[1] - cb.center[1],
                anchor_in_ref_obj[2] - ref_part_node.location[2] - cb.min_pt[2],
            )
            parent_id = target_node_id
            attach = {"to": target_node_id, "anchor": ref_anchor, "mode": "rigid"}
            world_origin = (
                p_origin[0] + anchor_in_ref_obj[0] - cb.center[0],
                p_origin[1] + anchor_in_ref_obj[1] - cb.center[1],
                p_origin[2] + anchor_in_ref_obj[2] - cb.min_pt[2],
            )
        else:
            pos = obj.position if obj.position is not None else "center"
            if isinstance(pos, str):
                coords = positions_table[pos]
                loc = (float(coords[0]), float(coords[1]), float(coords[2]))
            else:
                loc = (float(pos[0]), float(pos[1]), float(pos[2]))
            parent_id = None
            attach = None
            world_origin = loc

        root_world_origins[oname] = world_origin
        root_world_boxes[oname] = obj_local_boxes[oname].translated(world_origin)
        root_nodes[oname] = LayoutNode(
            id=oname,
            src=obj_src,
            parent=parent_id,
            attach=attach,
            pivot=None,
            geometry={"kind": "group"},
            material=None,
            location=loc,
            deform={},
            pre_subdivide=None,
            shading=None,
            anchors=custom_anchors_map.get(oname),
        )

    flat_nodes: list[LayoutNode] = []
    node_locations: dict[str, tuple[float, float, float]] = {}
    node_pivots: dict[str, tuple[float, float, float] | None] = {}
    node_scales: dict[str, tuple[float, float, float]] = {}
    for oname in ordered_objs:
        rnode = root_nodes[oname]
        flat_nodes.append(rnode)
        node_locations[rnode.id] = rnode.location
        node_pivots[rnode.id] = rnode.pivot
        node_scales[rnode.id] = rnode.scale
        for pnode in obj_parts[oname]:
            flat_nodes.append(pnode)
            node_locations[pnode.id] = pnode.location
            node_pivots[pnode.id] = pnode.pivot
            node_scales[pnode.id] = pnode.scale

    cam_const = constants["camera"]
    resolved_cameras: dict[str, CameraSpecResolved] = {}
    emitted_focus_nodes: set[str] = set()
    std_anchor_names = frozenset(
        {"top", "bottom", "left_edge", "right_edge", "front_edge", "back_edge", "center"}
    )
    for cam_id, cam_cfg in resolved.cameras.items():
        cam_path = f"cameras.{cam_id}" if model.cameras is not None else "camera"
        cam_src = lookup_source_loc(smap, cam_path)
        cspec = _frame_single_camera(
            cam_id,
            cam_cfg,
            cam_src,
            model.objects,
            root_world_boxes,
            cam_const,
            width,
            height,
        )
        if cspec.dof is not None:
            raw_focus = str(cspec.dof["focus_on"])
            dots = raw_focus.split(".")
            if len(dots) == 2:
                cspec = CameraSpecResolved(
                    id=cspec.id,
                    view=cspec.view,
                    shot=cspec.shot,
                    location=cspec.location,
                    look_at=cspec.look_at,
                    lens_mm=cspec.lens_mm,
                    sensor_width_mm=cspec.sensor_width_mm,
                    dof={"focus_on": f"{dots[0]}.{dots[1]}", "fstop": cspec.dof["fstop"]},
                    is_top_view=cspec.is_top_view,
                    src=cspec.src,
                    framing_distance_m=cspec.framing_distance_m,
                    clip_start_m=cspec.clip_start_m,
                    clip_end_m=cspec.clip_end_m,
                    fit=cspec.fit,
                    fill_achieved=cspec.fill_achieved,
                )
            elif len(dots) == 3:
                f_obj, f_part, f_anchor = dots
                part_id = f"{f_obj}.{f_part}"
                focus_node_id = f"{part_id}.focus.{f_anchor}"
                if focus_node_id not in emitted_focus_nodes:
                    emitted_focus_nodes.add(focus_node_id)
                    part_box_in_obj = obj_part_boxes[f_obj][f_part]
                    part_orig_in_obj = obj_part_origins[f_obj][f_part]
                    if f_anchor in std_anchor_names:
                        anchor_in_obj = part_box_in_obj.anchor(f_anchor)
                    else:
                        anchor_in_obj = custom_anchors_map[f_obj][f_anchor]
                    rel_loc = (
                        anchor_in_obj[0] - part_orig_in_obj[0],
                        anchor_in_obj[1] - part_orig_in_obj[1],
                        anchor_in_obj[2] - part_orig_in_obj[2],
                    )
                    focus_src = lookup_source_loc(smap, f"{cam_path}.dof.focus_on")
                    focus_node = LayoutNode(
                        id=focus_node_id,
                        src=focus_src,
                        parent=part_id,
                        attach={"to": part_id, "anchor": f_anchor, "mode": "rigid"},
                        pivot=None,
                        geometry={"kind": "group"},
                        material=None,
                        location=rel_loc,
                        deform={},
                    )
                    flat_nodes.append(focus_node)
                    node_locations[focus_node_id] = rel_loc
                    node_pivots[focus_node_id] = None
                    node_scales[focus_node_id] = (1.0, 1.0, 1.0)
                cspec = CameraSpecResolved(
                    id=cspec.id,
                    view=cspec.view,
                    shot=cspec.shot,
                    location=cspec.location,
                    look_at=cspec.look_at,
                    lens_mm=cspec.lens_mm,
                    sensor_width_mm=cspec.sensor_width_mm,
                    dof={"focus_on": focus_node_id, "fstop": cspec.dof["fstop"]},
                    is_top_view=cspec.is_top_view,
                    src=cspec.src,
                    framing_distance_m=cspec.framing_distance_m,
                    clip_start_m=cspec.clip_start_m,
                    clip_end_m=cspec.clip_end_m,
                    fit=cspec.fit,
                    fill_achieved=cspec.fill_achieved,
                )
        resolved_cameras[cam_id] = cspec

    default_cam_id = next(iter(resolved_cameras.keys()))
    main_spec = resolved_cameras[default_cam_id]
    h_fov = 2.0 * math.atan(main_spec.sensor_width_mm / (2.0 * main_spec.lens_mm))
    part_node_by_id = {node.id: node for nodes in obj_parts.values() for node in nodes}
    part_bounds = [
        (f"{obj_name}.{part_name}", box.size, part_node_by_id[f"{obj_name}.{part_name}"].src)
        for obj_name, part_boxes in obj_part_boxes.items()
        for part_name, box in part_boxes.items()
    ]
    layout_warnings = check_subpixel_features(part_bounds, main_spec.framing_distance_m, h_fov, width)
    if resolved.uses_camera_nodes:
        for cam_id, cspec in resolved_cameras.items():
            if cspec.is_top_view:
                cam_node = LayoutNode(
                    id=cam_id,
                    src=cspec.src,
                    parent=None,
                    attach=None,
                    pivot=None,
                    geometry={
                        "kind": "camera",
                        "lens_mm": cspec.lens_mm,
                        "sensor_width_mm": cspec.sensor_width_mm,
                        "clip_start_m": cspec.clip_start_m,
                        "clip_end_m": cspec.clip_end_m,
                        "dof": cspec.dof,
                    },
                    track_to=None,
                    material=None,
                    location=cspec.location,
                    rotation_euler=TOP_CAMERA_ROTATION_EULER,
                    deform={},
                )
                flat_nodes.append(cam_node)
                node_locations[cam_id] = cspec.location
                node_pivots[cam_id] = None
                node_scales[cam_id] = (1.0, 1.0, 1.0)
            else:
                target_id = f"{cam_id}.target"
                target_node = LayoutNode(
                    id=target_id,
                    src=cspec.src,
                    parent=None,
                    attach=None,
                    pivot=None,
                    geometry={"kind": "group"},
                    material=None,
                    location=cspec.look_at,
                    deform={},
                )
                cam_node = LayoutNode(
                    id=cam_id,
                    src=cspec.src,
                    parent=None,
                    attach=None,
                    pivot=None,
                    geometry={
                        "kind": "camera",
                        "lens_mm": cspec.lens_mm,
                        "sensor_width_mm": cspec.sensor_width_mm,
                        "clip_start_m": cspec.clip_start_m,
                        "clip_end_m": cspec.clip_end_m,
                        "dof": cspec.dof,
                    },
                    track_to=target_id,
                    material=None,
                    location=cspec.location,
                    deform={},
                )
                flat_nodes.extend([target_node, cam_node])
                node_locations[target_id] = cspec.look_at
                node_pivots[target_id] = None
                node_scales[target_id] = (1.0, 1.0, 1.0)
                node_locations[cam_id] = cspec.location
                node_pivots[cam_id] = None
                node_scales[cam_id] = (1.0, 1.0, 1.0)
        legacy_camera_ir = None
    else:
        legacy_camera_ir = {
            "location": main_spec.location,
            "look_at": main_spec.look_at,
            "lens_mm": main_spec.lens_mm,
            "sensor_width_mm": main_spec.sensor_width_mm,
            "clip_start_m": main_spec.clip_start_m,
            "clip_end_m": main_spec.clip_end_m,
        }

    return LayoutResult(
        nodes=flat_nodes,
        node_locations=node_locations,
        node_pivots=node_pivots,
        node_scales=node_scales,
        camera=legacy_camera_ir,
        cameras=resolved_cameras,
        default_camera_id=default_cam_id,
        warnings=layout_warnings,
    )
