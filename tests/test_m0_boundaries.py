"""M0 architecture boundary and registry tests (Section 2 & Section 15)."""

from __future__ import annotations

from pathlib import Path
import re
import sys

REPO_ROOT = Path(__file__).resolve().parent.parent
BLENDER_SRC = REPO_ROOT / "packages" / "engine_blender" / "src"
if str(BLENDER_SRC) not in sys.path:
    sys.path.insert(0, str(BLENDER_SRC))

from engine_blender.build.registry import SUPPORTED_CHANNELS, SUPPORTED_GEOMETRY_KINDS
from engine_ir.schema import get_ir_json_schema


def _iter_python_files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*.py") if "__pycache__" not in p.parts)


def test_stage1_never_imports_bpy() -> None:
    pattern = re.compile(r"^\s*(?:import|from)\s+bpy(?:\b|\.)")
    offenders: list[str] = []
    for pkg_name in ("engine_ir", "engine_core"):
        pkg_dir = REPO_ROOT / "packages" / pkg_name
        for py_file in _iter_python_files(pkg_dir):
            for lineno, line in enumerate(py_file.read_text(encoding="utf-8").splitlines(), start=1):
                if pattern.match(line):
                    offenders.append(f"{py_file.relative_to(REPO_ROOT)}:{lineno}: {line}")
    assert not offenders, "Forbidden bpy import in Stage 1:\n" + "\n".join(offenders)


def test_stage2_uses_only_stdlib_and_bpy() -> None:
    blender_pkg = REPO_ROOT / "packages" / "engine_blender"
    forbidden = ("pydantic", "engine_ir", "engine_core", "ruamel", "numpy")
    violations: list[str] = []
    for py_file in _iter_python_files(blender_pkg):
        for lineno, line in enumerate(py_file.read_text(encoding="utf-8").splitlines(), start=1):
            stripped = line.strip()
            if stripped.startswith("import ") or stripped.startswith("from "):
                for mod in forbidden:
                    if re.search(rf"\b{re.escape(mod)}\b", stripped):
                        violations.append(f"{py_file.relative_to(REPO_ROOT)}:{lineno}: {line}")
    assert not violations, "Forbidden external/Stage-1 import in engine_blender:\n" + "\n".join(violations)


def test_stage2_registry_covers_ir_schema_and_capabilities() -> None:
    schema = get_ir_json_schema()
    defs = schema.get("$defs", {})
    geom_kinds = set()
    for g_def_name in (
        "GroupGeometry",
        "PrimitiveGeometry",
        "AssetGeometry",
        "CameraGeometry",
        "TextGeometry",
        "MeshRecipeGeometry",
        "DecalGeometry",
        "BooleanGeometry",
        "ExtrudeGeometryIR",
        "LatheGeometryIR",
        "MeshGeometryIR",
        "CsgGeometryIR",
        "SdfGeometryIR",
    ):
        kind_schema = defs[g_def_name]["properties"]["kind"]
        if "enum" in kind_schema:
            geom_kinds.update(kind_schema["enum"])
        elif "const" in kind_schema:
            geom_kinds.add(kind_schema["const"])
        else:
            raise AssertionError(f"{g_def_name}.properties.kind missing 'enum' or 'const': {kind_schema}")

    assert set(SUPPORTED_GEOMETRY_KINDS) == geom_kinds

    channel_schema = defs["TrackTargetIR"]["properties"]["channel"]
    if "enum" in channel_schema:
        channel_enum = set(channel_schema["enum"])
    else:
        channel_enum = set()
        for alt in channel_schema.get("anyOf", []):
            if "enum" in alt:
                channel_enum.update(alt["enum"])
    assert set(SUPPORTED_CHANNELS) == channel_enum


def test_no_hardcoded_brand_name_in_packages() -> None:
    pattern = re.compile(r"\bENGINE\b")
    hits: list[str] = []
    for pkg_dir in sorted((REPO_ROOT / "packages").glob("*")):
        for py_file in _iter_python_files(pkg_dir):
            for lineno, line in enumerate(py_file.read_text(encoding="utf-8").splitlines(), start=1):
                if pattern.search(line):
                    hits.append(f"{py_file.relative_to(REPO_ROOT)}:{lineno}: {line}")
    assert not hits, "Found hard-coded 'ENGINE' in packages:\n" + "\n".join(hits)
