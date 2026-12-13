"""Stage 1 pure compilation pipeline orchestrating steps 1..8."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from engine_ir import SceneIR

from .data import get_constants
from .emit import emit_ir
from .errors import Stage1Diagnostic, Stage1Error
from .expand import expand_story
from .layout import compute_layout
from .parse import ParsedDocument, parse_config_file, parse_config_text
from .resolve import resolve_imports, resolve_names
from .schema import SIZE_WXH_RE, lookup_source_loc, validate_config
from .timeline import build_cuts, build_timeline


@dataclass(frozen=True)
class CompileOutput:
    ir: SceneIR
    ir_json: str
    warnings: list[Stage1Diagnostic] = field(default_factory=list)
    triangle_totals: dict[str, Any] = field(default_factory=dict)


def compile_parsed(
    parsed: ParsedDocument,
    target: str = "blender",
    project_root: Path | None = None,
    entry_file: Path | None = None,
) -> CompileOutput:
    """Runs Stage 1 steps 2..8 on a `ParsedDocument`."""
    root_dir = project_root.resolve() if project_root is not None else Path.cwd().resolve()
    model = validate_config(parsed)
    merged_model, merged_smap, part_base_dirs = resolve_imports(
        model,
        parsed,
        project_root=root_dir,
        entry_file=entry_file,
    )
    resolved = resolve_names(
        merged_model,
        parsed,
        source_map_override=merged_smap,
        project_root=root_dir,
        part_base_dirs=part_base_dirs,
    )

    m_size = SIZE_WXH_RE.match(merged_model.video.size)
    assert m_size is not None
    width, height = int(m_size.group(1)), int(m_size.group(2))

    layout = compute_layout(resolved, width=width, height=height)
    expansion = expand_story(resolved, layout=layout)
    tracks = build_timeline(expansion.spans, layout, merged_model.video.fps)
    cuts = build_cuts(
        expansion.cuts,
        default_camera=layout.default_camera_id,
        fps=merged_model.video.fps,
        uses_camera_nodes=resolved.uses_camera_nodes,
    )

    # Enforce Section 8.1 pivot restriction: pivoted nodes allow rotation_euler.* (and color), not location/scale
    pivot_diags: list[Stage1Diagnostic] = []
    for trk in tracks:
        if layout.node_pivots.get(trk.target_object) is not None:
            if trk.channel.startswith("location.") or trk.channel.startswith("scale."):
                pivot_diags.append(
                    Stage1Diagnostic(
                        "E_PIVOT_UNSUPPORTED",
                        f"Pivoted node '{trk.target_object}' does not support channel '{trk.channel}'",
                        trk.src,
                    )
                )
    if pivot_diags:
        raise Stage1Error(pivot_diags)

    # Emit W_RIGID_ON_DEFORM warning if a node is rigidly attached to a part with a bend track
    bent_nodes = {t.target_object for t in tracks if t.channel == "deform.bend.angle"}
    warnings: list[Stage1Diagnostic] = list(expansion.warnings)
    for node in layout.nodes:
        if node.attach is not None and node.attach.get("to") in bent_nodes:
            warnings.append(
                Stage1Diagnostic(
                    "W_RIGID_ON_DEFORM",
                    f"Node '{node.id}' is rigidly attached to deformed part '{node.attach['to']}' "
                    "(follows transform, not bend)",
                    node.src,
                )
            )

    # Section 24.2: Heavy asset triangle check (optional `triangles` in sidecar)
    constants = get_constants()
    warn_asset_limit = int(constants.get("triangle_warn_asset", 150000))
    warn_scene_limit = int(constants.get("triangle_warn_scene", 1000000))
    scene_triangles = 0
    per_part_triangles: dict[str, int] = {}

    for node in layout.nodes:
        if node.geometry["kind"] != "asset":
            continue
        _, sidecar = resolved.asset_infos[node.id]
        raw_tris = sidecar.get("triangles")
        if raw_tris is None:
            continue
        levels = int(node.pre_subdivide["levels"]) if node.pre_subdivide is not None else 0
        eff_tris = int(raw_tris) * (4 ** levels)
        per_part_triangles[node.id] = eff_tris
        scene_triangles += eff_tris
        if eff_tris > warn_asset_limit:
            warnings.append(
                Stage1Diagnostic(
                    "W_HEAVY_ASSET",
                    f"Asset part '{node.id}' has {eff_tris} triangles (threshold {warn_asset_limit})",
                    node.src,
                )
            )

    if scene_triangles > warn_scene_limit:
        warnings.append(
            Stage1Diagnostic(
                "W_HEAVY_ASSET",
                f"Scene total of {scene_triangles} asset triangles exceeds threshold {warn_scene_limit}",
                lookup_source_loc(merged_smap, "objects"),
            )
        )

    triangle_totals = {
        "scene_triangles": scene_triangles,
        "asset_parts": per_part_triangles,
    }
    ir_model, ir_json = emit_ir(
        resolved,
        layout,
        tracks,
        cuts=cuts,
        clips=expansion.clips,
        target=target,
    )
    return CompileOutput(ir=ir_model, ir_json=ir_json, warnings=warnings, triangle_totals=triangle_totals)


def compile_text(
    raw_text: str,
    file_label: str = "video.yaml",
    target: str = "blender",
    project_root: str | Path | None = None,
) -> CompileOutput:
    """Compiles YAML 1.2 / JSON text directly to `SceneIR` and canonical JSON."""
    parsed = parse_config_text(raw_text, file_label=file_label)
    root_path = Path(project_root) if project_root is not None else None
    return compile_parsed(parsed, target=target, project_root=root_path)


def compile_file(
    config_path: str | Path,
    project_root: str | Path | None = None,
    target: str = "blender",
    view_override: str | None = None,
) -> CompileOutput:
    """Compiles a YAML/JSON file on disk to `SceneIR` and canonical JSON."""
    cfg_path = Path(config_path)
    root_path = Path(project_root) if project_root is not None else cfg_path.resolve().parent
    parsed = parse_config_file(cfg_path, project_root=root_path)
    if view_override is not None:
        data_copy = dict(parsed.data)
        if isinstance(data_copy.get("cameras"), dict) and data_copy["cameras"]:
            cams_copy = dict(data_copy["cameras"])
            first_key = next(iter(cams_copy.keys()))
            first_cam = dict(cams_copy[first_key]) if isinstance(cams_copy[first_key], dict) else {}
            first_cam["view"] = view_override
            cams_copy[first_key] = first_cam
            data_copy["cameras"] = cams_copy
        else:
            raw_cam = data_copy.get("camera")
            cam_copy = dict(raw_cam) if isinstance(raw_cam, dict) else {}
            cam_copy["view"] = view_override
            data_copy["camera"] = cam_copy
        parsed = ParsedDocument(
            entry_name=parsed.entry_name,
            sha256=parsed.sha256,
            data=data_copy,
            source_map=parsed.source_map,
        )
    return compile_parsed(parsed, target=target, project_root=root_path, entry_file=cfg_path)
