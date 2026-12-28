"""IR JSON Schema generator and validation entry points."""

from __future__ import annotations

import json
from typing import Any
from .models import SceneIR


def get_ir_json_schema() -> dict[str, Any]:
    """Returns the JSON Schema dictionary for `scene_ir.json`."""
    return SceneIR.model_json_schema()


def validate_ir_dict(payload: dict[str, Any]) -> SceneIR:
    """Validates a raw dictionary against `SceneIR` and returns the typed model."""
    return SceneIR.model_validate(payload)


def dumps_canonical_ir(ir: SceneIR) -> str:
    """Serializes `SceneIR` deterministically with sorted keys and stable formatting."""
    data = ir.model_dump(mode="json")
    if not data.get("features"):
        data.pop("features", None)
    if data.get("clips") is None:
        data.pop("clips", None)
    if data.get("camera") is None:
        data.pop("camera", None)
    if data.get("cuts") is None:
        data.pop("cuts", None)
    if data.get("post") is None:
        data.pop("post", None)

    env = data.get("environment")
    if isinstance(env, dict) and env.get("sky") is None:
        env.pop("sky", None)

    out = data.get("output")
    if isinstance(out, dict):
        if out.get("color_management") is None:
            out.pop("color_management", None)
        for prof_key in ("preview", "final"):
            prof = out.get(prof_key)
            if isinstance(prof, dict) and prof.get("denoise") is None:
                prof.pop("denoise", None)

    for lgt in data.get("lights", []):
        if isinstance(lgt, dict):
            for opt_lk in ("location", "size_m", "size_y_m", "shape"):
                if lgt.get(opt_lk) is None:
                    lgt.pop(opt_lk, None)

    for obj in data.get("objects", []):
        if obj.get("shading") is None:
            obj.pop("shading", None)
        if obj.get("anchors") is None:
            obj.pop("anchors", None)
        if obj.get("track_to") is None:
            obj.pop("track_to", None)
        geom = obj.get("geometry")
        if isinstance(geom, dict) and geom.get("kind") == "mesh_recipe":
            mods = geom.get("modifiers")
            if isinstance(mods, dict):
                for opt_mod in ("orient", "rotate_deg"):
                    if mods.get(opt_mod) is None:
                        mods.pop(opt_mod, None)
        if isinstance(geom, dict) and geom.get("kind") == "boolean":
            for op_dict in [geom.get("source"), *(geom.get("cutters") or [])]:
                if isinstance(op_dict, dict):
                    mods = op_dict.get("modifiers")
                    if isinstance(mods, dict):
                        for opt_mod in ("orient", "rotate_deg", "mirror", "array"):
                            if mods.get(opt_mod) is None:
                                mods.pop(opt_mod, None)
        if isinstance(geom, dict) and geom.get("kind") == "asset":
            for opt_asset_key in ("asset_id", "src", "fit_height", "pivot", "shape_keys", "material_overrides"):
                if geom.get(opt_asset_key) is None:
                    geom.pop(opt_asset_key, None)
                elif opt_asset_key == "material_overrides" and isinstance(geom[opt_asset_key], dict):
                    for slot_mat in geom[opt_asset_key].values():
                        if isinstance(slot_mat, dict):
                            for opt_key in (
                                "emission",
                                "transmission",
                                "ior",
                                "roughness_variation",
                                "anisotropy",
                                "anisotropy_rotation",
                                "clearcoat",
                                "clearcoat_roughness",
                                "sheen",
                                "subsurface",
                                "bump",
                            ):
                                if slot_mat.get(opt_key) is None:
                                    slot_mat.pop(opt_key, None)
        mat = obj.get("material")
        if isinstance(mat, dict):
            for opt_key in (
                "emission",
                "transmission",
                "ior",
                "roughness_variation",
                "anisotropy",
                "anisotropy_rotation",
                "clearcoat",
                "clearcoat_roughness",
                "sheen",
                "subsurface",
                "bump",
            ):
                if mat.get(opt_key) is None:
                    mat.pop(opt_key, None)

    return json.dumps(data, sort_keys=True, indent=2) + "\n"
