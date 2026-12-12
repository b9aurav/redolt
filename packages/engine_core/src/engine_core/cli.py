"""CLI entry point for config checking, compilation, preview, and rendering."""

from __future__ import annotations

import argparse
from engine_ir.branding import BRAND


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=BRAND.cli_command,
        description=f"{BRAND.name} — {BRAND.tagline}",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    for cmd_name in ("check", "compile", "preview", "render"):
        p = sub.add_parser(cmd_name)
        p.add_argument("config", help="Path to YAML/JSON configuration file")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    parser.parse_args(argv)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
