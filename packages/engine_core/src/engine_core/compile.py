"""Stage 1 pure compilation pipeline orchestrating steps 1..8."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from engine_ir import SceneIR

from .emit import emit_ir
from .errors import Stage1Diagnostic, Stage1Error
from .expand import expand_story
from .layout import compute_layout
from .parse import ParsedDocument, parse_config_file, parse_config_text
from .resolve import resolve_imports, resolve_names
from .schema import SIZE_WXH_RE, validate_config


@dataclass(frozen=True)
class CompileOutput:
    ir: SceneIR
    ir_json: str
    warnings: list[Stage1Diagnostic] = field(default_factory=list)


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
    spans = expand_story(resolved)

    m_size = SIZE_WXH_RE.match(merged_model.video.size)
    assert m_size is not None
    width, height = int(m_size.group(1)), int(m_size.group(2))

    layout = compute_layout(resolved, width=width, height=height)
    tracks = build_timeline_for_compile(spans, layout, merged_model.video.fps)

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
    warnings: list[Stage1Diagnostic] = []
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

    ir_model, ir_json = emit_ir(resolved, layout, tracks, target=target)
    return CompileOutput(ir=ir_model, ir_json=ir_json, warnings=warnings)


def build_timeline_for_compile(spans, layout, fps: int):
    from .timeline import build_timeline

    return build_timeline(spans, layout, fps)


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
) -> CompileOutput:
    """Compiles a YAML/JSON file on disk to `SceneIR` and canonical JSON."""
    cfg_path = Path(config_path)
    root_path = Path(project_root) if project_root is not None else cfg_path.resolve().parent
    parsed = parse_config_file(cfg_path, project_root=root_path)
    return compile_parsed(parsed, target=target, project_root=root_path, entry_file=cfg_path)
