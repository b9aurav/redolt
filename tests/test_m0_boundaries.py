"""M0 architectural boundary & CI checks (Sections 2, 12, 16, 18.5)."""

from __future__ import annotations

import ast
import json
import os
import sys
from typing import get_args

from engine_ir.branding import BRAND
from engine_ir.models import ChannelName
from engine_ir.schema import get_ir_json_schema

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BLENDER_SRC = os.path.join(REPO_ROOT, "packages", "engine_blender", "src")
if BLENDER_SRC not in sys.path:
    sys.path.insert(0, BLENDER_SRC)

from engine_blender.build.registry import SUPPORTED_CHANNELS, SUPPORTED_GEOMETRY_KINDS


def _iter_py_files(subdir: str) -> list[str]:
    base = os.path.join(REPO_ROOT, subdir)
    found: list[str] = []
    for root, _, files in os.walk(base):
        for fn in files:
            if fn.endswith(".py"):
                found.append(os.path.join(root, fn))
    return sorted(found)


def test_stage1_never_imports_bpy() -> None:
    for pkg in ("packages/engine_ir", "packages/engine_core"):
        for py_path in _iter_py_files(pkg):
            with open(py_path, "r", encoding="utf-8") as f:
                tree = ast.parse(f.read(), filename=py_path)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        assert alias.name != "bpy" and not alias.name.startswith("bpy."), py_path
                elif isinstance(node, ast.ImportFrom) and node.module:
                    assert node.module != "bpy" and not node.module.startswith("bpy."), py_path


def test_stage2_uses_only_stdlib_and_bpy() -> None:
    stdlib_names = set(sys.stdlib_module_names)
    allowed = stdlib_names | {"bpy", "mathutils", "bmesh", "engine_blender"}
    for py_path in _iter_py_files("packages/engine_blender"):
        with open(py_path, "r", encoding="utf-8") as f:
            tree = ast.parse(f.read(), filename=py_path)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    assert top in allowed, f"{py_path} imports disallowed module {top}"
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top = node.module.split(".")[0]
                assert top in allowed, f"{py_path} imports disallowed module {top}"


def test_stage2_registry_covers_ir_schema_and_capabilities() -> None:
    schema = get_ir_json_schema()
    defs = schema.get("$defs", {})
    geom_kinds = set()
    for g_def_name in ("GroupGeometry", "PrimitiveGeometry", "AssetGeometry"):
        kind_schema = defs[g_def_name]["properties"]["kind"]
        if "enum" in kind_schema:
            geom_kinds.update(kind_schema["enum"])
        elif "const" in kind_schema:
            geom_kinds.add(kind_schema["const"])
        else:
            raise AssertionError(f"{g_def_name}.properties.kind missing 'enum' or 'const': {kind_schema}")

    assert set(SUPPORTED_GEOMETRY_KINDS) == geom_kinds
    assert set(SUPPORTED_CHANNELS) == set(get_args(ChannelName))

    with open(os.path.join(REPO_ROOT, "capabilities", "blender.json"), "r", encoding="utf-8") as f:
        caps = json.load(f)
    assert set(caps["geometry_kinds"]) == set(SUPPORTED_GEOMETRY_KINDS)
    assert set(caps["channels"]) == set(SUPPORTED_CHANNELS)


def test_no_hardcoded_brand_name_in_packages() -> None:
    import re
    forbidden = {"ENGINE", BRAND.name}
    for py_path in _iter_py_files("packages"):
        with open(py_path, "r", encoding="utf-8") as f:
            src = f.read()
        for token in forbidden:
            pat = re.compile(rf"\b{re.escape(token)}\b")
            assert not pat.search(src), f"Forbidden hardcoded brand token {token!r} in {py_path}"
