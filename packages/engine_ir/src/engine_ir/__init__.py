"""Explicit intermediate representation (`scene_ir.json`) models, schema, and migration."""

from .geometry_ir import (
    CsgGeometryIR,
    ExtrudeGeometryIR,
    GeometryIRValidationError,
    LatheGeometryIR,
    MeshGeometryIR,
    SdfGeometryIR,
    clamp_sdf_edge_length,
    clamp_segments,
    lower_tube_to_mesh_ir,
    normalize_sdf_bounds,
    validate_and_lower_geometry,
    validate_asset_src,
)
from .migrate import IRMigrationError, migrate_ir_dict, migrate_ir_file
from .models import SceneIR, round_ir_float
from .schema import dumps_canonical_ir, get_ir_json_schema, validate_ir_dict
from .sdf_eval import eval_sdf

__all__ = [
    "CsgGeometryIR",
    "ExtrudeGeometryIR",
    "GeometryIRValidationError",
    "IRMigrationError",
    "LatheGeometryIR",
    "MeshGeometryIR",
    "SceneIR",
    "SdfGeometryIR",
    "clamp_sdf_edge_length",
    "clamp_segments",
    "dumps_canonical_ir",
    "eval_sdf",
    "get_ir_json_schema",
    "lower_tube_to_mesh_ir",
    "migrate_ir_dict",
    "migrate_ir_file",
    "normalize_sdf_bounds",
    "round_ir_float",
    "validate_and_lower_geometry",
    "validate_asset_src",
    "validate_ir_dict",
]
