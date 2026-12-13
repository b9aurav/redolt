"""CLI entry point for config checking, compilation, preview, rendering, assets, and IR migration."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys

from engine_ir.branding import BRAND, env
from engine_ir.migrate import IRMigrationError, migrate_ir_file

from .compile import compile_file
from .errors import SourceLocation, Stage1Diagnostic, Stage1Error
from .executor import format_executor_error, run_blender_executor, validate_frames_slice
from .lock import verify_layout_lock, write_layout_lock
from .views import parse_views_arg, render_diagnostic_views

REPO_ROOT = Path(__file__).resolve().parents[4]
INSPECT_ASSET_SCRIPT = REPO_ROOT / "packages" / "engine_blender" / "src" / "engine_blender" / "tools" / "inspect_asset.py"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=BRAND.cli_command,
        description=f"{BRAND.name} — {BRAND.tagline}",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    for cmd_name in ("check", "compile", "preview", "render"):
        p = sub.add_parser(cmd_name)
        p.add_argument("config", help="Path to YAML/JSON configuration file")
        p.add_argument("--json", action="store_true", help="Emit diagnostics and results as JSON")
        if cmd_name == "check":
            p.add_argument("--write-lock", default=None, help="Write static layout lock file (e.g. layout.lock.json)")
            p.add_argument("--lock", default=None, help="Verify compiled layout against an existing lock file")
            p.add_argument(
                "--lock-tracks",
                action="store_true",
                help="Include tracks (ids, channels, keys) in layout lock write/check",
            )
        elif cmd_name == "compile":
            p.add_argument("-o", "--out", default=None, help="Output IR JSON path")
        elif cmd_name in ("preview", "render"):
            p.add_argument("--out", default=None, help="Base output directory (default: project root)")
            p.add_argument("--frames", default=None, help="Inclusive IR frame slice A-B")
            p.add_argument("--frame", type=int, default=None, help="Single 0-based IR frame N (shortcut for --frames N-N)")
            p.add_argument("--greybox", action="store_true", help="Render with neutral gray lighting and materials (preview only)")
            p.add_argument(
                "--views",
                nargs="?",
                const="front,back,left,right,top,three_quarter",
                default=None,
                help="Render diagnostic views (default: front,back,left,right,top,three_quarter)",
            )
            p.add_argument(
                "--contact-sheet",
                action="store_true",
                help="Join diagnostic view renders into a labeled contact sheet PNG (preview only)",
            )
            p.add_argument("--ir", default=None, help="Optional path to save compiled IR JSON")

    p_assets = sub.add_parser("assets", help="Asset inspection and sidecar commands")
    assets_sub = p_assets.add_subparsers(dest="assets_command", required=True)
    p_add = assets_sub.add_parser("add", help="Inspect an asset in Blender and write `<asset>.assetinfo.json`")
    p_add.add_argument("asset_file", help="Path to .glb or .blend asset file")
    p_add.add_argument("--blender-bin", default=None, help="Override Blender executable path")
    p_add.add_argument("--json", action="store_true", help="Emit result as JSON")

    p_mig = sub.add_parser("migrate-ir", help="Upgrade an older scene_ir.json file")
    p_mig.add_argument("ir_file", help="Path to existing scene_ir.json file")
    p_mig.add_argument("-o", "--out", default=None, help="Output path (defaults to overwriting input file)")
    p_mig.add_argument("--to", default="0.2.0", help="Target IR version (default: 0.2.0)")
    p_mig.add_argument("--json", action="store_true", help="Emit diagnostics and results as JSON")
    return parser


def _handle_assets_add(args: argparse.Namespace) -> int:
    asset_path = Path(args.asset_file).resolve()
    loc = SourceLocation(file=str(asset_path), line=1, column=1, yaml_path="assets.add")
    if not asset_path.is_file():
        err = Stage1Error([Stage1Diagnostic("E_ASSET_MISSING", f"Asset file not found: '{args.asset_file}'", loc)])
        print(err.to_json() if args.json else str(err), file=sys.stderr)
        return 1

    blender_bin = args.blender_bin or env("BLENDER_BIN")
    if not blender_bin:
        err = Stage1Error(
            [
                Stage1Diagnostic(
                    "E_SCHEMA",
                    "Blender binary not configured; set <PREFIX>_BLENDER_BIN or pass --blender-bin",
                    loc,
                )
            ]
        )
        print(err.to_json() if args.json else str(err), file=sys.stderr)
        return 1

    sidecar_path = asset_path.with_suffix(".assetinfo.json")
    cmd = [blender_bin, "--factory-startup", "-b", "-P", str(INSPECT_ASSET_SCRIPT), "--", str(asset_path)]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0 or not sidecar_path.is_file():
        err_payload = {
            "code": "X_ASSET_IMPORT_FAILED",
            "message": f"inspect_asset.py failed for '{asset_path}': {(proc.stderr or proc.stdout).strip()}",
            "src": loc.to_dict(),
            "hint": None,
        }
        print(json.dumps(err_payload, sort_keys=True) if args.json else err_payload["message"], file=sys.stderr)
        return 3

    if args.json:
        print(json.dumps({"status": "ok", "asset": str(asset_path), "sidecar": str(sidecar_path)}, sort_keys=True))
    else:
        print(f"Wrote sidecar -> {sidecar_path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "assets" and args.assets_command == "add":
        return _handle_assets_add(args)

    if args.command == "migrate-ir":
        src_ir = Path(args.ir_file)
        dst_ir = Path(args.out) if args.out else src_ir
        try:
            written, migrated = migrate_ir_file(src_ir, dst_path=dst_ir, target_version=args.to)
        except (OSError, json.JSONDecodeError, IRMigrationError) as exc:
            err = Stage1Error(
                [
                    Stage1Diagnostic(
                        "E_SCHEMA",
                        str(exc),
                        SourceLocation(file=str(src_ir), line=1, column=1, yaml_path="<root>"),
                    )
                ]
            )
            if args.json:
                print(err.to_json(), file=sys.stderr)
            else:
                print(str(err), file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps({"status": "ok", "ir": str(written), "ir_version": migrated["ir_version"]}, sort_keys=True))
        else:
            print(f"Migrated IR -> {written} ({migrated['ir_version']})")
        return 0

    cfg_path = Path(args.config)
    root_override = env("PROJECT_ROOT")
    project_root = Path(root_override).resolve() if root_override else cfg_path.resolve().parent

    try:
        if args.command == "check":
            if args.write_lock is not None and args.lock is not None:
                raise Stage1Error(
                    [
                        Stage1Diagnostic(
                            "E_SCHEMA",
                            "Cannot specify both --write-lock and --lock",
                            SourceLocation(file="<cli>", line=1, column=1, yaml_path="--lock"),
                        )
                    ]
                )
            if args.lock_tracks and args.write_lock is None and args.lock is None:
                raise Stage1Error(
                    [
                        Stage1Diagnostic(
                            "E_SCHEMA",
                            "--lock-tracks requires --write-lock or --lock",
                            SourceLocation(file="<cli>", line=1, column=1, yaml_path="--lock-tracks"),
                        )
                    ]
                )

        if args.command == "render":
            if args.greybox:
                raise Stage1Error(
                    [
                        Stage1Diagnostic(
                            "E_SCHEMA",
                            "--greybox is only supported with 'preview', not 'render'",
                            SourceLocation(file="<cli>", line=1, column=1, yaml_path="--greybox"),
                        )
                    ]
                )
            if args.views is not None or args.contact_sheet:
                raise Stage1Error(
                    [
                        Stage1Diagnostic(
                            "E_SCHEMA",
                            "--views and --contact-sheet are only supported with 'preview', not 'render'",
                            SourceLocation(file="<cli>", line=1, column=1, yaml_path="--views"),
                        )
                    ]
                )

        if args.command == "preview" and (args.views is not None or args.contact_sheet):
            views_list = parse_views_arg(args.views)
            out_dir = Path(args.out).resolve() if args.out else project_root
            rc, err_human, payload = render_diagnostic_views(
                cfg_path,
                project_root=project_root,
                out_dir=out_dir,
                views=views_list,
                frame=args.frame,
                frames=args.frames,
                greybox=bool(args.greybox),
                contact_sheet=bool(args.contact_sheet),
            )
            if rc != 0:
                if args.json:
                    print(json.dumps(payload, sort_keys=True), file=sys.stderr)
                else:
                    print(err_human, file=sys.stderr)
                return rc
            if args.json:
                print(json.dumps(payload, sort_keys=True))
            else:
                if "contact_sheet" in payload:
                    print(f"Rendered views ({', '.join(views_list)}) -> {payload['contact_sheet']}")
                else:
                    print(f"Rendered views ({', '.join(views_list)}) -> {out_dir / 'views'}")
            return 0

        result = compile_file(cfg_path, project_root=project_root)

        if args.command == "check":
            if args.write_lock is not None:
                lock_out = Path(args.write_lock)
                lock_payload = write_layout_lock(result.ir, lock_out, lock_tracks=bool(args.lock_tracks))
                if not args.json:
                    for warn in result.warnings:
                        print(warn.format_human(), file=sys.stderr)
                    print(f"Wrote layout lock -> {lock_out}")
                else:
                    print(
                        json.dumps(
                            {
                                "status": "ok",
                                "lock": str(lock_out),
                                "digest": lock_payload["digest"],
                                "triangles": result.triangle_totals,
                                "warnings": [w.to_dict() for w in result.warnings],
                            },
                            sort_keys=True,
                        )
                    )
                return 0

            if args.lock is not None:
                verify_layout_lock(result.ir, Path(args.lock), lock_tracks=bool(args.lock_tracks))

        frames_arg: str | None = None
        if args.command in ("preview", "render"):
            if args.frame is not None and args.frames is not None:
                raise Stage1Error(
                    [
                        Stage1Diagnostic(
                            "E_SCHEMA",
                            "Cannot specify both --frame and --frames",
                            SourceLocation(file="<cli>", line=1, column=1, yaml_path="--frame"),
                        )
                    ]
                )
            raw_slice = f"{args.frame}-{args.frame}" if args.frame is not None else args.frames
            if raw_slice is not None:
                frames_arg = validate_frames_slice(
                    raw_slice,
                    result.ir.output.frame_start,
                    result.ir.output.frame_end,
                )
    except Stage1Error as exc:
        if args.json:
            print(exc.to_json(), file=sys.stderr)
        else:
            print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:  # pragma: no cover
        if args.json:
            print(
                json.dumps({"code": "E_INTERNAL", "message": str(exc), "src": None, "hint": None}, sort_keys=True),
                file=sys.stderr,
            )
        else:
            print(f"Internal error: {exc}", file=sys.stderr)
        return 2

    if not args.json:
        for warn in result.warnings:
            print(warn.format_human(), file=sys.stderr)

    if args.command == "check":
        if args.json:
            print(
                json.dumps(
                    {
                        "status": "ok",
                        "triangles": result.triangle_totals,
                        "warnings": [w.to_dict() for w in result.warnings],
                    },
                    sort_keys=True,
                )
            )
        return 0

    if args.command == "compile":
        out_path = Path(args.out) if args.out else cfg_path.with_suffix(".ir.json")
        out_path.write_text(result.ir_json, encoding="utf-8", newline="\n")
        if args.json:
            print(
                json.dumps(
                    {
                        "status": "ok",
                        "ir": str(out_path),
                        "warnings": [w.to_dict() for w in result.warnings],
                    },
                    sort_keys=True,
                )
            )
        else:
            print(f"Wrote {out_path}")
        return 0

    mode = "preview" if args.command == "preview" else "final"
    out_dir = Path(args.out).resolve() if args.out else project_root
    ir_save = Path(args.ir).resolve() if args.ir else None

    rc, err_payload, _stdout, _stderr = run_blender_executor(
        result.ir_json,
        mode=mode,
        out_dir=out_dir,
        project_root=project_root,
        frames=frames_arg,
        greybox=bool(args.greybox),
        ir_save_path=ir_save,
    )
    if rc != 0:
        assert err_payload is not None
        print(format_executor_error(err_payload, as_json=args.json), file=sys.stderr)
        return 3

    target_rel = result.ir.output.path
    if frames_arg is not None and result.ir.output.format == "mp4":
        rendered_target = out_dir / Path(target_rel).with_suffix("")
    else:
        rendered_target = out_dir / target_rel

    if args.json:
        print(
            json.dumps(
                {
                    "status": "ok",
                    "mode": mode,
                    "output": str(rendered_target),
                    "warnings": [w.to_dict() for w in result.warnings],
                },
                sort_keys=True,
            )
        )
    else:
        print(f"Rendered ({mode}) -> {rendered_target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
