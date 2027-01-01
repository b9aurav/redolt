from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

from engine_geometry import (
    KERNEL_VERSION,
    Bounds,
    GeometryError,
    build_mesh,
    compute_bounds,
    estimate_triangles,
    verify_mesh,
)

from .expr import ExprError, eval_int_expr, eval_number_expr, resolve_typed_value

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_SEMVER_RE = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
_RESERVED_MODEL_KEYS = {"controls", "states"}
_ALLOWED_MODEL_KEYS = {"model", "model_version", "params", "anchors", "parts", "crease_deg", "cut"}
_FORBIDDEN_USE_KEYS = {"size", "scale"}
_FORBIDDEN_PART_KEYS = {"bevel", "smooth"}
_SUPPORTED_KERNEL_OPS = {"rounded_box", "cylinder", "cone", "revolve", "extrude", "tube", "loft", "sdf"}
_DECAL_FACINGS = ("+z", "-z", "+x", "-x", "+y", "-y")
_DECAL_LIFT_M = 0.00005
_VALID_ORIENTS = ("+x", "-x", "+y", "-y", "+z", "-z")
_VALID_ROLLS = (0, 90, 180, 270)


class ModelError(ValueError):
    """Structured Stage 1 error for model files and mesh_recipe compilation."""

    def __init__(
        self,
        code: str,
        message: str,
        src: dict[str, Any] | None = None,
        hint: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.src = src
        self.hint = hint

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.src is not None:
            d["src"] = self.src
        if self.hint is not None:
            d["hint"] = self.hint
        return d


@dataclass(frozen=True)
class CompiledRecipePart:
    part_name: str
    elevation: float
    offset: tuple[float, float]
    material: Any
    geometry: dict[str, Any]
    triangles: int


@dataclass(frozen=True)
class CompiledModelInstance:
    object_name: str
    model_name: str
    model_version: str
    anchors: dict[str, list[float]]
    parts: tuple[CompiledRecipePart, ...]
    total_triangles: int


def _clean_float(v: float, decimals: int = 6) -> float:
    r = round(float(v), decimals)
    return 0.0 if r == 0.0 else r


def _round_canonical(obj: Any) -> Any:
    if isinstance(obj, bool) or obj is None or isinstance(obj, (int, str)):
        return obj
    if isinstance(obj, float):
        return _clean_float(obj, 6)
    if isinstance(obj, (list, tuple)):
        return [_round_canonical(x) for x in obj]
    if isinstance(obj, dict):
        return {str(k): _round_canonical(v) for k, v in obj.items()}
    return obj


def compute_recipe_hash(op: str, args: dict[str, Any], modifiers: dict[str, Any]) -> str:
    payload = _round_canonical(
        {
            "op": op,
            "args": args,
            "modifiers": modifiers,
            "kernel_version": KERNEL_VERSION,
        }
    )
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def load_model_limits() -> dict[str, int]:
    data_file = resources.files("engine_core").joinpath("data", "model_limits.json")
    return json.loads(data_file.read_text(encoding="utf-8"))


def _check_sandbox(path: Path, project_root: Path) -> Path:
    root_resolved = project_root.resolve()
    raw_str = str(path)
    if "://" in raw_str:
        raise ModelError("E_PATH_ESCAPE", f"URLs are not allowed: {raw_str}")
    candidate = path if path.is_absolute() else (project_root / path)
    resolved = candidate.resolve()
    try:
        resolved.relative_to(root_resolved)
    except ValueError as exc:
        raise ModelError(
            "E_PATH_ESCAPE",
            f"path '{path}' resolves outside project root '{root_resolved}'",
        ) from exc
    return resolved


def _collect_yaml_line_map(node: Any, prefix: str, out: dict[str, tuple[int, int]]) -> None:
    if isinstance(node, dict):
        lc = getattr(node, "lc", None)
        for key, val in node.items():
            kstr = str(key)
            path = f"{prefix}.{kstr}" if prefix else kstr
            if lc is not None:
                pair = lc.key(key)
                if pair is not None:
                    out[path] = (max(1, int(pair[0]) + 1), max(1, int(pair[1]) + 1))
            _collect_yaml_line_map(val, path, out)


def _extract_plain_with_lines(node: Any) -> Any:
    if isinstance(node, dict):
        return {k: _extract_plain_with_lines(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_extract_plain_with_lines(v) for v in node]
    return node


def _infer_model_src_from_message(
    message: str,
    source_label: str,
    line_map: dict[str, tuple[int, int]],
) -> dict[str, Any]:
    for kind in ("part", "param", "anchor", "cut"):
        m = re.search(rf"\b{kind}\s+'([a-zA-Z0-9_]+)'", message)
        if m:
            ident = m.group(1)
            candidate_key = f"{kind}s.{ident}" if kind != "cut" else f"parts.{ident}"
            if candidate_key in line_map:
                ln, col = line_map[candidate_key]
                return {"file": source_label, "line": ln, "column": col, "yaml_path": candidate_key}
    for top_key in ("parts", "params", "anchors", "model", "model_version", "cut", "crease_deg", "import"):
        if f"'{top_key}'" in message and top_key in line_map:
            ln, col = line_map[top_key]
            return {"file": source_label, "line": ln, "column": col, "yaml_path": top_key}
    return {"file": source_label, "line": 1, "column": 1, "yaml_path": "<model>"}


_MODEL_LINE_MAPS: dict[tuple[str, str], dict[str, tuple[int, int]]] = {}
_MODEL_SOURCE_FILES: dict[tuple[str, str], str] = {}


def _load_yaml_or_json(
    file_path: Path,
    *,
    source_label: str | None = None,
) -> tuple[dict[str, Any], dict[str, tuple[int, int]]]:
    label = source_label or file_path.name
    raw = file_path.read_text(encoding="utf-8")
    line_map: dict[str, tuple[int, int]] = {"<root>": (1, 1)}
    if file_path.suffix.lower() == ".json":
        def _no_dups(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
            out: dict[str, Any] = {}
            for k, v in pairs:
                if k in out:
                    raise ModelError(
                        "E_SCHEMA",
                        f"duplicate key '{k}' in {file_path.name}",
                        src={"file": label, "line": 1, "column": 1, "yaml_path": k},
                    )
                out[k] = v
            return out
        try:
            data = json.loads(raw, object_pairs_hook=_no_dups)
        except ModelError:
            raise
        except json.JSONDecodeError as exc:
            raise ModelError(
                "E_SCHEMA",
                f"invalid JSON in {file_path.name}: {exc}",
                src={"file": label, "line": max(1, int(exc.lineno)), "column": max(1, int(exc.colno)), "yaml_path": "<model>"},
            ) from exc
    else:
        try:
            from ruamel.yaml import YAML
            from ruamel.yaml.constructor import DuplicateKeyError
            from ruamel.yaml.error import YAMLError
        except ImportError as exc:
            raise RuntimeError("ruamel.yaml is required to load .model.yaml files") from exc
        yaml = YAML(typ="rt")
        yaml.allow_duplicate_keys = False
        try:
            loaded = yaml.load(raw)
        except DuplicateKeyError as exc:
            mark = getattr(exc, "problem_mark", None)
            ln = max(1, int(mark.line) + 1) if mark else 1
            col = max(1, int(mark.column) + 1) if mark else 1
            raise ModelError(
                "E_SCHEMA",
                f"duplicate mapping key in {file_path.name}: {exc}",
                src={"file": label, "line": ln, "column": col, "yaml_path": "<model>"},
            ) from exc
        except YAMLError as exc:
            mark = getattr(exc, "problem_mark", None)
            ln = max(1, int(mark.line) + 1) if mark else 1
            col = max(1, int(mark.column) + 1) if mark else 1
            raise ModelError(
                "E_SCHEMA",
                f"invalid YAML in {file_path.name}: {exc}",
                src={"file": label, "line": ln, "column": col, "yaml_path": "<model>"},
            ) from exc
        if isinstance(loaded, dict):
            _collect_yaml_line_map(loaded, "", line_map)
        data = _extract_plain_with_lines(loaded)

    if not isinstance(data, dict):
        raise ModelError(
            "E_SCHEMA",
            f"model file '{file_path.name}' must be a mapping",
            src={"file": label, "line": 1, "column": 1, "yaml_path": "<model>"},
        )
    return data, line_map


def load_model_file(path: Path | str, project_root: Path | None = None) -> dict[str, Any]:
    """Load and structurally validate a <name>.model.yaml file."""
    p = Path(path)
    source_label = p.name
    if project_root is not None:
        if p.is_absolute():
            raise ModelError("E_PATH_ESCAPE", f"absolute model path is not allowed: {p}")
        p = _check_sandbox(p, project_root)
        source_label = str(p.relative_to(project_root.resolve())).replace("\\", "/")
    if not p.exists() or not p.is_file():
        raise ModelError("E_MODEL_NOT_FOUND", f"model file not found: {p}")

    limits = load_model_limits()
    if p.stat().st_size > limits["model_file_max_bytes"]:
        raise ModelError(
            "E_LIMIT",
            f"model file '{p.name}' exceeds {limits['model_file_max_bytes']} byte limit",
            src={"file": source_label, "line": 1, "column": 1, "yaml_path": "<model>"},
        )

    data, line_map = _load_yaml_or_json(p, source_label=source_label)
    try:
        validate_model_spec(data, source_name=source_label)
    except ModelError as exc:
        if exc.src is None:
            exc.src = _infer_model_src_from_message(exc.message, source_label, line_map)
        raise

    mname = str(data.get("model") or "")
    mver = str(data.get("model_version") or "")
    if mname:
        _MODEL_LINE_MAPS[(mname, mver)] = line_map
        _MODEL_SOURCE_FILES[(mname, mver)] = source_label
    return data


def resolve_model_name(
    name: str,
    project_root: Path,
    imported_models: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Resolve a model name per Section 28.5: builtin:*, then imports, then models/<name>.model.yaml."""
    if name.startswith("builtin:"):
        bname = name[len("builtin:") :]
        if not _NAME_RE.match(bname):
            raise ModelError("E_MODEL_NOT_FOUND", f"invalid built-in model name '{name}'")
        pkg_dir = resources.files("engine_core").joinpath("builtin_models")
        candidate = pkg_dir.joinpath(f"{bname}.model.yaml")
        if not candidate.is_file():
            raise ModelError("E_MODEL_NOT_FOUND", f"built-in model '{name}' not found")
        with resources.as_file(candidate) as real_path:
            return load_model_file(real_path, project_root=None)

    if "/" in name or "\\" in name or ".." in name or ":" in name:
        raise ModelError("E_PATH_ESCAPE", f"model name '{name}' contains disallowed path characters")
    if not _NAME_RE.match(name):
        raise ModelError("E_SCHEMA", f"invalid model name '{name}'")

    if imported_models and name in imported_models:
        return imported_models[name]

    rel = Path("models") / f"{name}.model.yaml"
    resolved = _check_sandbox(rel, project_root)
    if not resolved.exists():
        raise ModelError("E_MODEL_NOT_FOUND", f"model '{name}' not found in imports or models/")
    return load_model_file(rel, project_root=project_root)


def _parse_cut_entry(raw_cut: Any, parts: dict[str, Any], owner_label: str) -> tuple[str, list[str]]:
    if not isinstance(raw_cut, dict) or set(raw_cut.keys()) != {"from", "with"}:
        raise ModelError(
            "E_SCHEMA",
            f"{owner_label} 'cut' must be a mapping with keys 'from' and 'with'",
        )
    src_part = raw_cut.get("from")
    if not isinstance(src_part, str) or not _NAME_RE.match(src_part):
        raise ModelError("E_SCHEMA", f"{owner_label} cut 'from' must be a valid part name")
    if src_part not in parts:
        raise ModelError("E_UNKNOWN_PART", f"{owner_label} cut references unknown source part '{src_part}'")

    with_raw = raw_cut.get("with")
    if not isinstance(with_raw, list) or len(with_raw) == 0:
        raise ModelError("E_SCHEMA", f"{owner_label} cut 'with' must be a non-empty list of part names")
    cutters: list[str] = []
    seen_cutters: set[str] = set()
    for cpart in with_raw:
        if not isinstance(cpart, str) or not _NAME_RE.match(cpart):
            raise ModelError("E_SCHEMA", f"{owner_label} cut 'with' entry must be a valid part name")
        if cpart not in parts:
            raise ModelError("E_UNKNOWN_PART", f"{owner_label} cut references unknown cutter part '{cpart}'")
        if cpart == src_part:
            raise ModelError("E_SCHEMA", f"{owner_label} cut cannot subtract '{src_part}' from itself")
        if cpart in seen_cutters:
            raise ModelError("E_SCHEMA", f"{owner_label} cut lists duplicate cutter '{cpart}'")
        seen_cutters.add(cpart)
        cutters.append(cpart)

    for operand_name in [src_part, *cutters]:
        op_spec = parts[operand_name]
        if "cut" in op_spec:
            raise ModelError("E_SCHEMA", f"{owner_label} cut operand '{operand_name}' cannot itself be a cut part")
        if op_spec.get("op") == "decal":
            raise ModelError("E_SCHEMA", f"{owner_label} cut operand '{operand_name}' cannot be a decal")
    return src_part, cutters


def validate_model_spec(spec: dict[str, Any], source_name: str = "<model>") -> None:
    """Validate model top-level keys, params definitions, anchors, and parts structure."""
    if "import" in spec:
        raise ModelError("E_NOT_IMPLEMENTED", f"nested imports in model '{source_name}' are not implemented in v1")
    for rk in _RESERVED_MODEL_KEYS:
        if rk in spec:
            raise ModelError("E_RESERVED_KEY", f"key '{rk}' is reserved inside model files")
    unknown_top = set(spec.keys()) - _ALLOWED_MODEL_KEYS
    if unknown_top:
        raise ModelError("E_SCHEMA", f"unknown top-level key(s) in model: {sorted(unknown_top)}")

    model_name = spec.get("model")
    if not isinstance(model_name, str) or not _NAME_RE.match(model_name):
        raise ModelError("E_SCHEMA", f"invalid or missing 'model' name in {source_name}")

    version = spec.get("model_version")
    if not isinstance(version, str) or not _SEMVER_RE.match(version):
        raise ModelError("E_SCHEMA", f"invalid or missing semver 'model_version' in {source_name}")

    if "crease_deg" in spec:
        cd = spec["crease_deg"]
        if isinstance(cd, bool) or not isinstance(cd, (int, float)) or not (0.0 <= float(cd) <= 180.0):
            raise ModelError("E_SCHEMA", "model 'crease_deg' must be a number between 0 and 180")

    params = spec.get("params", {})
    if not isinstance(params, dict):
        raise ModelError("E_SCHEMA", "'params' must be a mapping")
    for pname, pdef in params.items():
        if not isinstance(pname, str) or not _NAME_RE.match(pname):
            raise ModelError("E_SCHEMA", f"invalid param name '{pname}'")
        if not isinstance(pdef, dict) or "type" not in pdef or "default" not in pdef:
            raise ModelError("E_MODEL_PARAM", f"param '{pname}' must define 'type' and 'default'")
        ptype = pdef["type"]
        if ptype not in ("number", "integer", "bool", "color", "enum"):
            raise ModelError("E_MODEL_PARAM", f"param '{pname}' has unsupported type '{ptype}'")
        _validate_param_value(pname, pdef["default"], pdef)

    anchors = spec.get("anchors", {})
    if not isinstance(anchors, dict):
        raise ModelError("E_SCHEMA", "'anchors' must be a mapping")
    for aname, coords in anchors.items():
        if not isinstance(aname, str) or not _NAME_RE.match(aname):
            raise ModelError("E_UNKNOWN_ANCHOR", f"invalid anchor name '{aname}'")
        if not isinstance(coords, list) or len(coords) != 3:
            raise ModelError("E_SCHEMA", f"anchor '{aname}' must be a 3-element list [x, y, z]")

    parts = spec.get("parts")
    if not isinstance(parts, dict) or len(parts) == 0:
        raise ModelError("E_SCHEMA", "model 'parts' must be a non-empty mapping")

    limits = load_model_limits()
    if len(parts) > limits["parts_per_model_max"]:
        raise ModelError(
            "E_LIMIT",
            f"model has {len(parts)} parts, exceeding limit of {limits['parts_per_model_max']}",
        )

    cut_sources: set[str] = set()
    cut_targets: set[str] = set()
    cut_cutters: set[str] = set()
    for part_name, pspec in parts.items():
        if not isinstance(part_name, str) or not _NAME_RE.match(part_name):
            raise ModelError("E_SCHEMA", f"invalid part name '{part_name}'")
        if not isinstance(pspec, dict) or ("op" not in pspec and "cut" not in pspec):
            raise ModelError("E_SCHEMA", f"part '{part_name}' must be a mapping with an 'op' or 'cut' key")
        if "op" in pspec and "cut" in pspec:
            raise ModelError("E_SCHEMA", f"part '{part_name}' cannot specify both 'op' and 'cut'")
        for fk in _FORBIDDEN_PART_KEYS:
            if fk in pspec:
                raise ModelError("E_SCHEMA", f"recipe part '{part_name}' cannot set '{fk}'")
        if "cut" in pspec:
            allowed_cut_keys = {"cut", "material", "elevation", "offset", "crease_deg"}
            bad_keys = set(pspec.keys()) - allowed_cut_keys
            if bad_keys:
                raise ModelError("E_SCHEMA", f"cut part '{part_name}' has unsupported keys: {sorted(bad_keys)}")
            src_part, cutters = _parse_cut_entry(pspec["cut"], parts, f"part '{part_name}'")
            if src_part in cut_sources:
                raise ModelError("E_SCHEMA", f"part '{src_part}' cannot be cut more than once")
            cut_sources.add(src_part)
            cut_targets.add(part_name)
            cut_cutters.update(cutters)

    if "cut" in spec:
        raw_top_cuts = spec["cut"]
        top_cut_list = raw_top_cuts if isinstance(raw_top_cuts, list) else [raw_top_cuts]
        if len(top_cut_list) == 0:
            raise ModelError("E_SCHEMA", "top-level 'cut' list cannot be empty")
        for idx, raw_cut in enumerate(top_cut_list):
            src_part, cutters = _parse_cut_entry(raw_cut, parts, f"cut[{idx}]")
            if src_part in cut_sources:
                raise ModelError("E_SCHEMA", f"part '{src_part}' cannot be cut more than once")
            cut_sources.add(src_part)
            cut_targets.add(src_part)
            cut_cutters.update(cutters)

    if cut_targets & cut_cutters:
        overlap = sorted(cut_targets & cut_cutters)
        raise ModelError("E_SCHEMA", f"part(s) {overlap} cannot be both a cut target and a cutter")


def _validate_param_value(pname: str, val: Any, pdef: dict[str, Any]) -> Any:
    ptype = pdef["type"]
    if ptype == "number":
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            raise ModelError("E_MODEL_PARAM", f"param '{pname}' expects number, got {val!r}")
        fval = float(val)
        if "min" in pdef and fval < float(pdef["min"]):
            raise ModelError("E_MODEL_PARAM", f"param '{pname}' value {fval} < min {pdef['min']}")
        if "max" in pdef and fval > float(pdef["max"]):
            raise ModelError("E_MODEL_PARAM", f"param '{pname}' value {fval} > max {pdef['max']}")
        return fval
    if ptype == "integer":
        if isinstance(val, bool) or not isinstance(val, int):
            raise ModelError("E_MODEL_PARAM", f"param '{pname}' expects integer, got {val!r}")
        if "min" in pdef and val < int(pdef["min"]):
            raise ModelError("E_MODEL_PARAM", f"param '{pname}' value {val} < min {pdef['min']}")
        if "max" in pdef and val > int(pdef["max"]):
            raise ModelError("E_MODEL_PARAM", f"param '{pname}' value {val} > max {pdef['max']}")
        return int(val)
    if ptype == "bool":
        if not isinstance(val, bool):
            raise ModelError("E_MODEL_PARAM", f"param '{pname}' expects bool, got {val!r}")
        return val
    if ptype == "color":
        if not isinstance(val, str) or not val.strip():
            raise ModelError("E_MODEL_PARAM", f"param '{pname}' expects color string, got {val!r}")
        return val
    if ptype == "enum":
        allowed = pdef.get("values")
        if not isinstance(allowed, list) or not allowed:
            raise ModelError("E_MODEL_PARAM", f"enum param '{pname}' requires non-empty 'values'")
        if val not in allowed:
            raise ModelError("E_MODEL_PARAM", f"param '{pname}' value {val!r} not in {allowed}")
        return val
    raise ModelError("E_MODEL_PARAM", f"unsupported param type '{ptype}'")


def validate_and_merge_params(
    spec: dict[str, Any],
    overrides: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Return (resolved_values, param_types) after validating overrides against model params."""
    pdefs = spec.get("params", {})
    overrides = overrides or {}
    for k in overrides:
        if k not in pdefs:
            allowed_keys = ", ".join(pdefs.keys())
            mname = spec.get("model", "model")
            hint = (
                f"Allowed params for {mname}: {allowed_keys}."
                if allowed_keys
                else f"Model '{mname}' defines no params."
            )
            raise ModelError("E_MODEL_PARAM", f"unknown model param '{k}'", hint=hint)

    resolved: dict[str, Any] = {}
    ptypes: dict[str, str] = {}
    for pname, pdef in pdefs.items():
        raw = overrides[pname] if pname in overrides else pdef["default"]
        resolved[pname] = _validate_param_value(pname, raw, pdef)
        ptypes[pname] = pdef["type"]
    return resolved, ptypes


def _resolve_material(raw_mat: Any, params: dict[str, Any], ptypes: dict[str, str]) -> Any:
    if raw_mat is None:
        return None
    if isinstance(raw_mat, str):
        return resolve_typed_value(raw_mat, "enum", params, ptypes)
    if isinstance(raw_mat, dict):
        out: dict[str, Any] = {}
        for k, v in raw_mat.items():
            if k == "color":
                out[k] = resolve_typed_value(v, "color", params, ptypes)
            elif k in (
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
                out[k] = _clean_float(eval_number_expr(v, params))
            elif k in ("roughness_variation", "bump") and isinstance(v, dict):
                sub: dict[str, Any] = {}
                for sk, sv in v.items():
                    if sk == "seed":
                        sub[sk] = eval_int_expr(sv, params)
                    elif sk in ("amount", "strength", "scale"):
                        sub[sk] = _clean_float(eval_number_expr(sv, params))
                    else:
                        sub[sk] = sv
                out[k] = sub
            elif k == "emission" and isinstance(v, dict):
                em: dict[str, Any] = {}
                if "color" in v:
                    em["color"] = resolve_typed_value(v["color"], "color", params, ptypes)
                if "strength" in v:
                    em["strength"] = _clean_float(eval_number_expr(v["strength"], params))
                out[k] = em
            else:
                out[k] = v
        return out
    raise ModelError("E_SCHEMA", "material must be a preset name or mapping")


def _eval_2d_points(raw_pts: Any, params: dict[str, Any], max_points: int, label: str) -> list[list[float]]:
    if not isinstance(raw_pts, list):
        raise ModelError("E_SCHEMA", f"{label} must be a list of [a, b] pairs")
    if len(raw_pts) > max_points:
        raise ModelError("E_LIMIT", f"{label} has {len(raw_pts)} points, exceeding limit {max_points}")
    out: list[list[float]] = []
    for idx, pt in enumerate(raw_pts):
        if not isinstance(pt, list) or len(pt) != 2:
            raise ModelError("E_SCHEMA", f"{label}[{idx}] must be a 2-element list")
        out.append([_clean_float(eval_number_expr(pt[0], params)), _clean_float(eval_number_expr(pt[1], params))])
    return out


def _eval_3d_points(raw_pts: Any, params: dict[str, Any], max_points: int, label: str) -> list[list[float]]:
    if not isinstance(raw_pts, list):
        raise ModelError("E_PATH", f"{label} must be a list of [x, y, z] points")
    if len(raw_pts) > max_points:
        raise ModelError("E_LIMIT", f"{label} has {len(raw_pts)} points, exceeding limit {max_points}")
    out: list[list[float]] = []
    for idx, pt in enumerate(raw_pts):
        if not isinstance(pt, list) or len(pt) != 3:
            raise ModelError("E_SCHEMA", f"{label}[{idx}] must be a 3-element list [x, y, z]")
        out.append(
            [
                _clean_float(eval_number_expr(pt[0], params)),
                _clean_float(eval_number_expr(pt[1], params)),
                _clean_float(eval_number_expr(pt[2], params)),
            ]
        )
    return out


def _eval_cap_bevel(pspec: dict[str, Any], params: dict[str, Any], limits: dict[str, int]) -> dict[str, Any] | None:
    cb = pspec.get("cap_bevel")
    if cb is None:
        return None
    if not isinstance(cb, dict) or "width" not in cb:
        raise ModelError("E_SCHEMA", "cap_bevel requires {width, segments?}")
    cb_seg = eval_int_expr(cb.get("segments", 1), params)
    if not (limits["fillet_segments_min"] <= cb_seg <= limits["fillet_segments_max"]):
        raise ModelError("E_LIMIT", f"cap_bevel.segments {cb_seg} out of limits")
    return {
        "width": _clean_float(eval_number_expr(cb["width"], params)),
        "segments": cb_seg,
    }


def _eval_sdf_shape(raw: Any, params: dict[str, Any], ptypes: dict[str, str], label: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ModelError("E_SDF", f"{label} must be a mapping")
    raw_type = raw.get("type")
    if not isinstance(raw_type, str):
        raise ModelError("E_SDF", f"{label}.type must be a string")
    stype = resolve_typed_value(raw_type, "enum", params, ptypes)
    out: dict[str, Any] = {"type": stype}

    if "op" in raw and raw["op"] is not None:
        out["op"] = resolve_typed_value(str(raw["op"]), "enum", params, ptypes)
    if "pos" in raw and raw["pos"] is not None:
        rp = raw["pos"]
        if not isinstance(rp, list) or len(rp) != 3:
            raise ModelError("E_SDF", f"{label}.pos must be [x, y, z]")
        out["pos"] = [_clean_float(eval_number_expr(v, params)) for v in rp]
    if "rotate_deg" in raw and raw["rotate_deg"] is not None:
        rr = raw["rotate_deg"]
        if not isinstance(rr, list) or len(rr) != 3:
            raise ModelError("E_SDF", f"{label}.rotate_deg must be [rx, ry, rz]")
        out["rotate_deg"] = [_clean_float(eval_number_expr(v, params)) for v in rr]
    if "radius" in raw and raw["radius"] is not None:
        out["radius"] = _clean_float(eval_number_expr(raw["radius"], params))
    if "radii" in raw and raw["radii"] is not None:
        rr = raw["radii"]
        if not isinstance(rr, list) or len(rr) != 3:
            raise ModelError("E_SDF", f"{label}.radii must be [rx, ry, rz]")
        out["radii"] = [_clean_float(eval_number_expr(v, params)) for v in rr]
    if "size" in raw and raw["size"] is not None:
        rs = raw["size"]
        if not isinstance(rs, list) or len(rs) != 3:
            raise ModelError("E_SDF", f"{label}.size must be [sx, sy, sz]")
        out["size"] = [_clean_float(eval_number_expr(v, params)) for v in rs]
    if "height" in raw and raw["height"] is not None:
        out["height"] = _clean_float(eval_number_expr(raw["height"], params))
    for end_k in ("a", "b"):
        if end_k in raw and raw[end_k] is not None:
            re_pt = raw[end_k]
            if not isinstance(re_pt, list) or len(re_pt) != 3:
                raise ModelError("E_SDF", f"{label}.{end_k} must be [x, y, z]")
            out[end_k] = [_clean_float(eval_number_expr(v, params)) for v in re_pt]
    return out


def _eval_part_args(
    op: str,
    pspec: dict[str, Any],
    params: dict[str, Any],
    ptypes: dict[str, str],
    model_crease: float,
    limits: dict[str, int],
) -> dict[str, Any]:
    crease_deg = float(pspec.get("crease_deg", model_crease))
    if not (0.0 <= crease_deg <= 180.0):
        raise ModelError("E_SCHEMA", "part 'crease_deg' must be between 0 and 180")

    if op == "rounded_box":
        raw_size = pspec.get("size")
        if not isinstance(raw_size, list) or len(raw_size) != 3:
            raise ModelError("E_SCHEMA", "rounded_box requires 'size: [x, y, z]'")
        size = [_clean_float(eval_number_expr(x, params)) for x in raw_size]
        radius = _clean_float(eval_number_expr(pspec.get("radius", 0.0), params))
        fseg = eval_int_expr(pspec.get("fillet_segments", 6), params)
        if not (limits["fillet_segments_min"] <= fseg <= limits["fillet_segments_max"]):
            raise ModelError("E_LIMIT", f"fillet_segments {fseg} outside [{limits['fillet_segments_min']}, {limits['fillet_segments_max']}]")
        return {
            "size": size,
            "radius": radius,
            "fillet_segments": fseg,
            "crease_deg": _clean_float(crease_deg),
        }

    if op == "cylinder":
        radius = _clean_float(eval_number_expr(pspec["radius"], params))
        height = _clean_float(eval_number_expr(pspec["height"], params))
        segs = eval_int_expr(pspec.get("segments", 32), params)
        if not (limits["segments_min"] <= segs <= limits["segments_max"]):
            raise ModelError("E_LIMIT", f"segments {segs} outside [{limits['segments_min']}, {limits['segments_max']}]")
        args: dict[str, Any] = {
            "radius": radius,
            "height": height,
            "segments": segs,
            "crease_deg": _clean_float(crease_deg),
        }
        cap_bevel = _eval_cap_bevel(pspec, params, limits)
        if cap_bevel is not None:
            args["cap_bevel"] = cap_bevel
        return args

    if op == "cone":
        radius = _clean_float(eval_number_expr(pspec["radius"], params))
        top_radius = _clean_float(eval_number_expr(pspec.get("top_radius", 0.0), params))
        height = _clean_float(eval_number_expr(pspec["height"], params))
        segs = eval_int_expr(pspec.get("segments", 32), params)
        if not (limits["segments_min"] <= segs <= limits["segments_max"]):
            raise ModelError("E_LIMIT", f"segments {segs} outside [{limits['segments_min']}, {limits['segments_max']}]")
        args = {
            "radius": radius,
            "top_radius": top_radius,
            "height": height,
            "segments": segs,
            "crease_deg": _clean_float(crease_deg),
        }
        cap_bevel = _eval_cap_bevel(pspec, params, limits)
        if cap_bevel is not None:
            args["cap_bevel"] = cap_bevel
        return args

    if op == "revolve":
        profile = _eval_2d_points(pspec["profile"], params, limits["profile_points_max"], "revolve.profile")
        segs = eval_int_expr(pspec.get("segments", 32), params)
        if not (limits["segments_min"] <= segs <= limits["segments_max"]):
            raise ModelError("E_LIMIT", f"segments {segs} outside [{limits['segments_min']}, {limits['segments_max']}]")
        fillet = _clean_float(eval_number_expr(pspec.get("fillet", 0.0), params))
        fseg = eval_int_expr(pspec.get("fillet_segments", 6), params)
        if not (limits["fillet_segments_min"] <= fseg <= limits["fillet_segments_max"]):
            raise ModelError("E_LIMIT", f"fillet_segments {fseg} outside [{limits['fillet_segments_min']}, {limits['fillet_segments_max']}]")
        return {
            "profile": profile,
            "segments": segs,
            "fillet": fillet,
            "fillet_segments": fseg,
            "crease_deg": _clean_float(crease_deg),
        }

    if op == "extrude":
        profile = _eval_2d_points(pspec["profile"], params, limits["profile_points_max"], "extrude.profile")
        depth = _clean_float(eval_number_expr(pspec["depth"], params))
        fillet = _clean_float(eval_number_expr(pspec.get("fillet", 0.0), params))
        fseg = eval_int_expr(pspec.get("fillet_segments", 6), params)
        if not (limits["fillet_segments_min"] <= fseg <= limits["fillet_segments_max"]):
            raise ModelError("E_LIMIT", f"fillet_segments {fseg} outside [{limits['fillet_segments_min']}, {limits['fillet_segments_max']}]")
        raw_holes = pspec.get("holes")
        holes: list[list[list[float]]] | None = None
        if raw_holes is not None:
            if not isinstance(raw_holes, list):
                raise ModelError("E_SCHEMA", "extrude.holes must be a list of polygons")
            if len(raw_holes) > limits["holes_max"]:
                raise ModelError("E_LIMIT", f"extrude has {len(raw_holes)} holes, exceeding limit {limits['holes_max']}")
            holes = [
                _eval_2d_points(h, params, limits["hole_points_max"], f"extrude.holes[{i}]")
                for i, h in enumerate(raw_holes)
            ]
        args = {
            "profile": profile,
            "depth": depth,
            "fillet": fillet,
            "fillet_segments": fseg,
            "crease_deg": _clean_float(crease_deg),
        }
        if holes is not None:
            args["holes"] = holes
        cap_bevel = _eval_cap_bevel(pspec, params, limits)
        if cap_bevel is not None:
            args["cap_bevel"] = cap_bevel
        raw_pockets = pspec.get("pockets")
        if raw_pockets is not None:
            if not isinstance(raw_pockets, list):
                raise ModelError("E_SCHEMA", "extrude.pockets must be a list")
            max_pockets = limits.get("pockets_per_extrude_max", 64)
            if len(raw_pockets) > max_pockets:
                raise ModelError("E_LIMIT", f"extrude has {len(raw_pockets)} pockets, exceeding limit {max_pockets}")
            pockets_out: list[dict[str, Any]] = []
            for idx, p_raw in enumerate(raw_pockets):
                if not isinstance(p_raw, dict) or "profile" not in p_raw or "depth" not in p_raw:
                    raise ModelError("E_SCHEMA", f"extrude.pockets[{idx}] requires 'profile' and 'depth'")
                p_profile = _eval_2d_points(
                    p_raw["profile"], params, limits["profile_points_max"], f"extrude.pockets[{idx}].profile"
                )
                p_depth = _clean_float(eval_number_expr(p_raw["depth"], params))
                p_fillet = _clean_float(eval_number_expr(p_raw.get("fillet", 0.0), params))
                p_fseg = eval_int_expr(p_raw.get("fillet_segments", 6), params)
                if not (limits["fillet_segments_min"] <= p_fseg <= limits["fillet_segments_max"]):
                    raise ModelError("E_LIMIT", f"pocket fillet_segments {p_fseg} out of limits")
                p_side_raw = p_raw.get("side", "top")
                if not isinstance(p_side_raw, str):
                    raise ModelError("E_POCKET", f"pocket[{idx}] side must be 'top' or 'bottom'")
                p_side = resolve_typed_value(p_side_raw, "enum", params, ptypes)
                if p_side not in ("top", "bottom"):
                    raise ModelError("E_POCKET", f"pocket[{idx}] side must be 'top' or 'bottom', got {p_side!r}")
                p_entry: dict[str, Any] = {
                    "profile": p_profile,
                    "depth": p_depth,
                    "side": p_side,
                }
                if p_fillet > 0.0:
                    p_entry["fillet"] = p_fillet
                    p_entry["fillet_segments"] = p_fseg
                pockets_out.append(p_entry)
            args["pockets"] = pockets_out
        if "scale_end" in pspec and pspec["scale_end"] is not None:
            se_raw = pspec["scale_end"]
            if isinstance(se_raw, list):
                if len(se_raw) != 2:
                    raise ModelError("E_SCHEMA", "extrude.scale_end list must have 2 elements [sx, sy]")
                args["scale_end"] = [
                    _clean_float(eval_number_expr(se_raw[0], params)),
                    _clean_float(eval_number_expr(se_raw[1], params)),
                ]
            else:
                args["scale_end"] = _clean_float(eval_number_expr(se_raw, params))
        return args

    if op == "tube":
        if "path" not in pspec:
            raise ModelError("E_PATH", "tube requires 'path'")
        path = _eval_3d_points(
            pspec["path"],
            params,
            limits.get("tube_path_points_max", 64),
            "tube.path",
        )
        if len(path) < 2:
            raise ModelError("E_PATH", "tube path must contain at least 2 points")

        has_r = pspec.get("radius") is not None
        has_rs = pspec.get("radii") is not None
        if has_r == has_rs:
            raise ModelError("E_SCHEMA", "tube requires exactly one of 'radius' or 'radii'")

        segs = eval_int_expr(pspec.get("segments", 16), params)
        max_segs = limits.get("tube_segments_max", 64)
        if not (limits["segments_min"] <= segs <= max_segs):
            raise ModelError("E_LIMIT", f"tube segments {segs} outside [{limits['segments_min']}, {max_segs}]")

        p_segs = eval_int_expr(pspec.get("path_segments", 8), params)
        max_p_segs = limits.get("tube_path_segments_max", 32)
        if not (1 <= p_segs <= max_p_segs):
            raise ModelError("E_LIMIT", f"tube path_segments {p_segs} outside [1, {max_p_segs}]")

        raw_cap = pspec.get("cap", "flat")
        if not isinstance(raw_cap, str):
            raise ModelError("E_SCHEMA", "tube cap must be 'flat' or 'round'")
        cap = resolve_typed_value(raw_cap, "enum", params, ptypes)
        if cap not in ("flat", "round"):
            raise ModelError("E_SCHEMA", f"tube cap must be 'flat' or 'round', got {cap!r}")

        args = {
            "path": path,
            "segments": segs,
            "path_segments": p_segs,
            "cap": cap,
            "crease_deg": _clean_float(crease_deg),
        }
        if has_r:
            args["radius"] = _clean_float(eval_number_expr(pspec["radius"], params))
        else:
            raw_radii = pspec["radii"]
            if not isinstance(raw_radii, list):
                raise ModelError("E_PATH", "tube.radii must be a list of numbers")
            args["radii"] = [_clean_float(eval_number_expr(r, params)) for r in raw_radii]
        return args

    if op == "loft":
        raw_sections = pspec.get("sections")
        if not isinstance(raw_sections, list):
            raise ModelError("E_PROFILE", "loft requires a list of sections")
        max_sections = limits.get("loft_sections_max", 32)
        if len(raw_sections) > max_sections:
            raise ModelError("E_LIMIT", f"loft has {len(raw_sections)} sections, exceeding limit {max_sections}")
        sections_out: list[dict[str, Any]] = []
        for idx, sec in enumerate(raw_sections):
            if not isinstance(sec, dict) or "z" not in sec or "profile" not in sec:
                raise ModelError("E_SCHEMA", f"loft.sections[{idx}] requires 'z' and 'profile'")
            if "fillet" in sec or "fillet_segments" in sec:
                raise ModelError("E_SCHEMA", f"loft.sections[{idx}] does not support per-section fillet in H2")
            z_val = _clean_float(eval_number_expr(sec["z"], params))
            prof = _eval_2d_points(
                sec["profile"], params, limits["profile_points_max"], f"loft.sections[{idx}].profile"
            )
            sections_out.append({"z": z_val, "profile": prof})
        twist_deg = _clean_float(eval_number_expr(pspec.get("twist_deg", 0.0), params))
        return {
            "sections": sections_out,
            "twist_deg": twist_deg,
            "crease_deg": _clean_float(crease_deg),
        }

    if op == "sdf":
        raw_shapes = pspec.get("shapes")
        if not isinstance(raw_shapes, list) or not raw_shapes:
            raise ModelError("E_SDF", "sdf requires a non-empty 'shapes' list")
        raw_sub = pspec.get("subtract")
        if raw_sub is not None and not isinstance(raw_sub, list):
            raise ModelError("E_SDF", "sdf.subtract must be a list of shapes")
        max_shapes = limits.get("sdf_shapes_max", 64)
        total_shapes = len(raw_shapes) + (len(raw_sub) if raw_sub else 0)
        if total_shapes > max_shapes:
            raise ModelError("E_LIMIT", f"sdf has {total_shapes} shapes, exceeding limit {max_shapes}")

        shapes_out = [_eval_sdf_shape(s, params, ptypes, f"sdf.shapes[{i}]") for i, s in enumerate(raw_shapes)]
        blend = _clean_float(eval_number_expr(pspec.get("blend", 0.02), params))

        raw_grid = pspec.get("grid", 32)
        max_grid = limits.get("sdf_grid_max", 96)
        if isinstance(raw_grid, list):
            if len(raw_grid) != 3:
                raise ModelError("E_SDF", "sdf.grid list must be [nx, ny, nz]")
            grid_out: int | list[int] = [eval_int_expr(g, params) for g in raw_grid]
            for gn in grid_out:
                if gn < 4:
                    raise ModelError("E_SDF", f"sdf.grid resolution {gn} must be >= 4")
                if gn > max_grid:
                    raise ModelError("E_LIMIT", f"sdf.grid resolution {gn} exceeds limit {max_grid}")
        else:
            g_val = eval_int_expr(raw_grid, params)
            if g_val < 4:
                raise ModelError("E_SDF", f"sdf.grid resolution {g_val} must be >= 4")
            if g_val > max_grid:
                raise ModelError("E_LIMIT", f"sdf.grid resolution {g_val} exceeds limit {max_grid}")
            grid_out = g_val

        args = {
            "shapes": shapes_out,
            "blend": blend,
            "grid": grid_out,
            "crease_deg": _clean_float(crease_deg),
        }
        if raw_sub:
            args["subtract"] = [
                _eval_sdf_shape(s, params, ptypes, f"sdf.subtract[{i}]") for i, s in enumerate(raw_sub)
            ]
        return args

    raise ModelError(
        "E_UNKNOWN_OP",
        f"unknown or unimplemented op '{op}'. Allowed values: {', '.join(sorted(_SUPPORTED_KERNEL_OPS))}",
    )



def resolve_anchor(
    anchor_name: str,
    bbox_min: tuple[float, float, float],
    bbox_max: tuple[float, float, float],
    custom_anchors: dict[str, list[float] | tuple[float, float, float]] | None = None,
) -> tuple[float, float, float]:
    """Resolve an anchor name: standard bbox anchors (Section 7.1) first, then custom anchors."""
    cx = (bbox_min[0] + bbox_max[0]) / 2.0
    cy = (bbox_min[1] + bbox_max[1]) / 2.0
    cz = (bbox_min[2] + bbox_max[2]) / 2.0
    standard = {
        "top": (cx, cy, bbox_max[2]),
        "bottom": (cx, cy, bbox_min[2]),
        "left_edge": (bbox_min[0], cy, cz),
        "right_edge": (bbox_max[0], cy, cz),
        "front_edge": (cx, bbox_min[1], cz),
        "back_edge": (cx, bbox_max[1], cz),
        "center": (cx, cy, cz),
    }
    if anchor_name in standard:
        v = standard[anchor_name]
        return (_clean_float(v[0]), _clean_float(v[1]), _clean_float(v[2]))
    if custom_anchors and anchor_name in custom_anchors:
        c = custom_anchors[anchor_name]
        return (_clean_float(c[0]), _clean_float(c[1]), _clean_float(c[2]))
    raise ModelError("E_UNKNOWN_ANCHOR", f"unknown anchor '{anchor_name}'")


def _eval_modifiers(
    pspec: dict[str, Any],
    params: dict[str, Any],
    ptypes: dict[str, str],
    limits: dict[str, int],
) -> dict[str, Any]:
    orient_raw = pspec.get("orient")
    roll_raw = pspec.get("roll_deg")
    orient_out: str | dict[str, Any] | None = None
    if orient_raw is not None or roll_raw is not None:
        if orient_raw is None:
            orient_dir = "+z"
        elif isinstance(orient_raw, str):
            orient_dir = resolve_typed_value(orient_raw, "enum", params, ptypes)
        else:
            raise ModelError("E_ORIENT", f"orient must be a string, got {orient_raw!r}")
        if orient_dir not in _VALID_ORIENTS:
            raise ModelError("E_ORIENT", f"orient must be one of {_VALID_ORIENTS}, got {orient_dir!r}")

        roll_val = 0
        if roll_raw is not None:
            roll_val = eval_int_expr(roll_raw, params)
            if roll_val not in _VALID_ROLLS:
                raise ModelError("E_ORIENT", f"roll_deg must be 0, 90, 180, or 270, got {roll_val!r}")
        orient_out = orient_dir if roll_val == 0 else {"dir": orient_dir, "roll_deg": roll_val}

    rot_raw = pspec.get("rotate_deg")
    rot_out: list[float] | None = None
    if rot_raw is not None:
        if not isinstance(rot_raw, list) or len(rot_raw) != 3:
            raise ModelError("E_SCHEMA", "rotate_deg must be [rx, ry, rz]")
        rot_out = [_clean_float(eval_number_expr(x, params)) for x in rot_raw]

    mirror_raw = pspec.get("mirror")
    mirror_out: dict[str, Any] | None = None
    if mirror_raw is not None:
        if not isinstance(mirror_raw, dict) or "axis" not in mirror_raw:
            raise ModelError("E_SCHEMA", "mirror modifier requires {axis: x|y|z, merge?: bool}")
        axis = str(mirror_raw["axis"])
        if axis not in ("x", "y", "z"):
            raise ModelError("E_SCHEMA", f"mirror.axis must be x, y, or z, got {axis!r}")
        merge = bool(mirror_raw.get("merge", True))
        mirror_out = {"axis": axis, "merge": merge}

    array_raw = pspec.get("array")
    array_out: dict[str, Any] | None = None
    if array_raw is not None:
        if not isinstance(array_raw, dict) or "count" not in array_raw:
            raise ModelError("E_SCHEMA", "array modifier requires {count, offset?, rotate_deg?}")
        count = eval_int_expr(array_raw["count"], params)
        if count < 1 or count > limits["array_count_max"]:
            raise ModelError(
                "E_LIMIT",
                f"array.count {count} outside [1, {limits['array_count_max']}]",
            )
        raw_off = array_raw.get("offset", [0.0, 0.0, 0.0])
        raw_rot = array_raw.get("rotate_deg", [0.0, 0.0, 0.0])
        if not isinstance(raw_off, list) or len(raw_off) != 3:
            raise ModelError("E_SCHEMA", "array.offset must be [dx, dy, dz]")
        if not isinstance(raw_rot, list) or len(raw_rot) != 3:
            raise ModelError("E_SCHEMA", "array.rotate_deg must be [rx, ry, rz]")
        array_out = {
            "count": count,
            "offset": [_clean_float(eval_number_expr(x, params)) for x in raw_off],
            "rotate_deg": [_clean_float(eval_number_expr(x, params)) for x in raw_rot],
        }

    mods_out: dict[str, Any] = {"mirror": mirror_out, "array": array_out}
    if orient_out is not None:
        mods_out["orient"] = orient_out
    if rot_out is not None:
        mods_out["rotate_deg"] = rot_out
    return mods_out


def _decal_bounds(size: list[float], facing: str) -> tuple[list[float], list[float]]:
    """Returns conservative local AABB for a decal plane lifted along `facing`."""
    hw = _clean_float(size[0] / 2.0)
    hh = _clean_float(size[1] / 2.0)
    eps = _DECAL_LIFT_M
    if facing == "+z":
        return [-hw, -hh, 0.0], [hw, hh, eps]
    if facing == "-z":
        return [-hw, -hh, -eps], [hw, hh, 0.0]
    if facing in ("+y", "-y"):
        y0, y1 = (0.0, eps) if facing == "+y" else (-eps, 0.0)
        return [-hw, y0, -hh], [hw, y1, hh]
    x0, x1 = (0.0, eps) if facing == "+x" else (-eps, 0.0)
    return [x0, -hw, -hh], [x1, hw, hh]


def _compile_decal_part(
    part_name: str,
    pspec: dict[str, Any],
    params: dict[str, Any],
    ptypes: dict[str, str],
) -> dict[str, Any]:
    """Validates and evaluates a `op: decal` model part into a Stage 1 decal payload."""
    for forbidden in ("mirror", "array", "material", "rotate_deg", "roll_deg"):
        if pspec.get(forbidden) is not None:
            raise ModelError("E_SCHEMA", f"decal part '{part_name}' cannot set '{forbidden}'")
    if "facing" in pspec and "orient" in pspec:
        raise ModelError("E_SCHEMA", f"decal part '{part_name}' cannot combine 'facing' and 'orient'")

    if "image" not in pspec:
        raise ModelError("E_SCHEMA", f"decal part '{part_name}' requires 'image'")
    raw_img = pspec["image"]
    if not isinstance(raw_img, str) or not raw_img.strip():
        raise ModelError("E_SCHEMA", f"decal part '{part_name}' image must be a non-empty string")
    image = resolve_typed_value(raw_img, "enum", params, ptypes)
    if not isinstance(image, str) or not image.strip():
        raise ModelError("E_SCHEMA", f"decal part '{part_name}' image must resolve to a non-empty string")

    raw_size = pspec.get("size")
    if not isinstance(raw_size, list) or len(raw_size) != 2:
        raise ModelError("E_SCHEMA", f"decal part '{part_name}' requires 'size: [w, h]'")
    w = _clean_float(eval_number_expr(raw_size[0], params))
    h = _clean_float(eval_number_expr(raw_size[1], params))
    if w <= 0.0 or h <= 0.0:
        raise ModelError("E_SCHEMA", f"decal part '{part_name}' size extents must be > 0")

    if "orient" in pspec and pspec["orient"] is not None:
        raw_orient = pspec["orient"]
        if not isinstance(raw_orient, str):
            raise ModelError("E_ORIENT", f"decal part '{part_name}' orient must be a string")
        facing = resolve_typed_value(raw_orient, "enum", params, ptypes)
        if facing not in _VALID_ORIENTS:
            raise ModelError("E_ORIENT", f"decal part '{part_name}' invalid orient '{facing}'")
    else:
        raw_facing = pspec.get("facing", "+z")
        if not isinstance(raw_facing, str):
            raise ModelError("E_SCHEMA", f"decal part '{part_name}' facing must be a string")
        facing = resolve_typed_value(raw_facing, "enum", params, ptypes)
        if facing not in _DECAL_FACINGS:
            raise ModelError("E_SCHEMA", f"decal part '{part_name}' invalid facing '{facing}'")

    em_strength = _clean_float(eval_number_expr(pspec.get("emission_strength", 0.0), params))
    if em_strength < 0.0:
        raise ModelError("E_SCHEMA", f"decal part '{part_name}' emission_strength must be >= 0")

    roughness = _clean_float(eval_number_expr(pspec.get("roughness", 0.5), params))
    if not (0.0 <= roughness <= 1.0):
        raise ModelError("E_SCHEMA", f"decal part '{part_name}' roughness must be in [0, 1]")

    bmin, bmax = _decal_bounds([w, h], facing)
    return {
        "kind": "decal",
        "image": image,
        "size": [w, h],
        "facing": facing,
        "emission_strength": em_strength,
        "roughness": roughness,
        "bounds": {"min": bmin, "max": bmax},
    }


def compile_model_instance(
    object_name: str,
    model_spec: dict[str, Any],
    param_overrides: dict[str, Any] | None = None,
    extra_parts: dict[str, Any] | None = None,
    object_keys: set[str] | None = None,
    verify_geometry: bool = False,
) -> CompiledModelInstance:
    """Evaluate a `use:` object into explicit mesh_recipe IR payloads and root custom anchors."""
    if object_keys:
        for fk in _FORBIDDEN_USE_KEYS:
            if fk in object_keys:
                raise ModelError("E_SCHEMA", f"object '{object_name}' using a model cannot set '{fk}'")

    validate_model_spec(model_spec, source_name=model_spec.get("model", "<model>"))
    params, ptypes = validate_and_merge_params(model_spec, param_overrides)
    limits = load_model_limits()
    model_crease = float(model_spec.get("crease_deg", 30.0))

    if extra_parts:
        for ep in extra_parts:
            if ep in model_spec["parts"]:
                raise ModelError(
                    "E_DUPLICATE_ID",
                    f"extra part '{ep}' on '{object_name}' collides with model part '{ep}'",
                )

    m_key = (str(model_spec.get("model") or ""), str(model_spec.get("model_version") or ""))
    model_lmap = _MODEL_LINE_MAPS.get(m_key, {})
    model_file = _MODEL_SOURCE_FILES.get(m_key)
    current_path: str | None = None

    def _cur_src(fallback_path: str | None = None) -> dict[str, Any] | None:
        if not model_file:
            return None
        ypath = fallback_path or current_path or "<model>"
        ln, col = model_lmap.get(ypath, (1, 1))
        return {"file": model_file, "line": ln, "column": col, "yaml_path": ypath}

    try:
        anchors: dict[str, list[float]] = {}
        for aname, coords in model_spec.get("anchors", {}).items():
            current_path = f"anchors.{aname}"
            anchors[aname] = [_clean_float(eval_number_expr(c, params)) for c in coords]

        compiled_parts: list[CompiledRecipePart] = []
        raw_cuts: dict[str, tuple[str, list[str], dict[str, Any] | None]] = {}
        suppressed_parts: set[str] = set()
        if "cut" in model_spec:
            current_path = "cut"
            raw_top_cuts = model_spec["cut"]
            top_cut_list = raw_top_cuts if isinstance(raw_top_cuts, list) else [raw_top_cuts]
            for raw_cut in top_cut_list:
                src_part = raw_cut["from"]
                cutters = list(raw_cut["with"])
                raw_cuts[src_part] = (src_part, cutters, None)
                suppressed_parts.update(cutters)
        for part_name, pspec in model_spec["parts"].items():
            if "cut" in pspec:
                current_path = f"parts.{part_name}"
                src_part = pspec["cut"]["from"]
                cutters = list(pspec["cut"]["with"])
                raw_cuts[part_name] = (src_part, cutters, pspec)
                suppressed_parts.add(src_part)
                suppressed_parts.update(cutters)

        compiled_raw: dict[str, dict[str, Any]] = {}
        decal_count = 0
        for part_name, pspec in model_spec["parts"].items():
            if "cut" in pspec:
                continue
            current_path = f"parts.{part_name}"
            op = pspec["op"]
            if op == "decal":
                decal_count += 1
                if decal_count > limits["decals_per_model_max"]:
                    raise ModelError(
                        "E_LIMIT",
                        f"model has {decal_count} decals, exceeding limit of {limits['decals_per_model_max']}",
                    )
                decal_geom = _compile_decal_part(part_name, pspec, params, ptypes)
                elevation = _clean_float(eval_number_expr(pspec.get("elevation", 0.0), params))
                raw_off = pspec.get("offset", [0.0, 0.0])
                if not isinstance(raw_off, list) or len(raw_off) != 2:
                    raise ModelError("E_SCHEMA", f"part '{part_name}' offset must be [x, y]")
                offset = (
                    _clean_float(eval_number_expr(raw_off[0], params)),
                    _clean_float(eval_number_expr(raw_off[1], params)),
                )
                compiled_raw[part_name] = {
                    "kind": "decal",
                    "part": CompiledRecipePart(
                        part_name=part_name,
                        elevation=elevation,
                        offset=offset,
                        material=None,
                        geometry=decal_geom,
                        triangles=0,
                    ),
                }
                continue
            if op not in _SUPPORTED_KERNEL_OPS:
                allowed_ops = ", ".join(sorted(_SUPPORTED_KERNEL_OPS | {"decal"}))
                raise ModelError(
                    "E_UNKNOWN_OP",
                    f"unknown or unimplemented op '{op}' on part '{part_name}'. Allowed values: {allowed_ops}",
                )

            args = _eval_part_args(op, pspec, params, ptypes, model_crease, limits)
            modifiers = _eval_modifiers(pspec, params, ptypes, limits)

            if op == "sdf":
                mesh = build_mesh(op, args, modifiers)
                tri_count = len(mesh.faces)
                if tri_count > limits["unique_triangles_max"]:
                    raise ModelError(
                        "E_LIMIT",
                        f"part '{part_name}' generated {tri_count} triangles, exceeding limit {limits['unique_triangles_max']}",
                    )
                bounds = Bounds(
                    min=(
                        _clean_float(min(v[0] for v in mesh.vertices)),
                        _clean_float(min(v[1] for v in mesh.vertices)),
                        _clean_float(min(v[2] for v in mesh.vertices)),
                    ),
                    max=(
                        _clean_float(max(v[0] for v in mesh.vertices)),
                        _clean_float(max(v[1] for v in mesh.vertices)),
                        _clean_float(max(v[2] for v in mesh.vertices)),
                    ),
                )
                if verify_geometry:
                    verify_mesh(mesh)
            else:
                tri_count = estimate_triangles(op, args, modifiers)
                if tri_count > limits["unique_triangles_max"]:
                    raise ModelError(
                        "E_LIMIT",
                        f"part '{part_name}' estimates {tri_count} triangles, exceeding limit {limits['unique_triangles_max']}",
                    )
                bounds = compute_bounds(op, args, modifiers)

                if verify_geometry:
                    mesh = build_mesh(op, args, modifiers)
                    verify_mesh(mesh)

            elevation = _clean_float(eval_number_expr(pspec.get("elevation", 0.0), params))
            raw_off = pspec.get("offset", [0.0, 0.0])
            if not isinstance(raw_off, list) or len(raw_off) != 2:
                raise ModelError("E_SCHEMA", f"part '{part_name}' offset must be [x, y]")
            offset = (
                _clean_float(eval_number_expr(raw_off[0], params)),
                _clean_float(eval_number_expr(raw_off[1], params)),
            )
            material = _resolve_material(pspec.get("material"), params, ptypes)
            rhash = compute_recipe_hash(op, args, modifiers)

            geom_ir = {
                "kind": "mesh_recipe",
                "model": model_spec["model"],
                "model_version": model_spec["model_version"],
                "part": part_name,
                "op": op,
                "args": args,
                "modifiers": modifiers,
                "kernel_version": KERNEL_VERSION,
                "recipe_hash": rhash,
                "bounds": {"min": list(bounds.min), "max": list(bounds.max)},
                "triangles": tri_count,
            }
            compiled_raw[part_name] = {
                "kind": "mesh_recipe",
                "op": op,
                "args": args,
                "modifiers": modifiers,
                "bounds": bounds,
                "elevation": elevation,
                "offset": offset,
                "material": material,
                "triangles": tri_count,
                "part": CompiledRecipePart(
                    part_name=part_name,
                    elevation=elevation,
                    offset=offset,
                    material=material,
                    geometry=geom_ir,
                    triangles=tri_count,
                ),
            }

        total_tris = 0
        for part_name in model_spec["parts"]:
            if part_name in suppressed_parts:
                continue
            if part_name in raw_cuts:
                src_name, cutter_names, cut_pspec = raw_cuts[part_name]
                src_info = compiled_raw[src_name]
                if cut_pspec is not None:
                    out_elev = (
                        _clean_float(eval_number_expr(cut_pspec["elevation"], params))
                        if "elevation" in cut_pspec
                        else src_info["elevation"]
                    )
                    if "offset" in cut_pspec:
                        raw_off = cut_pspec["offset"]
                        if not isinstance(raw_off, list) or len(raw_off) != 2:
                            raise ModelError("E_SCHEMA", f"part '{part_name}' offset must be [x, y]")
                        out_off = (
                            _clean_float(eval_number_expr(raw_off[0], params)),
                            _clean_float(eval_number_expr(raw_off[1], params)),
                        )
                    else:
                        out_off = src_info["offset"]
                    out_mat = (
                        _resolve_material(cut_pspec["material"], params, ptypes)
                        if "material" in cut_pspec
                        else src_info["material"]
                    )
                else:
                    out_elev = src_info["elevation"]
                    out_off = src_info["offset"]
                    out_mat = src_info["material"]

                def _to_operand(info: dict[str, Any]) -> dict[str, Any]:
                    rel_off = [
                        _clean_float(info["offset"][0] - out_off[0]),
                        _clean_float(info["offset"][1] - out_off[1]),
                    ]
                    rel_elev = _clean_float(info["elevation"] - out_elev)
                    return {
                        "op": info["op"],
                        "args": info["args"],
                        "modifiers": info["modifiers"],
                        "offset": rel_off,
                        "elevation": rel_elev,
                        "bounds": {
                            "min": list(info["bounds"].min),
                            "max": list(info["bounds"].max),
                        },
                    }

                source_ir = _to_operand(src_info)
                cutters_ir = [_to_operand(compiled_raw[cname]) for cname in cutter_names]
                dx = _clean_float(src_info["offset"][0] - out_off[0])
                dy = _clean_float(src_info["offset"][1] - out_off[1])
                dz = _clean_float(src_info["elevation"] - out_elev)
                src_bmin = src_info["bounds"].min
                src_bmax = src_info["bounds"].max
                out_bounds = {
                    "min": [
                        _clean_float(src_bmin[0] + dx),
                        _clean_float(src_bmin[1] + dy),
                        _clean_float(src_bmin[2] + dz),
                    ],
                    "max": [
                        _clean_float(src_bmax[0] + dx),
                        _clean_float(src_bmax[1] + dy),
                        _clean_float(src_bmax[2] + dz),
                    ],
                }
                bool_payload = {
                    "kind": "boolean",
                    "op": "difference",
                    "kernel_version": KERNEL_VERSION,
                    "source": source_ir,
                    "cutters": cutters_ir,
                }
                bool_hash = (
                    "sha256:"
                    + hashlib.sha256(
                        json.dumps(bool_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
                    ).hexdigest()
                )
                bool_tris = src_info["triangles"] + sum(compiled_raw[cname]["triangles"] for cname in cutter_names)
                bool_geom = {
                    "kind": "boolean",
                    "op": "difference",
                    "source": source_ir,
                    "cutters": cutters_ir,
                    "kernel_version": KERNEL_VERSION,
                    "recipe_hash": bool_hash,
                    "bounds": out_bounds,
                }
                compiled_parts.append(
                    CompiledRecipePart(
                        part_name=part_name,
                        elevation=out_elev,
                        offset=out_off,
                        material=out_mat,
                        geometry=bool_geom,
                        triangles=bool_tris,
                    )
                )
                total_tris += bool_tris
                continue

            entry = compiled_raw[part_name]
            cpart = entry["part"]
            compiled_parts.append(cpart)
            total_tris += cpart.triangles
    except ModelError as exc:
        if exc.src is None:
            exc.src = _cur_src()
        raise
    except ExprError as exc:
        raise ModelError(exc.code, exc.message, src=_cur_src(), hint=exc.hint) from exc
    except GeometryError as exc:
        raise ModelError(exc.code, exc.message, src=_cur_src(), hint=exc.hint) from exc
    except KeyError as exc:
        raise ModelError("E_SCHEMA", f"missing required argument {exc} for model part", src=_cur_src()) from exc

    return CompiledModelInstance(
        object_name=object_name,
        model_name=model_spec["model"],
        model_version=model_spec["model_version"],
        anchors=anchors,
        parts=tuple(compiled_parts),
        total_triangles=total_tris,
    )


def verify_model_geometry(instance: CompiledModelInstance) -> None:
    """Build and verify manifold topology for every recipe part (--verify-geometry)."""
    try:
        for part in instance.parts:
            g = part.geometry
            kind = g.get("kind")
            if kind == "decal":
                continue
            if kind == "boolean":
                for operand in [g["source"], *g["cutters"]]:
                    mesh = build_mesh(operand["op"], operand["args"], operand.get("modifiers"))
                    verify_mesh(mesh)
                continue
            mesh = build_mesh(g["op"], g["args"], g.get("modifiers"))
            verify_mesh(mesh)
    except GeometryError as exc:
        raise ModelError(exc.code, exc.message, hint=exc.hint) from exc
