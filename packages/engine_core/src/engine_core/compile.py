"""Stage 1 pure compilation pipeline orchestrating steps 1..8."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from engine_ir import SceneIR

from .budgets import check_scene_triangle_budgets
from .data import get_constants
from .emit import emit_ir
from .errors import SourceLocation, Stage1Diagnostic, Stage1Error
from .expand import expand_story
from .layout import compute_layout
from .models import ModelError, compile_model_instance, load_model_file, resolve_model_name
from .parse import ParsedDocument, parse_config_file, parse_config_text
from .resolve import resolve_imports, resolve_names
from .schema import SIZE_WXH_RE, lookup_source_loc, validate_config
from .schema.config_schema import (
    BumpConfig,
    EmissionConfig,
    ObjectConfig,
    PartConfig,
    RootConfigModel,
    RoughnessVariationConfig,
)
from .timeline import build_cuts, build_timeline


@dataclass(frozen=True)
class CompileOutput:
    ir: SceneIR
    ir_json: str
    warnings: list[Stage1Diagnostic] = field(default_factory=list)
    triangle_totals: dict[str, Any] = field(default_factory=dict)
    camera_info: dict[str, Any] = field(default_factory=dict)


def _is_model_import(rel_path: str) -> bool:
    low = rel_path.lower()
    return low.endswith(".model.yaml") or low.endswith(".model.json")


def _partition_model_imports(
    model: RootConfigModel,
    parsed: ParsedDocument,
    project_root: Path,
    entry_file: Path | None,
) -> tuple[RootConfigModel, dict[str, dict[str, Any]], dict[str, Path]]:
    """Extracts `.model.yaml`/`.model.json` imports before scene fragment import resolution."""
    raw_imp = model.import_
    if not raw_imp:
        return model, {}, {}

    imp_list = [raw_imp] if isinstance(raw_imp, str) else list(raw_imp)
    model_paths = [p for p in imp_list if _is_model_import(p)]
    scene_paths = [p for p in imp_list if not _is_model_import(p)]
    if not model_paths:
        return model, {}, {}

    base_dir = entry_file.resolve().parent if entry_file is not None else project_root
    imported_models: dict[str, dict[str, Any]] = {}
    imported_model_dirs: dict[str, Path] = {}
    diags: list[Stage1Diagnostic] = []

    for idx, mpath in enumerate(model_paths):
        loc = lookup_source_loc(parsed.source_map, f"import[{idx}]")
        try:
            candidate = Path(mpath)
            if not candidate.is_absolute():
                # Resolve relative to importing file, then express relative to project_root for sandbox check
                abs_target = (base_dir / candidate).resolve()
                try:
                    rel_to_root = abs_target.relative_to(project_root.resolve())
                except ValueError:
                    raise ModelError("E_PATH_ESCAPE", f"model import '{mpath}' escapes project root")
                spec = load_model_file(rel_to_root, project_root=project_root)
                model_dir = abs_target.parent
            else:
                raise ModelError("E_PATH_ESCAPE", f"absolute model import '{mpath}' is not allowed")
            mname = spec["model"]
            if mname in imported_models:
                diags.append(Stage1Diagnostic("E_DUPLICATE_ID", f"duplicate imported model '{mname}'", loc))
            else:
                imported_models[mname] = spec
                imported_model_dirs[mname] = model_dir
        except ModelError as exc:
            msg = f"{exc.message} ({exc.hint})" if exc.hint else exc.message
            err_loc = loc
            if isinstance(exc.src, dict) and "file" in exc.src:
                err_loc = SourceLocation(
                    file=str(exc.src["file"]),
                    line=int(exc.src.get("line", 1)),
                    column=int(exc.src.get("column", 1)),
                    yaml_path=str(exc.src.get("yaml_path", loc.yaml_path)),
                )
            diags.append(Stage1Diagnostic(exc.code, msg, err_loc))

    if diags:
        raise Stage1Error(diags)

    next_import: Any = None
    if scene_paths:
        next_import = scene_paths[0] if isinstance(raw_imp, str) else scene_paths
    return model.model_copy(update={"import_": next_import}), imported_models, imported_model_dirs


def _material_to_part_kwargs(raw_mat: Any) -> dict[str, Any]:
    if raw_mat is None:
        return {}
    if isinstance(raw_mat, str):
        return {"material": raw_mat}
    if not isinstance(raw_mat, dict):
        return {}
    out: dict[str, Any] = {}
    for k in (
        "material",
        "color",
        "roughness",
        "metallic",
        "transmission",
        "ior",
        "anisotropy",
        "anisotropy_rotation",
        "clearcoat",
        "clearcoat_roughness",
        "sheen",
        "subsurface",
    ):
        if k in raw_mat and raw_mat[k] is not None:
            out[k] = raw_mat[k]
    if "emission" in raw_mat and raw_mat["emission"] is not None:
        em = raw_mat["emission"]
        out["emission"] = EmissionConfig(**em) if isinstance(em, dict) else em
    if "roughness_variation" in raw_mat and raw_mat["roughness_variation"] is not None:
        rv = raw_mat["roughness_variation"]
        out["roughness_variation"] = RoughnessVariationConfig(**rv) if isinstance(rv, dict) else rv
    if "bump" in raw_mat and raw_mat["bump"] is not None:
        bp = raw_mat["bump"]
        out["bump"] = BumpConfig(**bp) if isinstance(bp, dict) else bp
    return out


def _expand_model_objects(
    merged_model: RootConfigModel,
    merged_smap: dict[str, SourceLocation],
    project_root: Path,
    imported_models: dict[str, dict[str, Any]],
    imported_model_dirs: dict[str, Path] | None = None,
    part_base_dirs: dict[str, Path] | None = None,
) -> tuple[RootConfigModel, dict[str, SourceLocation], dict[str, dict[str, tuple[float, float, float]]]]:
    """Expands `use:` model instances into `mesh_recipe` PartConfigs and root custom anchors."""
    if not any(obj.use is not None for obj in merged_model.objects.values()):
        return merged_model, merged_smap, {}

    new_objects: dict[str, ObjectConfig] = {}
    new_smap = dict(merged_smap)
    custom_anchors: dict[str, dict[str, tuple[float, float, float]]] = {}
    diags: list[Stage1Diagnostic] = []

    for obj_name, obj in merged_model.objects.items():
        if obj.use is None:
            new_objects[obj_name] = obj
            continue

        obj_loc = lookup_source_loc(merged_smap, f"objects.{obj_name}")
        try:
            spec = resolve_model_name(obj.use, project_root=project_root, imported_models=imported_models)
            inst = compile_model_instance(
                obj_name,
                spec,
                param_overrides=obj.params,
                extra_parts=obj.parts,
                verify_geometry=False,
            )
        except ModelError as exc:
            msg = f"{exc.message} ({exc.hint})" if exc.hint else exc.message
            err_loc = obj_loc
            if isinstance(exc.src, dict) and "file" in exc.src:
                err_loc = SourceLocation(
                    file=str(exc.src["file"]),
                    line=int(exc.src.get("line", 1)),
                    column=int(exc.src.get("column", 1)),
                    yaml_path=str(exc.src.get("yaml_path", obj_loc.yaml_path)),
                )
            diags.append(Stage1Diagnostic(exc.code, msg, err_loc))
            continue

        if imported_model_dirs and obj.use in imported_model_dirs:
            model_dir = imported_model_dirs[obj.use]
        elif not obj.use.startswith("builtin:") and (project_root / "models" / f"{obj.use}.model.yaml").is_file():
            model_dir = project_root / "models"
        else:
            model_dir = project_root

        recipe_parts: dict[str, PartConfig] = {}
        for cp in inst.parts:
            mat_kwargs = _material_to_part_kwargs(cp.material)
            recipe_parts[cp.part_name] = PartConfig.from_recipe(
                cp.geometry,
                elevation=cp.elevation,
                offset=cp.offset,
                **mat_kwargs,
            )
            if part_base_dirs is not None:
                part_base_dirs[f"{obj_name}.{cp.part_name}"] = model_dir
            new_smap[f"objects.{obj_name}.parts.{cp.part_name}"] = SourceLocation(
                file=obj_loc.file,
                line=obj_loc.line,
                column=obj_loc.column,
                yaml_path=f"objects.{obj_name}.parts.{cp.part_name}",
            )

        merged_parts = {**recipe_parts, **obj.parts}
        new_objects[obj_name] = obj.model_copy(
            update={
                "use": None,
                "params": {},
                "parts": merged_parts,
            }
        )
        if inst.anchors:
            custom_anchors[obj_name] = {
                aname: (float(coords[0]), float(coords[1]), float(coords[2]))
                for aname, coords in inst.anchors.items()
            }

    if diags:
        raise Stage1Error(diags)

    return merged_model.model_copy(update={"objects": new_objects}), new_smap, custom_anchors


def compile_parsed(
    parsed: ParsedDocument,
    target: str = "blender",
    project_root: Path | None = None,
    entry_file: Path | None = None,
    allow_preview_approximations: bool = False,
) -> CompileOutput:
    """Runs Stage 1 steps 2..8 on a `ParsedDocument`."""
    root_dir = project_root.resolve() if project_root is not None else Path.cwd().resolve()
    model = validate_config(parsed)
    model_for_scene_imports, imported_models, imported_model_dirs = _partition_model_imports(
        model,
        parsed,
        project_root=root_dir,
        entry_file=entry_file,
    )
    merged_model, merged_smap, part_base_dirs = resolve_imports(
        model_for_scene_imports,
        parsed,
        project_root=root_dir,
        entry_file=entry_file,
    )
    expanded_model, expanded_smap, object_custom_anchors = _expand_model_objects(
        merged_model,
        merged_smap,
        project_root=root_dir,
        imported_models=imported_models,
        imported_model_dirs=imported_model_dirs,
        part_base_dirs=part_base_dirs,
    )
    resolved = resolve_names(
        expanded_model,
        parsed,
        source_map_override=expanded_smap,
        project_root=root_dir,
        part_base_dirs=part_base_dirs,
        object_custom_anchors=object_custom_anchors,
    )

    m_size = SIZE_WXH_RE.match(expanded_model.video.size)
    assert m_size is not None
    width, height = int(m_size.group(1)), int(m_size.group(2))

    layout = compute_layout(
        resolved,
        width=width,
        height=height,
        object_custom_anchors=object_custom_anchors,
    )
    expansion = expand_story(resolved, layout=layout)
    tracks = build_timeline(expansion.spans, layout, expanded_model.video.fps)
    cuts = build_cuts(
        expansion.cuts,
        default_camera=layout.default_camera_id,
        fps=expanded_model.video.fps,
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
    warnings: list[Stage1Diagnostic] = [*layout.warnings, *expansion.warnings]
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

    # Sections 24.2 & 28.9: Triangle budget check across assets and mesh_recipe nodes
    constants = get_constants()
    warn_asset_limit = int(constants.get("triangle_warn_asset", 150000))
    warn_scene_limit = int(constants.get("triangle_warn_scene", 1000000))

    asset_tris_map: dict[str, int] = {}
    ir_like_objects: list[dict[str, Any]] = []
    node_src_map: dict[str, SourceLocation] = {}
    for node in layout.nodes:
        node_src_map[node.id] = node.src
        if node.geometry["kind"] == "asset":
            aid, sidecar = resolved.asset_infos[node.id]
            if sidecar.get("triangles") is not None:
                asset_tris_map[aid] = int(sidecar["triangles"])
        ir_like_objects.append(
            {
                "id": node.id,
                "geometry": node.geometry,
                "pre_subdivide": node.pre_subdivide,
            }
        )

    budget_report = check_scene_triangle_budgets(
        ir_like_objects,
        asset_triangles=asset_tris_map,
        warn_asset=warn_asset_limit,
        warn_scene=warn_scene_limit,
    )
    for bw in budget_report.warnings:
        w_src = node_src_map.get(bw.node_id, lookup_source_loc(expanded_smap, "objects")) if bw.node_id else lookup_source_loc(expanded_smap, "objects")
        warnings.append(Stage1Diagnostic(bw.code, bw.message, w_src))

    triangle_totals = {
        "scene_triangles": budget_report.total_triangles,
        "asset_parts": budget_report.per_node,
    }
    camera_info = {
        cam_id: {
            "fit": cspec.fit,
            "d": cspec.framing_distance_m,
            "fill": (
                {"x": cspec.fill_achieved[0], "y": cspec.fill_achieved[1]}
                if cspec.fill_achieved is not None
                else None
            ),
        }
        for cam_id, cspec in layout.cameras.items()
    }
    ir_model, ir_json = emit_ir(
        resolved,
        layout,
        tracks,
        cuts=cuts,
        clips=expansion.clips,
        target=target,
        allow_preview_approximations=allow_preview_approximations,
        warnings_out=warnings,
    )
    return CompileOutput(
        ir=ir_model,
        ir_json=ir_json,
        warnings=warnings,
        triangle_totals=triangle_totals,
        camera_info=camera_info,
    )


def compile_text(
    raw_text: str,
    file_label: str = "video.yaml",
    target: str = "blender",
    project_root: str | Path | None = None,
    allow_preview_approximations: bool = False,
) -> CompileOutput:
    """Compiles YAML 1.2 / JSON text directly to `SceneIR` and canonical JSON."""
    parsed = parse_config_text(raw_text, file_label=file_label)
    root_path = Path(project_root) if project_root is not None else None
    return compile_parsed(
        parsed,
        target=target,
        project_root=root_path,
        allow_preview_approximations=allow_preview_approximations,
    )


def compile_file(
    config_path: str | Path,
    project_root: str | Path | None = None,
    target: str = "blender",
    view_override: str | None = None,
    allow_preview_approximations: bool = False,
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
    return compile_parsed(
        parsed,
        target=target,
        project_root=root_path,
        entry_file=cfg_path,
        allow_preview_approximations=allow_preview_approximations,
    )
