"""Single-source data loaders and canonical unit/rounding helpers for Stage 1."""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from fractions import Fraction
from functools import lru_cache
from importlib import resources
import json
import math
from pathlib import Path
from typing import Any


def _load_package_json(filename: str) -> dict[str, Any]:
    raw = resources.files("engine_core").joinpath("data", filename).read_text(encoding="utf-8")
    return json.loads(raw)


@lru_cache(maxsize=1)
def get_constants() -> dict[str, Any]:
    return _load_package_json("constants.json")


@lru_cache(maxsize=1)
def get_colors_table() -> dict[str, str]:
    return _load_package_json("colors.json")


@lru_cache(maxsize=1)
def get_easings_table() -> dict[str, Any]:
    return _load_package_json("easings.json")


@lru_cache(maxsize=1)
def get_light_presets() -> dict[str, Any]:
    return _load_package_json("light_presets.json")


@lru_cache(maxsize=1)
def get_material_presets() -> dict[str, Any]:
    return _load_package_json("material_presets.json")


@lru_cache(maxsize=4)
def get_capabilities(target: str = "blender") -> dict[str, Any]:
    """Loads target capabilities from `<repo_root>/capabilities/<target>.json` or packaged data."""
    here = Path(__file__).resolve()
    for parent in here.parents:
        cand = parent / "capabilities" / f"{target}.json"
        if cand.is_file():
            return json.loads(cand.read_text(encoding="utf-8"))
    pkg_cand = resources.files("engine_core").joinpath("data", "capabilities", f"{target}.json")
    if pkg_cand.is_file():
        return json.loads(pkg_cand.read_text(encoding="utf-8"))
    raise FileNotFoundError(f"Capabilities manifest for target '{target}' not found")


def deg_to_rad(degrees: float) -> float:
    """Canonical config-degrees to IR-radians converter (single source)."""
    return math.radians(float(degrees))


def round_half_up(value: float | Decimal | Fraction) -> int:
    """Rounds `value` to nearest integer using exact round-half-up semantics."""
    if isinstance(value, Fraction):
        n, d = value.numerator, value.denominator
        return (2 * n + d) // (2 * d)
    dec = value if isinstance(value, Decimal) else Decimal(str(value))
    return int(dec.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
