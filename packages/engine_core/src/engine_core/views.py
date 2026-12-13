"""Diagnostic multi-view preview rendering and contact sheet stitching (Section 27.3)."""

from __future__ import annotations

import json
import math
from pathlib import Path
import shutil
import tempfile

from .compile import compile_file
from .errors import SourceLocation, Stage1Diagnostic, Stage1Error, suggest_near_match
from .executor import format_executor_error, run_blender_executor, validate_frames_slice
from .layout import TOP_CAMERA_ROTATION_EULER, VIEW_DIRECTIONS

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


def _with_temporary_diagnostic_camera(base_ir_json: str, view_name: str, dist_ref: float, target_pt: tuple[float, float, float]) -> str:
    """Injects temporary diagnostic camera node(s) into a compiled IR for `view_name` (Section 27.3)."""
    ir_dict = json.loads(base_ir_json)
    diag_cam_id = f"diag_{view_name}"
    diag_tgt_id = f"{diag_cam_id}.target"

    if view_name == "top":
        cam_loc = [round(target_pt[0], 6), round(target_pt[1], 6), round(target_pt[2] + dist_ref, 6)]
        track_to = None
        rot_euler = list(TOP_CAMERA_ROTATION_EULER)
    else:
        vx, vy, vz = VIEW_DIRECTIONS[view_name]
        el_rad = math.radians(15.0)
        cos_el = math.cos(el_rad)
        sin_el = math.sin(el_rad)
        cam_loc = [
            round(target_pt[0] + dist_ref * (vx * cos_el), 6),
            round(target_pt[1] + dist_ref * (vy * cos_el), 6),
            round(target_pt[2] + dist_ref * (vz * cos_el + sin_el), 6),
        ]
        track_to = diag_tgt_id
        rot_euler = [0.0, 0.0, 0.0]

    first_src = ir_dict["objects"][0]["src"]
    lens_mm = 50.0
    sensor_mm = 36.0
    if isinstance(ir_dict.get("camera"), dict):
        lens_mm = float(ir_dict["camera"]["lens_mm"])
        sensor_mm = float(ir_dict["camera"]["sensor_width_mm"])
    else:
        for obj in ir_dict["objects"]:
            if obj["geometry"]["kind"] == "camera":
                lens_mm = float(obj["geometry"]["lens_mm"])
                sensor_mm = float(obj["geometry"]["sensor_width_mm"])
                break

    ir_dict.pop("camera", None)
    if track_to is not None:
        ir_dict["objects"].append(
            {
                "id": diag_tgt_id,
                "src": first_src,
                "parent": None,
                "attach": None,
                "pivot": None,
                "geometry": {"kind": "group"},
                "material": None,
                "deform": {},
                "transform": {
                    "location": [round(target_pt[0], 6), round(target_pt[1], 6), round(target_pt[2], 6)],
                    "rotation_euler": [0.0, 0.0, 0.0],
                    "rotation_order": "XYZ",
                    "scale": [1.0, 1.0, 1.0],
                },
            }
        )
    ir_dict["objects"].append(
        {
            "id": diag_cam_id,
            "src": first_src,
            "parent": None,
            "attach": None,
            "pivot": None,
            "geometry": {
                "kind": "camera",
                "lens_mm": lens_mm,
                "sensor_width_mm": sensor_mm,
                "dof": None,
            },
            "track_to": track_to,
            "material": None,
            "deform": {},
            "transform": {
                "location": cam_loc,
                "rotation_euler": rot_euler,
                "rotation_order": "XYZ",
                "scale": [1.0, 1.0, 1.0],
            },
        }
    )
    frame_start = int(ir_dict["video"]["frame_start"])
    ir_dict["cuts"] = [{"frame": frame_start, "camera": diag_cam_id}]
    feats = set(ir_dict.get("features", []))
    feats.update({"camera_nodes", "camera_cuts"})
    ir_dict["features"] = sorted(feats)
    ir_dict["ir_version"] = "0.2.0"
    return json.dumps(ir_dict, sort_keys=True)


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
    """Compiles and renders each requested diagnostic view using temporary camera nodes (Section 27.3)."""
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

    # Compute reference distance and target from base compiled camera
    base_dict = json.loads(base_compiled.ir_json)
    if isinstance(base_dict.get("camera"), dict):
        cloc = base_dict["camera"]["location"]
        tloc = base_dict["camera"]["look_at"]
    else:
        nodes_by_id = {n["id"]: n for n in base_dict["objects"]}
        first_cam = next(n for n in base_dict["objects"] if n["geometry"]["kind"] == "camera")
        cloc = first_cam["transform"]["location"]
        t_id = first_cam.get("track_to")
        tloc = nodes_by_id[t_id]["transform"]["location"] if t_id and t_id in nodes_by_id else [0.0, 0.0, 0.0]

    target_pt = (float(tloc[0]), float(tloc[1]), float(tloc[2]))
    dist_ref = math.sqrt(sum((float(cloc[i]) - target_pt[i]) ** 2 for i in range(3)))
    if dist_ref <= 1e-6:
        dist_ref = 5.0

    views_root = out_dir / "views"
    views_root.mkdir(parents=True, exist_ok=True)

    rendered_by_view: dict[str, list[str]] = {}
    with tempfile.TemporaryDirectory(prefix="engine_views_") as tmp_dir:
        tmp_base = Path(tmp_dir)
        for view_name in views:
            variant_ir_json = _with_temporary_diagnostic_camera(
                base_compiled.ir_json,
                view_name,
                dist_ref=dist_ref,
                target_pt=target_pt,
            )
            stage_out = tmp_base / view_name
            rc, err_payload, _stdout, _stderr = run_blender_executor(
                variant_ir_json,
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
