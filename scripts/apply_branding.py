"""Idempotent branding synchronizer (Section 18.4).

Reads `packages/engine_ir/src/engine_ir/branding.json` and updates:
  - `packages/*/pyproject.toml` distribution names, dependencies, and CLI entry point
  - `docs/templates/*.md` -> `README.md` and `docs/*.md`
  - `.github/workflows/ci.yml` workflow name

Usage:
  python scripts/apply_branding.py
  python scripts/apply_branding.py --check
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys


def get_repo_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_branding(repo_root: str) -> dict:
    b_path = os.path.join(repo_root, "packages", "engine_ir", "src", "engine_ir", "branding.json")
    with open(b_path, "r", encoding="utf-8") as f:
        return json.load(f)


def render_template_text(tpl: str, brand: dict) -> str:
    domain_val = brand.get("domain") or "unassigned"
    out = tpl.replace("{{NAME}}", str(brand["name"]))
    out = out.replace("{{SLUG}}", str(brand["slug"]))
    out = out.replace("{{CLI}}", str(brand["cli_command"]))
    out = out.replace("{{DOMAIN}}", str(domain_val))
    return out


def compute_expected_files(repo_root: str, brand: dict) -> dict[str, str]:
    dist = str(brand["dist_prefix"])
    cli = str(brand["cli_command"])
    name = str(brand["name"])
    expected: dict[str, str] = {}

    ir_toml = os.path.join(repo_root, "packages", "engine_ir", "pyproject.toml")
    with open(ir_toml, "r", encoding="utf-8") as f:
        s = f.read()
    s = re.sub(r'(?m)^name = "[^"]+"', f'name = "{dist}-ir"', s, count=1)
    expected[ir_toml] = s

    core_toml = os.path.join(repo_root, "packages", "engine_core", "pyproject.toml")
    with open(core_toml, "r", encoding="utf-8") as f:
        s = f.read()
    s = re.sub(r'(?m)^name = "[^"]+"', f'name = "{dist}-core"', s, count=1)
    s = re.sub(r'(?m)^    "[^"]+-ir([^"]*)",', rf'    "{dist}-ir\1",', s, count=1)
    s = re.sub(r'(?m)^    "[^"]+-geometry([^"]*)",', rf'    "{dist}-geometry\1",', s, count=1)
    s = re.sub(
        r'(?ms)(\[project\.scripts\]\n)[^\n]+ = "engine_core\.cli:main"',
        rf'\1{cli} = "engine_core.cli:main"',
        s,
        count=1,
    )
    expected[core_toml] = s

    bl_toml = os.path.join(repo_root, "packages", "engine_blender", "pyproject.toml")
    with open(bl_toml, "r", encoding="utf-8") as f:
        s = f.read()
    s = re.sub(r'(?m)^name = "[^"]+"', f'name = "{dist}-blender"', s, count=1)
    expected[bl_toml] = s

    geom_toml = os.path.join(repo_root, "packages", "engine_geometry", "pyproject.toml")
    if os.path.isfile(geom_toml):
        with open(geom_toml, "r", encoding="utf-8") as f:
            s = f.read()
        s = re.sub(r'(?m)^name = "[^"]+"', f'name = "{dist}-geometry"', s, count=1)
        expected[geom_toml] = s

    tpl_dir = os.path.join(repo_root, "docs", "templates")
    for fn in sorted(os.listdir(tpl_dir)):
        if not fn.endswith(".md"):
            continue
        with open(os.path.join(tpl_dir, fn), "r", encoding="utf-8") as f:
            rendered = render_template_text(f.read(), brand)
        if fn == "README.md":
            expected[os.path.join(repo_root, "README.md")] = rendered
        else:
            expected[os.path.join(repo_root, "docs", fn)] = rendered

    ci_path = os.path.join(repo_root, ".github", "workflows", "ci.yml")
    if os.path.isfile(ci_path):
        env_prefix = str(brand["env_prefix"])
        with open(ci_path, "r", encoding="utf-8") as f:
            ci_s = f.read()
        ci_s = re.sub(r"(?m)^name: .+$", f"name: {name} CI", ci_s, count=1)
        ci_s = re.sub(r"\b[A-Z0-9_]+_BLENDER_BIN\b", f"{env_prefix}_BLENDER_BIN", ci_s)
        expected[ci_path] = ci_s

    return expected


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Apply or check single-source branding across repo files.")
    p.add_argument("--check", action="store_true", help="Exit non-zero if any generated file is out of date.")
    args = p.parse_args(argv)

    repo_root = get_repo_root()
    brand = load_branding(repo_root)
    expected = compute_expected_files(repo_root, brand)

    stale: list[str] = []
    for path, content in expected.items():
        current = None
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8") as f:
                current = f.read()
        if current != content:
            stale.append(os.path.relpath(path, repo_root))
            if not args.check:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8", newline="\n") as f:
                    f.write(content)

    if args.check and stale:
        print(f"Out-of-date branded files: {', '.join(stale)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
