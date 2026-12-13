"""Diagnostic multi-view preview rendering and contact sheet stitching (Section 27.3)."""

from __future__ import annotations

import math
from pathlib import Path
import shutil
import tempfile

from .compile import compile_file
from .errors import SourceLocation, Stage1Diagnostic, Stage1Error, suggest_near_match
from .executor import format_executor_error, run_blender_executor, validate_frames_slice

DEFAULT_DIAGNOSTIC_VIEWS: tuple[str, ...] = (
    "front",
    "back",
    "left",
    "right",
    "top",
    "three_quarter",
)
VALID_DIAGNOSTIC_VIEWS: frozenset[str] = frozenset(DEFAULT_DIAGNOSTIC_VIEWS)


def parse_views_arg(raw_views: str | None) -> list[str]:
    """Parses and validates a comma-separated list of camera view presets in requested order."""
    loc = SourceLocation(file="<cli>", line=1, column=1, yaml_path="--views")
    if raw_views is None or raw_views.strip() == "":
        return list(DEFAULT_DIAGNOSTIC_VIEWS)

    parts = [p.strip() for p in raw_views.split(",") if p.strip()]
    if not parts:
        raise Stage1Error([Stage1Diagnostic("E_SCHEMA", "Empty --views list", loc)])

    ordered: list[str] = []
    seen: set[str] = set()
    for view in parts:
        if view not in VALID_DIAGNOSTIC_VIEWS:
            hint = suggest_near_match(view, DEFAULT_DIAGNOSTIC_VIEWS)
            raise Stage1Error(
                [Stage1Diagnostic("E_SCHEMA", f"Unknown diagnostic view '{view}'", loc, hint=hint)]
            )
        if view not in seen:
            seen.add(view)
            ordered.append(view)
    return ordered


def build_contact_sheet(
    view_images: list[tuple[str, Path]],
    out_path: Path,
) -> Path:
    """Stitches `(view_name, png_path)` pairs in requested order with view labels underneath."""
    loc = SourceLocation(file="<cli>", line=1, column=1, yaml_path="--contact-sheet")
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as exc:
        raise Stage1Error(
            [
                Stage1Diagnostic(
                    "E_SCHEMA",
                    "Pillow is required for --contact-sheet",
                    loc,
                    hint="Install optional dependency: pip install 'engine-core[sheet]'",
                )
            ]
        ) from exc

    if not view_images:
        raise Stage1Error([Stage1Diagnostic("E_SCHEMA", "No view images available for contact sheet", loc)])

    opened: list[tuple[str, Image.Image]] = []
    try:
        for view_name, img_path in view_images:
            with Image.open(img_path) as im:
                opened.append((view_name, im.convert("RGB")))

        tile_w = max(im.width for _, im in opened)
        tile_h = max(im.height for _, im in opened)
        cols = min(3, len(opened))
        rows = math.ceil(len(opened) / cols)
        pad = 12
        label_h = 28

        cell_w = tile_w + 2 * pad
        cell_h = tile_h + label_h + 2 * pad
        sheet = Image.new("RGB", (cols * cell_w, rows * cell_h), color=(24, 27, 32))
        draw = ImageDraw.Draw(sheet)
        font = ImageFont.load_default()

        for idx, (view_name, im) in enumerate(opened):
            r = idx // cols
            c = idx % cols
            x0 = c * cell_w + pad
            y0 = r * cell_h + pad
            sheet.paste(im, (x0, y0))

            # Draw dark label strip directly beneath the view tile
            bar_y0 = y0 + tile_h
            bar_y1 = bar_y0 + label_h
            draw.rectangle([x0, bar_y0, x0 + tile_w - 1, bar_y1 - 1], fill=(14, 16, 20))
            draw.text((x0 + 8, bar_y0 + 7), view_name, fill=(240, 244, 248), font=font)

        out_path.parent.mkdir(parents=True, exist_ok=True)
        sheet.save(out_path, format="PNG")
    finally:
        for _, im in opened:
            im.close()

    return out_path


def render_diagnostic_views(
    cfg_path: Path,
    *,
    project_root: Path,
    out_dir: Path,
    views: list[str],
    frame: int | None = None,
    frames: str | None = None,
    greybox: bool = False,
    contact_sheet: bool = False,
) -> tuple[int, str | None, dict[str, object]]:
    """Compiles and renders each requested diagnostic view into `<out>/views/<view>/frame_<6-digit>.png`."""
    base_compiled = compile_file(cfg_path, project_root=project_root)
    if frame is not None and frames is not None:
        raise Stage1Error(
            [
                Stage1Diagnostic(
                    "E_SCHEMA",
                    "Cannot specify both --frame and --frames",
                    SourceLocation(file="<cli>", line=1, column=1, yaml_path="--frame"),
                )
            ]
        )

    if frame is not None:
        raw_slice = f"{frame}-{frame}"
    elif frames is not None:
        raw_slice = frames
    else:
        f0 = base_compiled.ir.output.frame_start
        raw_slice = f"{f0}-{f0}"

    validated_slice = validate_frames_slice(
        raw_slice,
        base_compiled.ir.output.frame_start,
        base_compiled.ir.output.frame_end,
    )
    start_f, end_f = (int(x) for x in validated_slice.split("-"))

    views_root = out_dir / "views"
    views_root.mkdir(parents=True, exist_ok=True)

    rendered_by_view: dict[str, list[str]] = {}
    with tempfile.TemporaryDirectory(prefix="engine_views_") as tmp_dir:
        tmp_base = Path(tmp_dir)
        for view_name in views:
            variant = compile_file(cfg_path, project_root=project_root, view_override=view_name)
            stage_out = tmp_base / view_name
            rc, err_payload, _stdout, _stderr = run_blender_executor(
                variant.ir_json,
                mode="preview",
                out_dir=stage_out,
                project_root=project_root,
                frames=validated_slice,
                greybox=greybox,
            )
            if rc != 0:
                assert err_payload is not None
                return 3, format_executor_error(err_payload, as_json=False), err_payload

            dest_view_dir = views_root / view_name
            dest_view_dir.mkdir(parents=True, exist_ok=True)
            written_paths: list[str] = []
            for ir_f in range(start_f, end_f + 1):
                fname = f"frame_{ir_f:06d}.png"
                matches = sorted(stage_out.rglob(fname))
                if len(matches) != 1:
                    err = {
                        "code": "X_BUILD_FAILED",
                        "message": f"Expected rendered frame '{fname}' for view '{view_name}', found {len(matches)}",
                        "src": None,
                        "hint": None,
                    }
                    return 3, format_executor_error(err, as_json=False), err
                dest_file = dest_view_dir / fname
                shutil.copy2(matches[0], dest_file)
                written_paths.append(str(dest_file))
            rendered_by_view[view_name] = written_paths

    sheet_paths: list[str] = []
    if contact_sheet:
        for idx_f, ir_f in enumerate(range(start_f, end_f + 1)):
            pair_list = [(v, Path(rendered_by_view[v][idx_f])) for v in views]
            sheet_file = views_root / f"contact_sheet_frame_{ir_f:06d}.png"
            build_contact_sheet(pair_list, sheet_file)
            sheet_paths.append(str(sheet_file))

    result_payload: dict[str, object] = {
        "status": "ok",
        "mode": "preview",
        "views": views,
        "frames": validated_slice,
        "outputs": rendered_by_view,
        "warnings": [w.to_dict() for w in base_compiled.warnings],
    }
    if sheet_paths:
        result_payload["contact_sheet"] = sheet_paths[0] if len(sheet_paths) == 1 else sheet_paths
    return 0, None, result_payload
