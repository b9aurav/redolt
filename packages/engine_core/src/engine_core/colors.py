"""sRGB color parsing and piecewise sRGB-to-linear conversion."""

from __future__ import annotations

import re
from typing import Tuple

from .data import get_colors_table
from .errors import SourceLocation, Stage1Diagnostic, Stage1Error, suggest_near_match

HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


def srgb_to_linear(channel: float) -> float:
    """Converts one sRGB component in [0, 1] to linear space (single canonical helper)."""
    if channel <= 0.04045:
        return channel / 12.92
    return ((channel + 0.055) / 1.055) ** 2.4


def parse_color_srgb_to_linear(
    color_spec: str,
    src: SourceLocation,
) -> Tuple[float, float, float, float]:
    """Resolves a named color or `#RRGGBB` hex string to linear RGBA floats."""
    if not isinstance(color_spec, str):
        raise Stage1Error(
            [Stage1Diagnostic("E_COLOR", f"Color must be a string, got {type(color_spec).__name__}", src)]
        )

    colors = get_colors_table()
    hex_str: str | None = None
    if color_spec in colors:
        hex_str = colors[color_spec]
    elif HEX_COLOR_RE.match(color_spec):
        hex_str = color_spec
    else:
        hint = suggest_near_match(color_spec, colors.keys())
        raise Stage1Error(
            [Stage1Diagnostic("E_COLOR", f"Unknown or invalid color '{color_spec}'", src, hint=hint)]
        )

    r_srgb = int(hex_str[1:3], 16) / 255.0
    g_srgb = int(hex_str[3:5], 16) / 255.0
    b_srgb = int(hex_str[5:7], 16) / 255.0
    return (
        srgb_to_linear(r_srgb),
        srgb_to_linear(g_srgb),
        srgb_to_linear(b_srgb),
        1.0,
    )
