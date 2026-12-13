"""Blender 5.x compatibility helpers and version/feature guards (Section 20.2)."""

from __future__ import annotations

from typing import Any

from .build.errors import EngineBlenderError

MIN_BLENDER_VERSION: tuple[int, int, int] = (5, 0, 0)


def check_blender_version(version: tuple[int, ...]) -> None:
    """Enforces minimum Blender 5.0.0 requirement (`X_BLENDER_VERSION`)."""
    found = tuple(int(x) for x in version[:3])
    if found < MIN_BLENDER_VERSION:
        found_str = ".".join(str(x) for x in found)
        req_str = ".".join(str(x) for x in MIN_BLENDER_VERSION)
        raise EngineBlenderError(
            "X_BLENDER_VERSION",
            f"Blender {req_str}+ is required, found {found_str}",
        )


def set_eevee_samples(scene: Any, samples: int) -> None:
    """Sets EEVEE render samples across Blender 5.x releases via feature checks."""
    eevee = getattr(scene, "eevee", None)
    if eevee is None:
        return
    if hasattr(eevee, "taa_render_samples"):
        eevee.taa_render_samples = int(samples)
    elif hasattr(eevee, "samples"):
        eevee.samples = int(samples)


def configure_image_settings_format(img: Any, media_type: str, file_format: str) -> None:
    """Configures RenderSettings.image_settings using Blender 5.x media_type feature guards."""
    if hasattr(img, "media_type"):
        media_enum = [e.identifier for e in img.bl_rna.properties["media_type"].enum_items]
        if media_type not in media_enum:
            raise EngineBlenderError(
                "X_ENCODER_UNAVAILABLE",
                f"Blender build does not support {media_type} media_type",
            )
        img.media_type = media_type

    format_enum = [e.identifier for e in img.bl_rna.properties["file_format"].enum_items]
    if file_format not in format_enum:
        if file_format == "FFMPEG":
            raise EngineBlenderError("X_ENCODER_UNAVAILABLE", "Built-in FFMPEG encoder is unavailable")
        raise EngineBlenderError("X_BUILD_FAILED", f"Unsupported image file_format: {file_format}")
    img.file_format = file_format


def count_mesh_triangles(mesh_data: Any) -> int:
    """Returns exact triangulated triangle count of a Blender Mesh."""
    if hasattr(mesh_data, "calc_loop_triangles") and hasattr(mesh_data, "loop_triangles"):
        mesh_data.calc_loop_triangles()
        return len(mesh_data.loop_triangles)
    return sum(max(0, len(poly.vertices) - 2) for poly in getattr(mesh_data, "polygons", ()))
