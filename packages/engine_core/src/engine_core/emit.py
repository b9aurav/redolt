"""Stage 1 IR assembly, target capability verification, and canonical serialization."""

from __future__ import annotations

from typing import Any

from engine_ir import SceneIR, dumps_canonical_ir, validate_ir_dict

from .colors import parse_color_srgb_to_linear
from .data import deg_to_rad, get_capabilities, get_constants, get_light_presets, round_half_up
from .errors import Stage1Diagnostic, Stage1Error
from .layout import LayoutResult
from .resolve import ResolvedConfig
from .schema.config_schema import LENGTH_S_RE, SIZE_WXH_RE, OutputObjectConfig, lookup_source_loc
from .timeline import CompiledTrack


def emit_ir(
    resolved: ResolvedConfig,
    layout: LayoutResult,
    tracks: list[CompiledTrack],
    target: str = "blender",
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

    features: list[str] = []
    for feat in features:
        if feat not in supported_features:
            diags.append(
                Stage1Diagnostic(
                    "E_UNSUPPORTED_BY_TARGET",
                    f"Target '{target}' does not support feature '{feat}'",
                    lookup_source_loc(smap, "<root>"),
                )
            )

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

    for trk in tracks:
        if trk.channel not in supported_channels:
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
    else:
        out_path = model.output
        out_fmt = "mp4"

    if out_fmt not in supported_formats:
        diags.append(
            Stage1Diagnostic(
                "E_UNSUPPORTED_BY_TARGET",
                f"Target '{target}' does not support output format '{out_fmt}'",
                lookup_source_loc(smap, "output"),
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

    preset_name = model.scene.light
    lp = get_light_presets()[preset_name]
    rx, ry, rz = lp["rotation_euler_deg"]
    light_ir = {
        "preset": preset_name,
        "type": lp["type"],
        "color": tuple(float(c) for c in lp["color"]),
        "energy": float(lp["energy"]),
        "rotation_euler": (deg_to_rad(rx), deg_to_rad(ry), deg_to_rad(rz)),
    }

    bg_rgba = parse_color_srgb_to_linear(model.scene.background, lookup_source_loc(smap, "scene.background"))
    floor_ir: dict[str, Any] | None = None
    if model.scene.floor is not None:
        floor_rgba = parse_color_srgb_to_linear(
            model.scene.floor.color, lookup_source_loc(smap, "scene.floor.color")
        )
        floor_ir = {
            "color": floor_rgba,
            "size": float(constants["floor_size_m"]),
        }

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
        "objects": [
            {
                "id": n.id,
                "src": n.src.to_dict(),
                "parent": n.parent,
                "attach": n.attach,
                "pivot": n.pivot,
                "pre_subdivide": n.pre_subdivide,
                "geometry": n.geometry,
                "material": n.material,
                "deform": n.deform,
                "transform": {
                    "location": n.location,
                    "rotation_euler": (0.0, 0.0, 0.0),
                    "rotation_order": "XYZ",
                    "scale": (1.0, 1.0, 1.0),
                },
            }
            for n in layout.nodes
        ],
        "tracks": [
            {
                "id": t.id,
                "src": t.src.to_dict(),
                "target": {"object": t.target_object, "channel": t.channel},
                "keys": [{"frame": k.frame, "value": k.value, "easing": k.easing} for k in t.keys],
            }
            for t in tracks
        ],
        "camera": layout.camera,
        "lights": [light_ir],
        "environment": {
            "floor": floor_ir,
            "background": bg_rgba,
        },
        "audio": [],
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
            },
        },
    }

    ir_model = validate_ir_dict(ir_payload)
    return ir_model, dumps_canonical_ir(ir_model)
