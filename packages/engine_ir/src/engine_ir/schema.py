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
    return json.dumps(data, sort_keys=True, indent=2) + "\n"