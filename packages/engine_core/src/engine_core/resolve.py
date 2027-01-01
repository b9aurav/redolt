"""Stage 1 sandbox, import resolution, sidecar verification, and name resolution."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import struct
from typing import Any, Iterable

from .colors import HEX_COLOR_RE
from .data import (
    get_colors_table,
    get_constants,
    get_easings_table,
    get_light_presets,
    get_material_presets,
    round_half_up,
)
from .errors import SourceLocation, Stage1Diagnostic, Stage1Error, suggest_near_match
from .parse import ParsedDocument, parse_config_file
from .schema.config_schema import (
    DO_CALL_RE,
    IDENT_RE,
    LENGTH_S_RE,
    PARAM_REF_RE,
    CameraConfig,
    ColorSkyConfig,
    EmissionConfig,
    HdriSkyConfig,
    ImportFragmentModel,
    RootConfigModel,
    StoryCameraConfig,
    StoryCutConfig,
    StoryPlayClipConfig,
    StoryStateConfig,
    lookup_source_loc,
    validate_config,
)

def _format_allowed_values(candidates: Iterable[str]) -> str:
    return ", ".join(sorted(candidates))


VALID_ANCHORS = frozenset({"top", "bottom", "left_edge", "right_edge", "front_edge", "back_edge", "center"})
SUPPORTED_ASSET_EXTS = frozenset({".glb", ".blend"})
SUPPORTED_HDRI_EXTS = frozenset({".hdr", ".exr"})
SUPPORTED_FONT_EXTS = frozenset({".ttf", ".otf"})
SUPPORTED_AUDIO_EXTS = frozenset({".wav", ".mp3", ".ogg"})
SUPPORTED_DECAL_EXTS = frozenset({".png", ".jpg", ".jpeg"})
DECAL_IMAGE_MAX_PX = 4096
CAMERA_PRESET_ARITY: dict[str, int] = {
    "dolly_in": 1,
    "orbit": 1,
    "crane_up": 1,
    "rack_zoom": 1,
}


@dataclass(frozen=True)
class ResolvedConfig:
    """Validated and reference-checked config paired with source metadata and assets."""

    model: RootConfigModel
    source_map: dict[str, SourceLocation]
    entry_name: str
    sha256: str
    assets: list[dict[str, Any]]
    easings_canonical: dict[str, str]
    cameras: dict[str, CameraConfig] = field(default_factory=dict)
    uses_camera_nodes: bool = False
    asset_infos: dict[str, tuple[str, dict[str, Any]]] = field(default_factory=dict)
    font_asset_ids: dict[str, str] = field(default_factory=dict)
    decal_asset_ids: dict[str, str] = field(default_factory=dict)
    audio_entries: list[dict[str, Any]] = field(default_factory=list)
    hdri_asset_id: str | None = None


def parse_do_call(do_str: str) -> tuple[str, list[float]]:
    """Parses `'bounce(0.8, 3)'` or `'spin'` into `(action_name, [float_args])`."""
    m = DO_CALL_RE.match(do_str.strip())
    assert m is not None
    name = m.group(1)
    raw_args = m.group(2)
    if raw_args is None or raw_args.strip() == "":
        return name, []
    return name, [float(a.strip()) for a in raw_args.split(",")]


def compute_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def resolve_sandboxed_path(
    raw_path: str,
    base_dir: Path,
    project_root: Path,
    src: SourceLocation,
) -> Path:
    """Resolves `raw_path` relative to `base_dir` and guarantees it stays within `project_root`."""
    if not raw_path or "://" in raw_path:
        raise Stage1Error([Stage1Diagnostic("E_PATH_ESCAPE", f"Path escapes sandbox or is a URL: {raw_path!r}", src)])
    norm = raw_path.replace("\\", "/")
    if norm.startswith("/") or (len(norm) >= 2 and norm[1] == ":" and norm[0].isalpha()):
        raise Stage1Error([Stage1Diagnostic("E_PATH_ESCAPE", f"Absolute paths are forbidden: {raw_path!r}", src)])

    root_abs = Path(os.path.abspath(project_root))
    base_abs = Path(os.path.abspath(base_dir))
    lex_candidate = Path(os.path.normpath(os.path.join(base_abs, norm)))
    try:
        lex_candidate.relative_to(root_abs)
    except ValueError as exc:
        raise Stage1Error(
            [Stage1Diagnostic("E_PATH_ESCAPE", f"Path escapes project root: {raw_path!r}", src)]
        ) from exc

    root_real = project_root.resolve()
    cand_real = lex_candidate.resolve()
    try:
        cand_real.relative_to(root_real)
    except ValueError as exc:
        raise Stage1Error(
            [Stage1Diagnostic("E_PATH_ESCAPE", f"Symlink target escapes project root: {raw_path!r}", src)]
        ) from exc

    return cand_real


def _sanitize_asset_id(stem: str, used_ids: set[str]) -> str:
    clean = re.sub(r"[^a-z0-9_]", "_", stem.lower())
    if not clean or not clean[0].isalpha():
        clean = f"a_{clean}"
    cand = clean
    suffix = 2
    while cand in used_ids:
        cand = f"{clean}_{suffix}"
        suffix += 1
    used_ids.add(cand)
    return cand


def resolve_imports(
    model: RootConfigModel,
    parsed: ParsedDocument,
    project_root: Path,
    entry_file: Path | None = None,
) -> tuple[RootConfigModel, dict[str, SourceLocation], dict[str, Path]]:
    """Loads `import` files recursively, detecting cycles, depth limits, and sandbox escapes."""
    max_depth = int(get_constants()["limits"]["max_import_depth"])
    root_real = project_root.resolve()
    entry_real = entry_file.resolve() if entry_file is not None else (root_real / parsed.entry_name)
    entry_dir = entry_real.parent

    if entry_file is not None:
        try:
            entry_real.relative_to(root_real)
        except ValueError as exc:
            root_loc = lookup_source_loc(parsed.source_map, "<root>")
            raise Stage1Error(
                [Stage1Diagnostic("E_PATH_ESCAPE", f"Entry file '{entry_file}' is outside project root", root_loc)]
            ) from exc

    merged_actions = dict(model.actions)
    merged_objects = dict(model.objects)
    merged_smap = dict(parsed.source_map)
    part_base_dirs: dict[str, Path] = {
        f"{oname}.{pname}": entry_dir
        for oname, o in model.objects.items()
        for pname in o.parts
    }

    active_stack: list[Path] = [entry_real]
    loaded_files: set[Path] = {entry_real}

    def _merge_imports(import_spec: str | list[str] | None, cur_dir: Path, cur_smap: dict[str, SourceLocation], depth: int) -> None:
        if not import_spec:
            return
        items = [import_spec] if isinstance(import_spec, str) else list(import_spec)
        imp_base_loc = lookup_source_loc(cur_smap, "import")

        if depth > max_depth:
            raise Stage1Error(
                [Stage1Diagnostic("E_LIMIT", f"Import depth {depth} exceeds limit ({max_depth})", imp_base_loc)]
            )

        for idx, raw_imp in enumerate(items):
            imp_loc = lookup_source_loc(
                cur_smap, f"import[{idx}]" if isinstance(import_spec, list) else "import"
            )
            imp_path = resolve_sandboxed_path(raw_imp, cur_dir, root_real, imp_loc)
            if imp_path in active_stack:
                raise Stage1Error(
                    [Stage1Diagnostic("E_IMPORT_CYCLE", f"Cyclic import detected for '{raw_imp}'", imp_loc)]
                )
            if not imp_path.is_file():
                raise Stage1Error(
                    [Stage1Diagnostic("E_SCHEMA", f"Imported file not found: '{raw_imp}'", imp_loc)]
                )
            if imp_path in loaded_files:
                continue

            sub_parsed = parse_config_file(imp_path, project_root=root_real)
            sub_model: ImportFragmentModel = validate_config(sub_parsed, model_cls=ImportFragmentModel)

            active_stack.append(imp_path)
            _merge_imports(sub_model.import_, imp_path.parent, sub_parsed.source_map, depth + 1)
            active_stack.pop()
            loaded_files.add(imp_path)

            for act_name, act_def in sub_model.actions.items():
                if act_name in merged_actions:
                    raise Stage1Error(
                        [
                            Stage1Diagnostic(
                                "E_DUPLICATE_ID",
                                f"Duplicate action '{act_name}' from import '{raw_imp}'",
                                lookup_source_loc(sub_parsed.source_map, f"actions.{act_name}"),
                            )
                        ]
                    )
                merged_actions[act_name] = act_def
            for k, loc in sub_parsed.source_map.items():
                if k.startswith("actions.") or k.startswith("objects."):
                    merged_smap[k] = loc

            for obj_name, obj_def in sub_model.objects.items():
                if obj_name in merged_objects:
                    raise Stage1Error(
                        [
                            Stage1Diagnostic(
                                "E_DUPLICATE_ID",
                                f"Duplicate object '{obj_name}' from import '{raw_imp}'",
                                lookup_source_loc(sub_parsed.source_map, f"objects.{obj_name}"),
                            )
                        ]
                    )
                merged_objects[obj_name] = obj_def
                for pname in obj_def.parts:
                    part_base_dirs[f"{obj_name}.{pname}"] = imp_path.parent

    _merge_imports(model.import_, entry_dir, parsed.source_map, depth=1)

    if not merged_objects:
        raise Stage1Error(
            [Stage1Diagnostic("E_SCHEMA", "Config must define at least one object", lookup_source_loc(merged_smap, "<root>"))]
        )

    merged_model = model.model_copy(update={"actions": merged_actions, "objects": merged_objects, "import_": None})
    return merged_model, merged_smap, part_base_dirs


def _check_color(val: str, loc: SourceLocation, colors: dict[str, str], diags: list[Stage1Diagnostic]) -> None:
    if val not in colors and not HEX_COLOR_RE.match(val):
        hint = suggest_near_match(val, colors.keys())
        diags.append(Stage1Diagnostic("E_COLOR", f"Unknown or invalid color '{val}'", loc, hint=hint))


def _check_param_refs_in_value(
    val: Any,
    params: set[str],
    loc: SourceLocation,
    diags: list[Stage1Diagnostic],
) -> None:
    if isinstance(val, str) and PARAM_REF_RE.match(val):
        pname = val[1:]
        if pname not in params:
            hint = suggest_near_match(pname, params)
            diags.append(Stage1Diagnostic("E_UNKNOWN_PARAM", f"Unknown parameter '${pname}'", loc, hint=hint))
    elif isinstance(val, tuple):
        for item in val:
            _check_param_refs_in_value(item, params, loc, diags)


def _detect_cycle(edges: dict[str, str | None]) -> str | None:
    for start in edges:
        seen: set[str] = set()
        cur: str | None = start
        while cur is not None:
            if cur in seen:
                return cur
            seen.add(cur)
            cur = edges.get(cur)
    return None


def _load_and_verify_sidecar(
    raw_asset: str,
    base_dir: Path,
    project_root: Path,
    loc: SourceLocation,
    used_asset_ids: set[str],
    assets_by_key: dict[tuple[str, str], dict[str, Any]],
) -> tuple[str, dict[str, Any]]:
    asset_path = resolve_sandboxed_path(raw_asset, base_dir, project_root, loc)
    if asset_path.suffix.lower() not in SUPPORTED_ASSET_EXTS:
        raise Stage1Error(
            [
                Stage1Diagnostic(
                    "E_SCHEMA",
                    f"Unsupported asset extension '{asset_path.suffix}' (expected .glb or .blend)",
                    loc,
                )
            ]
        )
    if not asset_path.is_file():
        raise Stage1Error(
            [Stage1Diagnostic("E_ASSET_MISSING", f"Asset file not found: '{raw_asset}'", loc)]
        )

    rel_posix = asset_path.relative_to(project_root.resolve()).as_posix()
    actual_sha = compute_sha256(asset_path)

    sidecar_primary = asset_path.with_suffix(".assetinfo.json")
    sidecar_alt = Path(f"{asset_path}.assetinfo.json")
    sidecar_path = sidecar_primary if sidecar_primary.is_file() else (sidecar_alt if sidecar_alt.is_file() else None)

    inspect_cmd = (
        f"blender --factory-startup -b -P packages/engine_blender/src/engine_blender/tools/inspect_asset.py -- {rel_posix}"
    )
    if sidecar_path is None:
        raise Stage1Error(
            [
                Stage1Diagnostic(
                    "E_ASSETINFO_MISSING",
                    f"Missing assetinfo sidecar for '{rel_posix}'",
                    loc,
                    hint=f"Run: {inspect_cmd}",
                )
            ]
        )

    try:
        sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
        bbox = sidecar["bbox"]
        _min, _max = bbox["min"], bbox["max"]
        if len(_min) != 3 or len(_max) != 3:
            raise ValueError("bbox must have 3-element min/max")
        segs = sidecar["segments"]
        _ = (int(segs["x"]), int(segs["y"]), int(segs["z"]))
        _ = sidecar["sha256"]
        if "triangles" in sidecar and sidecar["triangles"] is not None:
            if isinstance(sidecar["triangles"], bool) or int(sidecar["triangles"]) < 0:
                raise ValueError("triangles must be a non-negative integer")
        if "clips" in sidecar and sidecar["clips"] is not None:
            if not isinstance(sidecar["clips"], list):
                raise ValueError("clips must be a list")
            for c_item in sidecar["clips"]:
                if not isinstance(c_item, dict) or not c_item.get("name"):
                    raise ValueError("each clip must define a non-empty 'name'")
                if int(c_item.get("frames", 0)) < 1:
                    raise ValueError("each clip must define 'frames' >= 1")
        if "shape_keys" in sidecar and sidecar["shape_keys"] is not None:
            if not isinstance(sidecar["shape_keys"], list):
                raise ValueError("shape_keys must be a list")
            for sk_item in sidecar["shape_keys"]:
                if isinstance(sk_item, str):
                    if not sk_item:
                        raise ValueError("shape_keys string entries must be non-empty")
                elif isinstance(sk_item, dict):
                    if not isinstance(sk_item.get("name"), str) or not sk_item["name"]:
                        raise ValueError("shape_keys object must define non-empty 'name'")
                    smin = float(sk_item.get("min", 0.0))
                    smax = float(sk_item.get("max", 1.0))
                    if smin > smax:
                        raise ValueError(f"shape_key '{sk_item['name']}' min ({smin}) > max ({smax})")
                else:
                    raise ValueError("shape_keys entries must be strings or objects")
        if "materials" in sidecar and sidecar["materials"] is not None:
            if not isinstance(sidecar["materials"], list) or not all(isinstance(m, str) for m in sidecar["materials"]):
                raise ValueError("materials must be a list of strings")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise Stage1Error(
            [Stage1Diagnostic("E_SCHEMA", f"Invalid assetinfo sidecar '{sidecar_path.name}': {exc}", loc)]
        ) from exc

    if sidecar["sha256"] != actual_sha:
        raise Stage1Error(
            [
                Stage1Diagnostic(
                    "E_ASSETINFO_STALE",
                    f"Assetinfo sidecar '{sidecar_path.name}' sha256 does not match '{rel_posix}'",
                    loc,
                    hint=f"Re-run: {inspect_cmd}",
                )
            ]
        )

    key = (rel_posix, actual_sha)
    if key not in assets_by_key:
        asset_id = _sanitize_asset_id(asset_path.stem, used_asset_ids)
        assets_by_key[key] = {"id": asset_id, "path": rel_posix, "sha256": actual_sha}
    return assets_by_key[key]["id"], sidecar


def parse_sidecar_shape_keys(sidecar: dict[str, Any]) -> dict[str, tuple[float, float]]:
    """Normalizes sidecar `shape_keys` (objects or legacy strings) into `{name: (min, max)}`."""
    out: dict[str, tuple[float, float]] = {}
    for item in sidecar.get("shape_keys") or ():
        if isinstance(item, str):
            out[item] = (0.0, 1.0)
        elif isinstance(item, dict):
            out[str(item["name"])] = (float(item.get("min", 0.0)), float(item.get("max", 1.0)))
    return out


def _register_hdri_asset(
    raw_hdri: str,
    base_dir: Path,
    project_root: Path,
    loc: SourceLocation,
    used_asset_ids: set[str],
    assets_by_key: dict[tuple[str, str], dict[str, Any]],
) -> str:
    hdri_path = resolve_sandboxed_path(raw_hdri, base_dir, project_root, loc)
    if hdri_path.suffix.lower() not in SUPPORTED_HDRI_EXTS:
        raise Stage1Error(
            [
                Stage1Diagnostic(
                    "E_SCHEMA",
                    f"Unsupported HDRI extension '{hdri_path.suffix}' (expected .hdr or .exr)",
                    loc,
                )
            ]
        )
    if not hdri_path.is_file():
        raise Stage1Error(
            [Stage1Diagnostic("E_ASSET_MISSING", f"HDRI file not found: '{raw_hdri}'", loc)]
        )
    rel_posix = hdri_path.relative_to(project_root.resolve()).as_posix()
    actual_sha = compute_sha256(hdri_path)
    key = (rel_posix, actual_sha)
    if key not in assets_by_key:
        asset_id = _sanitize_asset_id(hdri_path.stem, used_asset_ids)
        assets_by_key[key] = {"id": asset_id, "path": rel_posix, "sha256": actual_sha}
    return assets_by_key[key]["id"]


def _register_binary_asset(
    raw_path: str,
    base_dir: Path,
    project_root: Path,
    loc: SourceLocation,
    allowed_exts: frozenset[str],
    kind_label: str,
    used_asset_ids: set[str],
    assets_by_key: dict[tuple[str, str], dict[str, Any]],
) -> str:
    file_path = resolve_sandboxed_path(raw_path, base_dir, project_root, loc)
    if file_path.suffix.lower() not in allowed_exts:
        exts_str = ", ".join(sorted(allowed_exts))
        raise Stage1Error(
            [
                Stage1Diagnostic(
                    "E_SCHEMA",
                    f"Unsupported {kind_label} extension '{file_path.suffix}' (expected {exts_str})",
                    loc,
                )
            ]
        )
    if not file_path.is_file():
        raise Stage1Error(
            [Stage1Diagnostic("E_ASSET_MISSING", f"{kind_label.capitalize()} file not found: '{raw_path}'", loc)]
        )
    rel_posix = file_path.relative_to(project_root.resolve()).as_posix()
    actual_sha = compute_sha256(file_path)
    key = (rel_posix, actual_sha)
    if key not in assets_by_key:
        asset_id = _sanitize_asset_id(file_path.stem, used_asset_ids)
        assets_by_key[key] = {"id": asset_id, "path": rel_posix, "sha256": actual_sha}
    return assets_by_key[key]["id"]


def read_image_dimensions(path: Path, loc: SourceLocation) -> tuple[int, int]:
    """Reads PNG or JPEG pixel dimensions from file headers using only the standard library."""
    ext = path.suffix.lower()
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise Stage1Error([Stage1Diagnostic("E_ASSET_MISSING", f"Cannot read image '{path.name}': {exc}", loc)]) from exc

    if ext == ".png":
        if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
            raise Stage1Error([Stage1Diagnostic("E_SCHEMA", f"Invalid PNG header in '{path.name}'", loc)])
        width, height = struct.unpack(">II", data[16:24])
        if width <= 0 or height <= 0:
            raise Stage1Error([Stage1Diagnostic("E_SCHEMA", f"Invalid PNG dimensions in '{path.name}'", loc)])
        return width, height

    if ext in (".jpg", ".jpeg"):
        if len(data) < 4 or data[:2] != b"\xff\xd8":
            raise Stage1Error([Stage1Diagnostic("E_SCHEMA", f"Invalid JPEG header in '{path.name}'", loc)])
        pos = 2
        n = len(data)
        sof_markers = {
            0xC0, 0xC1, 0xC2, 0xC3,
            0xC5, 0xC6, 0xC7,
            0xC9, 0xCA, 0xCB,
            0xCD, 0xCE, 0xCF,
        }
        while pos < n:
            while pos < n and data[pos] != 0xFF:
                pos += 1
            while pos < n and data[pos] == 0xFF:
                pos += 1
            if pos >= n:
                break
            marker = data[pos]
            pos += 1
            if marker in (0x00, 0x01) or (0xD0 <= marker <= 0xD8):
                continue
            if marker in (0xD9, 0xDA):
                break
            if pos + 2 > n:
                break
            seg_len = struct.unpack(">H", data[pos : pos + 2])[0]
            if seg_len < 2 or pos + seg_len > n:
                break
            if marker in sof_markers:
                if seg_len < 7 or pos + 7 > n:
                    break
                height, width = struct.unpack(">HH", data[pos + 3 : pos + 7])
                if width <= 0 or height <= 0:
                    raise Stage1Error([Stage1Diagnostic("E_SCHEMA", f"Invalid JPEG dimensions in '{path.name}'", loc)])
                return width, height
            pos += seg_len
        raise Stage1Error([Stage1Diagnostic("E_SCHEMA", f"Could not find JPEG dimensions in '{path.name}'", loc)])

    raise Stage1Error([Stage1Diagnostic("E_SCHEMA", f"Unsupported image format '{ext}'", loc)])


def resolve_names(
    model: RootConfigModel,
    parsed: ParsedDocument,
    source_map_override: dict[str, SourceLocation] | None = None,
    project_root: Path | None = None,
    part_base_dirs: dict[str, Path] | None = None,
    object_custom_anchors: dict[str, dict[str, tuple[float, float, float]]] | None = None,
) -> ResolvedConfig:
    """Resolves all object, part, action, clip, parameter, anchor, preset, color, and camera references."""
    diags: list[Stage1Diagnostic] = []
    smap = source_map_override if source_map_override is not None else parsed.source_map
    root_dir = project_root.resolve() if project_root is not None else Path.cwd().resolve()
    base_dirs = part_base_dirs or {}

    constants = get_constants()
    colors = get_colors_table()
    easings_raw = get_easings_table()
    canonical_easings: dict[str, str] = {name: name for name in easings_raw["canonical"]}
    canonical_easings.update(easings_raw["aliases"])
    light_presets = get_light_presets()
    material_presets = get_material_presets()

    vid_len_s = float(LENGTH_S_RE.match(model.video.length).group(1))  # type: ignore[union-attr]
    total_frames = round_half_up(vid_len_s * model.video.fps) + 1
    max_frames = int(constants["limits"]["max_total_frames"])
    if total_frames > max_frames:
        diags.append(
            Stage1Diagnostic(
                "E_LIMIT",
                f"Total frames ({total_frames}) exceeds limit ({max_frames})",
                lookup_source_loc(smap, "video"),
            )
        )

    if model.cameras is not None:
        cameras_map: dict[str, CameraConfig] = dict(model.cameras)
    else:
        cameras_map = {"main": model.camera if model.camera is not None else CameraConfig()}

    has_camera_story = any(isinstance(e, (StoryCameraConfig, StoryCutConfig)) for e in model.story)
    has_cam_extras = any(cam.dof is not None or cam.lens_mm is not None for cam in cameras_map.values())
    uses_camera_nodes = bool(model.cameras is not None or has_camera_story or has_cam_extras)

    cam_node_count = sum(1 if cam.view == "top" else 2 for cam in cameras_map.values()) if uses_camera_nodes else 0
    focus_anchors_unique = {
        cam.dof.focus_on
        for cam in cameras_map.values()
        if cam.dof is not None and cam.dof.focus_on.count(".") == 2
    }
    total_nodes = len(model.objects) + sum(len(o.parts) for o in model.objects.values()) + cam_node_count + len(focus_anchors_unique)
    max_objects = int(constants["limits"]["max_objects"])
    if total_nodes > max_objects:
        diags.append(
            Stage1Diagnostic(
                "E_LIMIT",
                f"Total object/part nodes ({total_nodes}) exceeds limit ({max_objects})",
                lookup_source_loc(smap, "objects"),
            )
        )

    obj_names = set(model.objects.keys())
    cam_names = set(cameras_map.keys())
    for cname in cam_names:
        if cname in obj_names:
            c_path = f"cameras.{cname}" if model.cameras is not None else "camera"
            diags.append(
                Stage1Diagnostic(
                    "E_DUPLICATE_ID",
                    f"Camera id '{cname}' collides with object id '{cname}'",
                    lookup_source_loc(smap, c_path),
                )
            )

    on_top_edges: dict[str, str | None] = {}
    used_asset_ids: set[str] = set()
    assets_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    asset_infos: dict[str, tuple[str, dict[str, Any]]] = {}
    font_asset_ids: dict[str, str] = {}
    decal_asset_ids: dict[str, str] = {}

    for obj_name, obj in model.objects.items():
        obj_loc = lookup_source_loc(smap, f"objects.{obj_name}")
        parent_obj_ref: str | None = None
        if obj.on_top_of is not None:
            parent_obj_ref = obj.on_top_of
            if obj.on_top_of not in obj_names:
                hint = suggest_near_match(obj.on_top_of, obj_names)
                diags.append(
                    Stage1Diagnostic(
                        "E_UNKNOWN_OBJECT",
                        f"Object '{obj_name}' references unknown on_top_of '{obj.on_top_of}'",
                        lookup_source_loc(smap, f"objects.{obj_name}.on_top_of"),
                        hint=hint,
                    )
                )
        elif obj.attach_to is not None:
            ref_parts = obj.attach_to.split(".")
            ref_obj, ref_part, ref_anchor = ref_parts[0], ref_parts[1], ref_parts[2]
            att_loc = lookup_source_loc(smap, f"objects.{obj_name}.attach_to")
            if ref_obj not in obj_names:
                hint = suggest_near_match(ref_obj, obj_names)
                diags.append(
                    Stage1Diagnostic(
                        "E_UNKNOWN_OBJECT",
                        f"Object '{obj_name}' attach_to references unknown object '{ref_obj}'",
                        att_loc,
                        hint=hint,
                    )
                )
            else:
                parent_obj_ref = ref_obj
                ref_part_names = set(model.objects[ref_obj].parts.keys())
                if ref_part not in ref_part_names:
                    hint = suggest_near_match(ref_part, ref_part_names)
                    diags.append(
                        Stage1Diagnostic(
                            "E_UNKNOWN_PART",
                            f"{ref_obj} has no part '{ref_part}'",
                            att_loc,
                            hint=hint,
                        )
                    )
            if ref_anchor not in VALID_ANCHORS:
                hint = suggest_near_match(ref_anchor, VALID_ANCHORS)
                diags.append(
                    Stage1Diagnostic(
                        "E_UNKNOWN_ANCHOR",
                        f"Unknown anchor '{ref_anchor}'",
                        att_loc,
                        hint=hint,
                    )
                )
        on_top_edges[obj_name] = parent_obj_ref

        part_names = set(obj.parts.keys())
        attach_edges: dict[str, str | None] = {}
        for part_name, part in obj.parts.items():
            part_key = f"{obj_name}.{part_name}"
            part_path = f"objects.{obj_name}.parts.{part_name}"
            if part.material is not None and part.material not in material_presets:
                hint = suggest_near_match(part.material, material_presets.keys())
                diags.append(
                    Stage1Diagnostic(
                        "E_UNKNOWN_PRESET",
                        f"Unknown material preset '{part.material}'. Allowed values: {_format_allowed_values(material_presets.keys())}",
                        lookup_source_loc(smap, f"{part_path}.material"),
                        hint=hint,
                    )
                )

            if part.asset is not None:
                try:
                    aid, sidecar = _load_and_verify_sidecar(
                        part.asset,
                        base_dirs.get(part_key, root_dir),
                        root_dir,
                        lookup_source_loc(smap, f"{part_path}.asset"),
                        used_asset_ids,
                        assets_by_key,
                    )
                    asset_infos[part_key] = (aid, sidecar)
                    if isinstance(part.shape, dict):
                        sk_bounds = parse_sidecar_shape_keys(sidecar)
                        for sk_name, sk_val in part.shape.items():
                            sk_loc = lookup_source_loc(smap, f"{part_path}.shape.{sk_name}")
                            if sk_name not in sk_bounds:
                                hint = suggest_near_match(sk_name, sk_bounds.keys())
                                diags.append(
                                    Stage1Diagnostic(
                                        "E_UNKNOWN_SHAPE_KEY",
                                        f"Asset part '{part_key}' has no shape key '{sk_name}'",
                                        sk_loc,
                                        hint=hint,
                                    )
                                )
                            else:
                                lo, hi = sk_bounds[sk_name]
                                if float(sk_val) < lo - 1e-9 or float(sk_val) > hi + 1e-9:
                                    diags.append(
                                        Stage1Diagnostic(
                                            "E_SHAPE_KEY_RANGE",
                                            f"Shape key '{sk_name}' value {sk_val} outside [{lo}, {hi}]",
                                            sk_loc,
                                        )
                                    )
                    if part.material_override is not None:
                        sidecar_mats = list(sidecar.get("materials") or ())
                        for slot_name, ov_spec in part.material_override.items():
                            ov_loc = lookup_source_loc(smap, f"{part_path}.material_override.{slot_name}")
                            if slot_name not in sidecar_mats:
                                hint = suggest_near_match(slot_name, sidecar_mats)
                                diags.append(
                                    Stage1Diagnostic(
                                        "E_UNKNOWN_MATERIAL_SLOT",
                                        f"Asset part '{part_key}' has no material slot '{slot_name}'",
                                        ov_loc,
                                        hint=hint,
                                    )
                                )
                                continue
                            if isinstance(ov_spec, str):
                                if ov_spec not in material_presets:
                                    hint = suggest_near_match(ov_spec, material_presets.keys())
                                    diags.append(
                                        Stage1Diagnostic(
                                            "E_UNKNOWN_PRESET",
                                            f"Unknown material preset '{ov_spec}'. Allowed values: {_format_allowed_values(material_presets.keys())}",
                                            ov_loc,
                                            hint=hint,
                                        )
                                    )
                            else:
                                if ov_spec.material is not None and ov_spec.material not in material_presets:
                                    hint = suggest_near_match(ov_spec.material, material_presets.keys())
                                    diags.append(
                                        Stage1Diagnostic(
                                            "E_UNKNOWN_PRESET",
                                            f"Unknown material preset '{ov_spec.material}'. Allowed values: {_format_allowed_values(material_presets.keys())}",
                                            lookup_source_loc(smap, f"{part_path}.material_override.{slot_name}.material"),
                                            hint=hint,
                                        )
                                    )
                                if ov_spec.color is not None:
                                    _check_color(
                                        ov_spec.color,
                                        lookup_source_loc(smap, f"{part_path}.material_override.{slot_name}.color"),
                                        colors,
                                        diags,
                                    )
                                if ov_spec.emission is not None:
                                    em_c = (
                                        ov_spec.emission.color
                                        if isinstance(ov_spec.emission, EmissionConfig)
                                        else ov_spec.emission
                                    )
                                    _check_color(
                                        em_c,
                                        lookup_source_loc(smap, f"{part_path}.material_override.{slot_name}.emission"),
                                        colors,
                                        diags,
                                    )
                except Stage1Error as exc:
                    diags.extend(exc.items)
            else:
                if part.recipe is not None and part.recipe.get("kind") == "decal":
                    try:
                        decal_loc = lookup_source_loc(smap, part_path)
                        did = _register_binary_asset(
                            part.recipe["image"],
                            base_dirs.get(part_key, root_dir),
                            root_dir,
                            decal_loc,
                            SUPPORTED_DECAL_EXTS,
                            "decal image",
                            used_asset_ids,
                            assets_by_key,
                        )
                        decal_path = resolve_sandboxed_path(
                            part.recipe["image"], base_dirs.get(part_key, root_dir), root_dir, decal_loc
                        )
                        dw, dh = read_image_dimensions(decal_path, decal_loc)
                        if dw > DECAL_IMAGE_MAX_PX or dh > DECAL_IMAGE_MAX_PX:
                            diags.append(
                                Stage1Diagnostic(
                                    "E_LIMIT",
                                    f"Decal image '{part.recipe['image']}' dimensions ({dw}x{dh}) exceed {DECAL_IMAGE_MAX_PX}x{DECAL_IMAGE_MAX_PX}",
                                    decal_loc,
                                )
                            )
                        else:
                            decal_asset_ids[part_key] = did
                    except Stage1Error as exc:
                        diags.extend(exc.items)
                if part.color is not None:
                    _check_color(part.color, lookup_source_loc(smap, f"{part_path}.color"), colors, diags)
                if part.text is not None and part.font is not None:
                    try:
                        fid = _register_binary_asset(
                            part.font,
                            base_dirs.get(part_key, root_dir),
                            root_dir,
                            lookup_source_loc(smap, f"{part_path}.font"),
                            SUPPORTED_FONT_EXTS,
                            "font",
                            used_asset_ids,
                            assets_by_key,
                        )
                        font_asset_ids[part_key] = fid
                    except Stage1Error as exc:
                        diags.extend(exc.items)

            if part.emission is not None:
                em_color = part.emission.color if isinstance(part.emission, EmissionConfig) else part.emission
                _check_color(em_color, lookup_source_loc(smap, f"{part_path}.emission"), colors, diags)

            if part.attach_to is not None:
                target_part, anchor = part.attach_to.split(".", 1)
                attach_edges[part_name] = target_part
                att_loc = lookup_source_loc(smap, f"{part_path}.attach_to")
                if target_part not in part_names:
                    hint = suggest_near_match(target_part, part_names)
                    diags.append(
                        Stage1Diagnostic(
                            "E_UNKNOWN_PART",
                            f"{obj_name} has no part '{target_part}'",
                            att_loc,
                            hint=hint,
                        )
                    )
                if anchor not in VALID_ANCHORS:
                    hint = suggest_near_match(anchor, VALID_ANCHORS)
                    diags.append(
                        Stage1Diagnostic(
                            "E_UNKNOWN_ANCHOR",
                            f"Unknown anchor '{anchor}'",
                            att_loc,
                            hint=hint,
                        )
                    )
            else:
                attach_edges[part_name] = None

        ctrl_names = set(obj.controls.keys())
        obj_custom_anchor_names = sorted((object_custom_anchors or {}).get(obj_name, {}).keys())
        allowed_rotate_pivots = VALID_ANCHORS | set(obj_custom_anchor_names)
        part_rotate_pivots: dict[str, str] = {}
        part_bend_axes: dict[str, str] = {}
        part_bend_pivots: dict[str, str] = {}
        for ctrl_name, ctrl in obj.controls.items():
            ctrl_path = f"objects.{obj_name}.controls.{ctrl_name}"
            if ctrl.part not in part_names:
                hint = suggest_near_match(ctrl.part, part_names)
                diags.append(
                    Stage1Diagnostic(
                        "E_UNKNOWN_PART",
                        f"{obj_name} has no part '{ctrl.part}'",
                        lookup_source_loc(smap, f"{ctrl_path}.part"),
                        hint=hint,
                    )
                )
            if ctrl.type == "bend" and ctrl.axis is not None:
                prev_ax = part_bend_axes.get(ctrl.part)
                if prev_ax is not None and prev_ax != ctrl.axis:
                    diags.append(
                        Stage1Diagnostic(
                            "E_SCHEMA",
                            f"Part '{obj_name}.{ctrl.part}' has conflicting bend axes '{prev_ax}' and '{ctrl.axis}'",
                            lookup_source_loc(smap, ctrl_path),
                        )
                    )
                else:
                    part_bend_axes[ctrl.part] = ctrl.axis
            allowed_pivots = VALID_ANCHORS if ctrl.type == "bend" else allowed_rotate_pivots
            if ctrl.pivot is not None and ctrl.pivot not in allowed_pivots:
                hint = suggest_near_match(ctrl.pivot, allowed_pivots)
                avail_suffix = (
                    f" (available model anchors: {', '.join(obj_custom_anchor_names)})"
                    if ctrl.type != "bend" and obj_custom_anchor_names
                    else ""
                )
                diags.append(
                    Stage1Diagnostic(
                        "E_UNKNOWN_ANCHOR",
                        f"Unknown pivot anchor '{ctrl.pivot}'{avail_suffix}",
                        lookup_source_loc(smap, f"{ctrl_path}.pivot"),
                        hint=hint,
                    )
                )
            elif ctrl.type == "bend":
                bend_piv = ctrl.pivot or "center"
                if bend_piv not in ("center", "bottom") or (bend_piv == "bottom" and ctrl.axis not in ("x", "y")):
                    diags.append(
                        Stage1Diagnostic(
                            "E_PIVOT_UNSUPPORTED",
                            f"Bend control '{ctrl_name}' does not support pivot '{bend_piv}' with axis '{ctrl.axis}'",
                            lookup_source_loc(smap, f"{ctrl_path}.pivot" if ctrl.pivot is not None else ctrl_path),
                        )
                    )
                else:
                    prev_bend_piv = part_bend_pivots.get(ctrl.part)
                    if prev_bend_piv is not None and prev_bend_piv != bend_piv:
                        diags.append(
                            Stage1Diagnostic(
                                "E_PIVOT_UNSUPPORTED",
                                f"Part '{obj_name}.{ctrl.part}' has conflicting bend pivots '{prev_bend_piv}' and '{bend_piv}'",
                                lookup_source_loc(smap, ctrl_path),
                            )
                        )
                    else:
                        part_bend_pivots[ctrl.part] = bend_piv
            if ctrl.type == "shape":
                target_key = f"{obj_name}.{ctrl.part}"
                if ctrl.part in part_names:
                    target_part_cfg = obj.parts[ctrl.part]
                    if target_part_cfg.asset is None:
                        diags.append(
                            Stage1Diagnostic(
                                "E_SCHEMA",
                                f"Shape control '{ctrl_name}' requires an asset part, not '{ctrl.part}'",
                                lookup_source_loc(smap, f"{ctrl_path}.part"),
                            )
                        )
                    elif target_key in asset_infos:
                        _, t_sidecar = asset_infos[target_key]
                        sk_bounds = parse_sidecar_shape_keys(t_sidecar)
                        sk_name = ctrl.key or ctrl_name
                        if sk_name not in sk_bounds:
                            hint = suggest_near_match(sk_name, sk_bounds.keys())
                            diags.append(
                                Stage1Diagnostic(
                                    "E_UNKNOWN_SHAPE_KEY",
                                    f"Asset part '{target_key}' has no shape key '{sk_name}'",
                                    lookup_source_loc(smap, f"{ctrl_path}.key" if ctrl.key is not None else ctrl_path),
                                    hint=hint,
                                )
                            )
            if ctrl.type == "rotate":
                piv_name = ctrl.pivot or "center"
                prev_piv = part_rotate_pivots.get(ctrl.part)
                if prev_piv is not None and prev_piv != piv_name:
                    diags.append(
                        Stage1Diagnostic(
                            "E_PIVOT_UNSUPPORTED",
                            f"Part '{obj_name}.{ctrl.part}' has conflicting rotate pivots '{prev_piv}' and '{piv_name}'",
                            lookup_source_loc(smap, ctrl_path),
                        )
                    )
                else:
                    part_rotate_pivots[ctrl.part] = piv_name

        for state_name, state_map in obj.states.items():
            for s_ctrl, s_val in state_map.items():
                st_loc = lookup_source_loc(smap, f"objects.{obj_name}.states.{state_name}.{s_ctrl}")
                if s_ctrl not in ctrl_names:
                    hint = suggest_near_match(s_ctrl, ctrl_names)
                    diags.append(
                        Stage1Diagnostic(
                            "E_UNKNOWN_CONTROL",
                            f"{obj_name} has no control '{s_ctrl}'",
                            st_loc,
                            hint=hint,
                        )
                    )
                    continue
                ctrl_def = obj.controls[s_ctrl]
                if ctrl_def.type == "color":
                    if not isinstance(s_val, str):
                        diags.append(
                            Stage1Diagnostic("E_COLOR", f"Color state value must be a string, got {type(s_val).__name__}", st_loc)
                        )
                    else:
                        _check_color(s_val, st_loc, colors, diags)
                else:
                    if isinstance(s_val, bool) or not isinstance(s_val, (int, float)):
                        diags.append(
                            Stage1Diagnostic(
                                "E_SCHEMA",
                                f"Control '{s_ctrl}' of type '{ctrl_def.type}' expects numeric state value",
                                st_loc,
                            )
                        )
                    elif ctrl_def.type == "shape":
                        target_key = f"{obj_name}.{ctrl_def.part}"
                        if target_key in asset_infos:
                            _, t_sidecar = asset_infos[target_key]
                            sk_bounds = parse_sidecar_shape_keys(t_sidecar)
                            sk_name = ctrl_def.key or s_ctrl
                            if sk_name in sk_bounds:
                                lo, hi = sk_bounds[sk_name]
                                if float(s_val) < lo - 1e-9 or float(s_val) > hi + 1e-9:
                                    diags.append(
                                        Stage1Diagnostic(
                                            "E_SHAPE_KEY_RANGE",
                                            f"State '{state_name}' shape key '{sk_name}' value {s_val} outside [{lo}, {hi}]",
                                            st_loc,
                                        )
                                    )

        cyc_part = _detect_cycle(attach_edges)
        if cyc_part is not None:
            diags.append(
                Stage1Diagnostic(
                    "E_ATTACH_CYCLE",
                    f"Cyclic attach_to dependency involving '{obj_name}.{cyc_part}'",
                    obj_loc,
                )
            )

    cyc_obj = _detect_cycle(on_top_edges)
    if cyc_obj is not None:
        diags.append(
            Stage1Diagnostic(
                "E_ATTACH_CYCLE",
                f"Cyclic object attachment dependency involving '{cyc_obj}'",
                lookup_source_loc(smap, f"objects.{cyc_obj}"),
            )
        )

    for act_name, act in model.actions.items():
        param_set = set(act.params)
        if isinstance(act.repeat, str):
            _check_param_refs_in_value(act.repeat, param_set, lookup_source_loc(smap, f"actions.{act_name}.repeat"), diags)
        for s_idx, step in enumerate(act.steps):
            step_path = f"actions.{act_name}.steps[{s_idx}]"
            if step.ease is not None and step.ease not in canonical_easings:
                hint = suggest_near_match(step.ease, canonical_easings.keys())
                diags.append(
                    Stage1Diagnostic(
                        "E_SCHEMA",
                        f"Unknown easing '{step.ease}'. Allowed values: {_format_allowed_values(canonical_easings.keys())}",
                        lookup_source_loc(smap, f"{step_path}.ease"),
                        hint=hint,
                    )
                )
            if step.color is not None:
                _check_color(step.color, lookup_source_loc(smap, f"{step_path}.color"), colors, diags)
            for field_name in ("up", "move", "turn", "turn_x", "turn_y", "scale_by", "rotate_to", "scale_to", "lens"):
                fval = getattr(step, field_name)
                if fval is not None:
                    _check_param_refs_in_value(fval, param_set, lookup_source_loc(smap, f"{step_path}.{field_name}"), diags)

    for idx, entry in enumerate(model.story):
        if isinstance(entry, StoryCutConfig):
            cut_loc = lookup_source_loc(smap, f"story[{idx}].cut")
            if entry.cut not in cam_names:
                hint = suggest_near_match(entry.cut, cam_names)
                diags.append(
                    Stage1Diagnostic(
                        "E_UNKNOWN_OBJECT",
                        f"Unknown camera '{entry.cut}'",
                        cut_loc,
                        hint=hint,
                    )
                )
            continue

        if isinstance(entry, StoryCameraConfig):
            cam_loc = lookup_source_loc(smap, f"story[{idx}].camera")
            if entry.camera not in cam_names:
                hint = suggest_near_match(entry.camera, cam_names)
                diags.append(
                    Stage1Diagnostic(
                        "E_UNKNOWN_OBJECT",
                        f"Unknown camera '{entry.camera}'",
                        cam_loc,
                        hint=hint,
                    )
                )
            act_name, args = parse_do_call(entry.do)
            do_loc = lookup_source_loc(smap, f"story[{idx}].do")
            if act_name in CAMERA_PRESET_ARITY:
                req_args = CAMERA_PRESET_ARITY[act_name]
                if len(args) != req_args:
                    diags.append(
                        Stage1Diagnostic(
                            "E_PARAMS",
                            f"Camera preset '{act_name}' expects {req_args} argument(s), got {len(args)}",
                            do_loc,
                        )
                    )
            elif act_name in model.actions:
                act = model.actions[act_name]
                if len(args) != len(act.params):
                    diags.append(
                        Stage1Diagnostic(
                            "E_PARAMS",
                            f"Action '{act_name}' expects {len(act.params)} arguments, got {len(args)}",
                            do_loc,
                        )
                    )
            else:
                hint = suggest_near_match(act_name, list(CAMERA_PRESET_ARITY.keys()) + list(model.actions.keys()))
                diags.append(
                    Stage1Diagnostic(
                        "E_UNKNOWN_ACTION",
                        f"Unknown camera preset or action '{act_name}'",
                        do_loc,
                        hint=hint,
                    )
                )
            continue

        obj_loc = lookup_source_loc(smap, f"story[{idx}].object")
        obj_exists = entry.object in obj_names
        if not obj_exists:
            hint = suggest_near_match(entry.object, obj_names)
            diags.append(
                Stage1Diagnostic(
                    "E_UNKNOWN_OBJECT",
                    f"Unknown object '{entry.object}'",
                    obj_loc,
                    hint=hint,
                )
            )

        if isinstance(entry, StoryPlayClipConfig):
            if not obj_exists:
                continue
            obj_def = model.objects[entry.object]
            asset_parts = [(pname, pdef) for pname, pdef in obj_def.parts.items() if pdef.asset is not None]
            if entry.part is not None:
                if entry.part not in obj_def.parts:
                    hint = suggest_near_match(entry.part, obj_def.parts.keys())
                    diags.append(
                        Stage1Diagnostic(
                            "E_UNKNOWN_PART",
                            f"{entry.object} has no part '{entry.part}'",
                            lookup_source_loc(smap, f"story[{idx}].part"),
                            hint=hint,
                        )
                    )
                    continue
                chosen_part = obj_def.parts[entry.part]
                if chosen_part.asset is None:
                    diags.append(
                        Stage1Diagnostic(
                            "E_SCHEMA",
                            f"Part '{entry.object}.{entry.part}' has no imported asset to play clip '{entry.play}'",
                            lookup_source_loc(smap, f"story[{idx}].part"),
                        )
                    )
                    continue
                chosen_key = f"{entry.object}.{entry.part}"
            else:
                if len(asset_parts) == 0:
                    diags.append(
                        Stage1Diagnostic(
                            "E_SCHEMA",
                            f"Object '{entry.object}' has no asset part to play clip '{entry.play}'",
                            obj_loc,
                        )
                    )
                    continue
                if len(asset_parts) > 1:
                    diags.append(
                        Stage1Diagnostic(
                            "E_SCHEMA",
                            f"Object '{entry.object}' has multiple asset parts; specify 'part'",
                            obj_loc,
                        )
                    )
                    continue
                chosen_key = f"{entry.object}.{asset_parts[0][0]}"

            if chosen_key in asset_infos:
                _, sidecar = asset_infos[chosen_key]
                clips_list = sidecar.get("clips") or []
                clip_names = [c["name"] for c in clips_list if isinstance(c, dict) and "name" in c]
                if entry.play not in clip_names:
                    hint = suggest_near_match(entry.play, clip_names)
                    diags.append(
                        Stage1Diagnostic(
                            "E_UNKNOWN_CLIP",
                            f"Unknown clip '{entry.play}' on asset part '{chosen_key}'",
                            lookup_source_loc(smap, f"story[{idx}].play"),
                            hint=hint,
                        )
                    )
            continue

        if isinstance(entry, StoryStateConfig):
            if not obj_exists:
                continue
            state_names = set(model.objects[entry.object].states.keys())
            if entry.from_ is not None and entry.from_ not in state_names:
                hint = suggest_near_match(entry.from_, state_names)
                diags.append(
                    Stage1Diagnostic(
                        "E_UNKNOWN_STATE",
                        f"{entry.object} has no state '{entry.from_}'",
                        lookup_source_loc(smap, f"story[{idx}].from"),
                        hint=hint,
                    )
                )
            if entry.to not in state_names:
                hint = suggest_near_match(entry.to, state_names)
                diags.append(
                    Stage1Diagnostic(
                        "E_UNKNOWN_STATE",
                        f"{entry.object} has no state '{entry.to}'",
                        lookup_source_loc(smap, f"story[{idx}].to"),
                        hint=hint,
                    )
                )
            continue

        act_name, args = parse_do_call(entry.do)
        do_loc = lookup_source_loc(smap, f"story[{idx}].do")
        if act_name not in model.actions:
            hint = suggest_near_match(act_name, model.actions.keys())
            diags.append(
                Stage1Diagnostic(
                    "E_UNKNOWN_ACTION",
                    f"Unknown action '{act_name}'",
                    do_loc,
                    hint=hint,
                )
            )
        else:
            act = model.actions[act_name]
            if len(args) != len(act.params):
                diags.append(
                    Stage1Diagnostic(
                        "E_PARAMS",
                        f"Action '{act_name}' expects {len(act.params)} arguments, got {len(args)}",
                        do_loc,
                    )
                )

    if model.scene.floor is not None:
        _check_color(model.scene.floor.color, lookup_source_loc(smap, "scene.floor.color"), colors, diags)
    _check_color(model.scene.background, lookup_source_loc(smap, "scene.background"), colors, diags)
    if model.scene.light not in light_presets:
        hint = suggest_near_match(model.scene.light, light_presets.keys())
        diags.append(
            Stage1Diagnostic(
                "E_UNKNOWN_PRESET",
                f"Unknown light preset '{model.scene.light}'. Allowed values: {_format_allowed_values(light_presets.keys())}",
                lookup_source_loc(smap, "scene.light"),
                hint=hint,
            )
        )

    hdri_asset_id: str | None = None
    sky_cfg = model.scene.sky
    if sky_cfg is not None:
        sky_loc = lookup_source_loc(smap, "scene.sky")
        if isinstance(sky_cfg, str):
            if sky_cfg != "nishita":
                _check_color(sky_cfg, sky_loc, colors, diags)
        elif isinstance(sky_cfg, ColorSkyConfig):
            _check_color(sky_cfg.color, lookup_source_loc(smap, "scene.sky.color"), colors, diags)
        elif isinstance(sky_cfg, HdriSkyConfig):
            try:
                hdri_asset_id = _register_hdri_asset(
                    sky_cfg.asset,
                    root_dir,
                    root_dir,
                    lookup_source_loc(smap, "scene.sky.asset"),
                    used_asset_ids,
                    assets_by_key,
                )
            except Stage1Error as exc:
                diags.extend(exc.items)

    for cname, cam_cfg in cameras_map.items():
        base_cam_path = f"cameras.{cname}" if model.cameras is not None else "camera"
        if isinstance(cam_cfg.look_at, str) and cam_cfg.look_at not in obj_names:
            hint = suggest_near_match(cam_cfg.look_at, obj_names)
            diags.append(
                Stage1Diagnostic(
                    "E_UNKNOWN_OBJECT",
                    f"Camera '{cname}' look_at references unknown object '{cam_cfg.look_at}'",
                    lookup_source_loc(smap, f"{base_cam_path}.look_at"),
                    hint=hint,
                )
            )
        if cam_cfg.dof is not None:
            focus_raw = cam_cfg.dof.focus_on
            focus_loc = lookup_source_loc(smap, f"{base_cam_path}.dof.focus_on")
            dots = focus_raw.split(".")
            if not focus_raw or len(dots) > 3 or any(not IDENT_RE.match(seg) for seg in dots):
                diags.append(
                    Stage1Diagnostic(
                        "E_SCHEMA",
                        f"Camera '{cname}' dof.focus_on must be '<object>', '<object>.<part>', or '<object>.<part>.<anchor>', got '{focus_raw}'",
                        focus_loc,
                    )
                )
            else:
                f_obj = dots[0]
                if f_obj not in obj_names:
                    hint = suggest_near_match(f_obj, obj_names)
                    diags.append(
                        Stage1Diagnostic(
                            "E_UNKNOWN_OBJECT",
                            f"Camera '{cname}' dof.focus_on references unknown object '{f_obj}'",
                            focus_loc,
                            hint=hint,
                        )
                    )
                elif len(dots) >= 2:
                    f_part = dots[1]
                    part_names = set(model.objects[f_obj].parts.keys())
                    if f_part not in part_names:
                        hint = suggest_near_match(f_part, part_names)
                        diags.append(
                            Stage1Diagnostic(
                                "E_UNKNOWN_PART",
                                f"Camera '{cname}' dof.focus_on references unknown part '{f_part}' on '{f_obj}'",
                                focus_loc,
                                hint=hint,
                            )
                        )
                    elif len(dots) == 3:
                        f_anchor = dots[2]
                        std_anchors = ("top", "bottom", "left_edge", "right_edge", "front_edge", "back_edge", "center")
                        custom_anchors = set((object_custom_anchors or {}).get(f_obj, {}).keys())
                        all_anchors = set(std_anchors) | custom_anchors
                        if f_anchor not in all_anchors:
                            hint = suggest_near_match(f_anchor, sorted(all_anchors))
                            diags.append(
                                Stage1Diagnostic(
                                    "E_UNKNOWN_ANCHOR",
                                    f"Camera '{cname}' dof.focus_on references unknown anchor '{f_anchor}' on '{f_obj}.{f_part}'",
                                    focus_loc,
                                    hint=hint,
                                )
                            )

    audio_entries: list[dict[str, Any]] = []
    for a_idx, aud in enumerate(model.audio):
        a_loc = lookup_source_loc(smap, f"audio[{a_idx}].asset")
        try:
            aid = _register_binary_asset(
                aud.asset,
                root_dir,
                root_dir,
                a_loc,
                SUPPORTED_AUDIO_EXTS,
                "audio",
                used_asset_ids,
                assets_by_key,
            )
        except Stage1Error as exc:
            diags.extend(exc.items)
            continue
        at_s = float(LENGTH_S_RE.match(aud.at).group(1))  # type: ignore[union-attr]
        if at_s < 0.0 or at_s > vid_len_s:
            diags.append(
                Stage1Diagnostic(
                    "E_TIME_RANGE",
                    f"audio[{a_idx}].at '{aud.at}' outside [0, {vid_len_s}s]",
                    lookup_source_loc(smap, f"audio[{a_idx}].at"),
                )
            )
            continue
        audio_entries.append(
            {
                "asset_id": aid,
                "start_frame": round_half_up(at_s * model.video.fps),
                "volume": float(aud.volume),
            }
        )

    if diags:
        raise Stage1Error(diags)

    return ResolvedConfig(
        model=model,
        source_map=smap,
        entry_name=parsed.entry_name,
        sha256=parsed.sha256,
        assets=list(assets_by_key.values()),
        easings_canonical=canonical_easings,
        cameras=cameras_map,
        uses_camera_nodes=uses_camera_nodes,
        asset_infos=asset_infos,
        font_asset_ids=font_asset_ids,
        decal_asset_ids=decal_asset_ids,
        audio_entries=audio_entries,
        hdri_asset_id=hdri_asset_id,
    )
