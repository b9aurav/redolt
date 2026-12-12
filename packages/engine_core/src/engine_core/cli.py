"""CLI entry point for config checking, compilation, preview, and rendering."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from engine_ir.branding import BRAND, env

from .compile import compile_file
from .errors import Stage1Error
from .executor import format_executor_error, run_blender_executor, validate_frames_slice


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
        if cmd_name == "compile":
            p.add_argument("-o", "--out", default=None, help="Output IR JSON path")
        elif cmd_name in ("preview", "render"):
            p.add_argument("--out", default=None, help="Base output directory (default: project root)")
            p.add_argument("--frames", default=None, help="Inclusive IR frame slice A-B")
            p.add_argument("--ir", default=None, help="Optional path to save compiled IR JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    cfg_path = Path(args.config)
    root_override = env("PROJECT_ROOT")
    project_root = Path(root_override).resolve() if root_override else cfg_path.resolve().parent

    try:
        result = compile_file(cfg_path, project_root=project_root)
        frames_arg: str | None = None
        if args.command in ("preview", "render") and args.frames is not None:
            frames_arg = validate_frames_slice(
                args.frames,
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
            print(json.dumps({"status": "ok", "ir": str(out_path)}, sort_keys=True))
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
