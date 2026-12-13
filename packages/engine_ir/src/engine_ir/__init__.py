"""Explicit intermediate representation (`scene_ir.json`) models, schema, and migration."""

from .migrate import IRMigrationError, migrate_ir_dict, migrate_ir_file
from .models import SceneIR, round_ir_float
from .schema import dumps_canonical_ir, get_ir_json_schema, validate_ir_dict

__all__ = [
    "IRMigrationError",
    "SceneIR",
    "dumps_canonical_ir",
    "get_ir_json_schema",
    "migrate_ir_dict",
    "migrate_ir_file",
    "round_ir_float",
    "validate_ir_dict",
]
