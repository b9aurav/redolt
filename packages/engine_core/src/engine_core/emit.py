"""Stage 1 IR assembly, target capability verification, and canonical serialization."""

from __future__ import annotations

import math
from typing import Any

from engine_ir import SceneIR, dumps_canonical_ir, validate_ir_dict

from .colors import parse_color_srgb_to_linear
from .data import deg_to_rad, get_capabilities, get_constants, get_light_presets, round_half_up
from .errors import Stage1Diagnostic, Stage1Error
from .expand import ExpandedClip
from .layout import LayoutResult
from .resolve import ResolvedConfig
from .schema.config_schema import (
    LENGTH_S_RE,
    SIZE_WXH_RE,
    ColorSkyConfig,
    GlarePostConfig,
    HdriSkyConfig,
    NishitaSkyConfig,
    OutputObjectConfig,
    lookup_source_loc,
)
from .timeline import CompiledCut, CompiledTrack


def expand_light_preset(preset_name: str, preset_data: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalizes single-light or multi-light presets into IR light dictionaries."""
    raw_lights = preset_data["lights"] if "lights" in preset_data else [preset_data]
    lights: list[dict[str, Any]] = []
    for item in raw_lights:
        rot_deg = item["rotation_euler_deg"]
        entry: dict[str, Any] = {
            "preset": preset_name,
            "type": item["type"],
            "color": list(item["color"]),
            "energy": float(item["energy"]),
            "rotation_euler": [
                round(math.radians(rot_deg[0]), 6),
                round(math.radians(rot_deg[1]), 6),
                round(math.radians(rot_deg[2]), 6),
            ],
        }
        if item.get("location") is not None:
            entry["location"] = [float(v) for v in item["location"]]
        if item.get("size_m") is not None:
            entry["size_m"] = float(item["size_m"])
        if item.get("size_y_m") is not None:
            entry["size_y_m"] = float(item["size_y_m"])
        if item.get("shape") is not None:
            entry["shape"] = str(item["shape"])
        lights.append(entry)
    return lights


def emit_ir(
    resolved: ResolvedConfig,
    layout: LayoutResult,
    tracks: list[CompiledTrack],
    cuts: list[CompiledCut] | None = None,
    clips: list[ExpandedClip] | None = None,
    target: str = "blender",
    allow_preview_approximations: bool = False,
    warnings_out: list[Stage1Diagnostic] | None = None,
) -> tuple[SceneIR, str]:
    """Assembles, capability-checks, validates, and serializes `SceneIR`."""
    model = resolved.model
    smap = resolved.source_map
    constants = get_constants()
    caps = get_capabilities(target)
    diags: list[Stage1Diagnostic] = []

    supported_channels = set(caps["channels"])
    supported_kinds = set(caps["geometry_kinds"])
    supported_shapes = set(caps["primitive_shapes"])
    supported_formats = set(caps["output_formats"])
    supported_features = set(caps.get("features", []))
    supported_deforms = set(caps.get("deform_types", []))
    supported_attaches = set(caps.get("attach_modes", []))

    for node in layout.nodes:
        kind = node.geometry["kind"]
        if kind not in supported_kinds:
            diags.append(Stage1Diagnostic("E_UNSUPPORTED_BY_TARGET", f"Target '{target}' does not support kind '{kind}'", node.src))
        if kind == "primitive" and node.geometry["shape"] not in supported_shapes:
            diags.append(
                Stage1Diagnostic(
                    "E_UNSUPPORTED_BY_TARGET",
                    f"Target '{target}' does not support shape '{node.geometry['shape']}'",
                    node.src,
                )
            )
        for deform_key in node.deform:
            if deform_key not in supported_deforms:
                diags.append(
                    Stage1Diagnostic(
                        "E_UNSUPPORTED_BY_TARGET",
                        f"Target '{target}' does not support deform '{deform_key}'",
                        node.src,
                    )
                )
        if node.attach is not None and node.attach.get("mode") not in supported_attaches:
            diags.append(
                Stage1Diagnostic(
                    "E_UNSUPPORTED_BY_TARGET",
                    f"Target '{target}' does not support attach mode '{node.attach.get('mode')}'",
                    node.src,
                )
            )

    for trk in tracks:
        if trk.channel.startswith("shape_key."):
            if "shape_keys" not in supported_features:
                diags.append(
                    Stage1Diagnostic(
                        "E_UNSUPPORTED_BY_TARGET",
                        f"Target '{target}' does not support shape_keys channel '{trk.channel}'",
                        trk.src,
                    )
                )
        elif trk.channel not in supported_channels:
            diags.append(
                Stage1Diagnostic(
                    "E_UNSUPPORTED_BY_TARGET",
                    f"Target '{target}' does not support channel '{trk.channel}'",
                    trk.src,
                )
            )

    if isinstance(model.output, OutputObjectConfig):
        out_path = model.output.path
        out_fmt = model.output.format
        out_cm_cfg = model.output.color_management or model.scene.color_management
        out_denoise = model.output.denoise
    else:
        out_path = model.output
        out_fmt = "mp4"
        out_cm_cfg = model.scene.color_management
        out_denoise = None

    if out_fmt not in supported_formats:
        diags.append(
            Stage1Diagnostic(
                "E_UNSUPPORTED_BY_TARGET",
                f"Target '{target}' does not support output format '{out_fmt}'",
                lookup_source_loc(smap, "output"),
            )
        )

    def _add_mat_features(mat_dict: dict[str, Any]) -> None:
        if any(mat_dict.get(k) is not None for k in ("emission", "transmission", "ior")):
            features_set.add("material_pbr")
        if mat_dict.get("roughness_variation") is not None:
            features_set.add("material_noise")
        if any(
            mat_dict.get(k) is not None
            for k in (
                "anisotropy",
                "anisotropy_rotation",
                "clearcoat",
                "clearcoat_roughness",
                "sheen",
                "subsurface",
                "bump",
            )
        ):
            features_set.add("material_pbr2")

    features_set: set[str] = set()
    for node in layout.nodes:
        if node.shading is not None:
            features_set.add("shading_bevel")
        if node.material is not None:
            _add_mat_features(node.material)
        if node.geometry["kind"] == "camera":
            features_set.add("camera_nodes")
            if node.geometry.get("dof") is not None:
                features_set.add("dof")
            if node.geometry.get("clip_start_m") is not None or node.geometry.get("clip_end_m") is not None:
                features_set.add("camera_clip")
        if node.geometry["kind"] == "asset":
            if node.scale != (1.0, 1.0, 1.0):
                features_set.add("rest_scale")
            if node.geometry.get("shape_keys"):
                features_set.add("shape_keys")
            for ov_mat in (node.geometry.get("material_overrides") or {}).values():
                if isinstance(ov_mat, dict):
                    _add_mat_features(ov_mat)
        if node.geometry["kind"] == "text":
            features_set.add("text")
        if node.geometry["kind"] == "mesh_recipe":
            features_set.add("mesh_recipe")
        if node.geometry["kind"] == "decal":
            features_set.add("decal")
        if node.geometry["kind"] == "boolean":
            features_set.add("boolean")

    if any(trk.channel.startswith("shape_key.") for trk in tracks):
        features_set.add("shape_keys")

    if layout.camera is not None and (
        layout.camera.get("clip_start_m") is not None or layout.camera.get("clip_end_m") is not None
    ):
        features_set.add("camera_clip")

    if cuts is not None:
        features_set.add("camera_cuts")
    if clips:
        features_set.add("clips")
    if resolved.audio_entries:
        features_set.add("audio")

    bg_rgba = parse_color_srgb_to_linear(model.scene.background, lookup_source_loc(smap, "scene.background"))
    sky_ir: dict[str, Any] | None = None
    sky_cfg = model.scene.sky
    if sky_cfg is not None:
        sky_loc = lookup_source_loc(smap, "scene.sky")
        if isinstance(sky_cfg, str):
            if sky_cfg == "nishita":
                features_set.add("sky_nishita")
                sky_ir = {
                    "type": "nishita",
                    "sun_elevation_rad": 0.523599,
                    "sun_rotation_rad": 0.0,
                    "air": 1.0,
                    "dust": 1.0,
                }
            else:
                sky_rgba = parse_color_srgb_to_linear(sky_cfg, sky_loc)
                sky_ir = {"type": "color", "color": sky_rgba}
                bg_rgba = sky_rgba
        elif isinstance(sky_cfg, ColorSkyConfig):
            sky_rgba = parse_color_srgb_to_linear(sky_cfg.color, lookup_source_loc(smap, "scene.sky.color"))
            sky_ir = {"type": "color", "color": sky_rgba}
            bg_rgba = sky_rgba
        elif isinstance(sky_cfg, NishitaSkyConfig):
            features_set.add("sky_nishita")
            sky_ir = {
                "type": "nishita",
                "sun_elevation_rad": deg_to_rad(sky_cfg.sun_elevation),
                "sun_rotation_rad": deg_to_rad(sky_cfg.sun_rotation),
                "air": float(sky_cfg.air),
                "dust": float(sky_cfg.dust),
            }
        elif isinstance(sky_cfg, HdriSkyConfig):
            assert resolved.hdri_asset_id is not None
            features_set.add("sky_hdri")
            sky_ir = {
                "type": "hdri",
                "asset_id": resolved.hdri_asset_id,
                "rotation_rad": deg_to_rad(sky_cfg.rotation),
                "strength": float(sky_cfg.strength),
            }

    cm_ir: dict[str, Any] | None = None
    if out_cm_cfg is not None:
        features_set.add("color_management")
        cm_ir = {
            "view_transform": out_cm_cfg.view_transform,
            "look": out_cm_cfg.look,
            "exposure": float(out_cm_cfg.exposure),
        }

    post_ir: dict[str, Any] | None = None
    if model.post is not None and model.post.glare is not None:
        features_set.add("post_glare")
        g_cfg = model.post.glare
        if isinstance(g_cfg, GlarePostConfig):
            glare_entry = {
                "type": g_cfg.type,
                "threshold": float(g_cfg.threshold),
                "strength": float(g_cfg.strength),
                "size": int(g_cfg.size),
            }
        else:
            glare_entry = {
                "type": str(g_cfg),
                "threshold": 1.0,
                "strength": 0.5,
                "size": 7,
            }
        post_ir = {"glare": glare_entry}

    preset_name = model.scene.light
    lp = get_light_presets()[preset_name]
    light_ir = expand_light_preset(preset_name, lp)
    if any(
        lt.get("type") == "AREA"
        or lt.get("size_m") is not None
        or lt.get("size_y_m") is not None
        or lt.get("shape") is not None
        or lt.get("location") is not None
        for lt in light_ir
    ):
        features_set.add("light_area")

    approx_look_features = frozenset({"dof", "material_noise", "material_pbr2", "post_glare", "sky_nishita"})
    features = sorted(features_set)
    for feat in features:
        if feat not in supported_features:
            if allow_preview_approximations and feat in approx_look_features:
                if warnings_out is not None:
                    warnings_out.append(
                        Stage1Diagnostic(
                            "W_PREVIEW_APPROXIMATION",
                            f"Target '{target}' approximates unsupported look/post feature '{feat}' in WebGL preview",
                            lookup_source_loc(smap, "<root>"),
                        )
                    )
                continue
            hint = (
                "Pass --approx to export an interactive preview approximating unsupported look/post features"
                if target == "threejs" and feat in approx_look_features
                else None
            )
            diags.append(
                Stage1Diagnostic(
                    "E_UNSUPPORTED_BY_TARGET",
                    f"Target '{target}' does not support feature '{feat}'",
                    lookup_source_loc(smap, "<root>"),
                    hint=hint,
                )
            )

    if diags:
        raise Stage1Error(diags)

    vid_len_s = float(LENGTH_S_RE.match(model.video.length).group(1))  # type: ignore[union-attr]
    m_size = SIZE_WXH_RE.match(model.video.size)
    assert m_size is not None
    width, height = int(m_size.group(1)), int(m_size.group(2))
    frame_end = round_half_up(vid_len_s * model.video.fps)

    q_preset = constants["quality_presets"][model.video.quality]
    preview_samples = int(q_preset["preview_samples"])
    final_samples = int(q_preset["final_samples"])

    floor_ir: dict[str, Any] | None = None
    if model.scene.floor is not None:
        floor_rgba = parse_color_srgb_to_linear(
            model.scene.floor.color, lookup_source_loc(smap, "scene.floor.color")
        )
        floor_ir = {
            "color": floor_rgba,
            "size": float(constants["floor_size_m"]),
        }

    clips_ir: list[dict[str, Any]] | None = None
    if clips:
        clips_ir = [
            {
                "id": f"c{idx}",
                "src": c.src.to_dict(),
                "target": c.target,
                "clip": c.clip,
                "start_frame": c.start_frame,
                "duration_frames": c.duration_frames,
                "repeat": c.repeat,
                "end_frame": c.end_frame,
            }
            for idx, c in enumerate(clips, start=1)
        ]

    objects_ir: list[dict[str, Any]] = []
    for n in layout.nodes:
        obj_entry: dict[str, Any] = {
            "id": n.id,
            "src": n.src.to_dict(),
            "parent": n.parent,
            "attach": n.attach,
            "pivot": n.pivot,
            "pre_subdivide": n.pre_subdivide,
            "geometry": n.geometry,
            "track_to": n.track_to,
            "material": n.material,
            "shading": n.shading,
            "deform": n.deform,
            "transform": {
                "location": n.location,
                "rotation_euler": n.rotation_euler,
                "rotation_order": "XYZ",
                "scale": n.scale,
            },
        }
        if n.anchors is not None:
            obj_entry["anchors"] = n.anchors
        objects_ir.append(obj_entry)

    ir_payload: dict[str, Any] = {
        "ir_version": "0.1.0" if not features else "0.2.0",
        "features": features,
        "producer": {"name": "engine-core", "version": "0.1.0"},
        "source": {"entry": resolved.entry_name, "sha256": resolved.sha256},
        "canonical": {
            "up": "Z",
            "handedness": "right",
            "unit": "m",
            "angle": "rad",
            "rotation_order": "XYZ",
            "frame_base": 0,
        },
        "seed": model.video.seed,
        "video": {
            "fps": model.video.fps,
            "width": width,
            "height": height,
            "frame_start": 0,
            "frame_end": frame_end,
        },
        "assets": resolved.assets,
        "objects": objects_ir,
        "tracks": [
            {
                "id": t.id,
                "src": t.src.to_dict(),
                "target": {"object": t.target_object, "channel": t.channel},
                "keys": [{"frame": k.frame, "value": k.value, "easing": k.easing} for k in t.keys],
            }
            for t in tracks
        ],
        "clips": clips_ir,
        "camera": layout.camera,
        "cuts": [{"frame": c.frame, "camera": c.camera} for c in cuts] if cuts is not None else None,
        "lights": light_ir,
        "environment": {
            "floor": floor_ir,
            "background": bg_rgba,
            "sky": sky_ir,
        },
        "post": post_ir,
        "audio": resolved.audio_entries,
        "output": {
            "path": out_path,
            "format": out_fmt,
            "frame_start": 0,
            "frame_end": frame_end,
            "preview": {
                "engine": "fast",
                "width": max(1, width // 2),
                "height": max(1, height // 2),
                "samples": preview_samples,
            },
            "final": {
                "engine": "quality",
                "width": width,
                "height": height,
                "samples": final_samples,
                "denoise": out_denoise,
            },
            "color_management": cm_ir,
        },
    }

    ir_model = validate_ir_dict(ir_payload)
    return ir_model, dumps_canonical_ir(ir_model)
