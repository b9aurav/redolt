"""CLI entry point for config checking, compilation, preview, and rendering."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

from engine_ir.branding import BRAND, env

from .compile import compile_file
from .errors import Stage1Error


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=BRAND.cli_command,
        description=f"{BRAND.name} — {BRAND.tagline}",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    for cmd_name in ("check", "compile", "preview", "render"):
        p = sub.add_parser(cmd_name)
        p.add_argument("config", help="Path to YAML/JSON configuration file")
        p.add_argument("--json", action="store_true", help="Emit diagnostics as JSON")
        if cmd_name == "compile":
            p.add_argument("-o", "--out", default=None, help="Output IR JSON path")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    cfg_path = Path(args.config)
    root_override = env("PROJECT_ROOT")
    project_root = Path(root_override) if root_override else cfg_path.resolve().parent
    try:
        result = compile_file(cfg_path, project_root=project_root)
    except Stage1Error as exc:
        if args.json:
            print(exc.to_json(), file=sys.stderr)
        else:
            print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:  # pragma: no cover
        print(f"Internal error: {exc}", file=sys.stderr)
        return 2

    for warn in result.warnings:
        print(warn.format_human(), file=sys.stderr)

    if args.command == "compile":
        out_path = Path(args.out) if args.out else cfg_path.with_suffix(".ir.json")
        out_path.write_text(result.ir_json, encoding="utf-8", newline="\n")
        if not args.json:
            print(f"Wrote {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
