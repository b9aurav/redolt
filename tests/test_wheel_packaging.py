"""Regression tests ensuring core wheels bundle and load all non-Python runtime assets."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import zipfile

REPO_ROOT = Path(__file__).resolve().parent.parent


def _iter_package_non_py_assets(pkg_src_dir: Path) -> set[str]:
    assets: set[str] = set()
    for path in pkg_src_dir.rglob("*"):
        if not path.is_file():
            continue
        if "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        if path.suffix != ".py":
            assets.add(path.relative_to(pkg_src_dir.parent).as_posix())
    return assets


def _build_core_wheels(wheel_dir: Path) -> dict[str, Path]:
    pkg_dirs = [
        REPO_ROOT / "packages" / "engine_ir",
        REPO_ROOT / "packages" / "engine_geometry",
        REPO_ROOT / "packages" / "engine_core",
    ]
    res = subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "wheel",
            "--no-deps",
            "--no-build-isolation",
            "-w",
            str(wheel_dir),
            *[str(p) for p in pkg_dirs],
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"pip wheel failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"

    wheels: dict[str, Path] = {}
    for whl in wheel_dir.glob("*.whl"):
        name = whl.name.lower()
        if name.endswith(".whl"):
            if "-ir-" in name or "_ir-" in name:
                wheels["engine_ir"] = whl
            elif "-geometry-" in name or "_geometry-" in name:
                wheels["engine_geometry"] = whl
            elif "-core-" in name or "_core-" in name:
                wheels["engine_core"] = whl
    assert set(wheels.keys()) == {"engine_ir", "engine_geometry", "engine_core"}, f"Missing wheels: {list(wheel_dir.glob('*.whl'))}"
    return wheels


def test_capabilities_manifest_matches_packaged_copy() -> None:
    repo_caps = sorted((REPO_ROOT / "capabilities").glob("*.json"))
    pkg_caps_dir = REPO_ROOT / "packages" / "engine_core" / "src" / "engine_core" / "data" / "capabilities"
    assert repo_caps, "Expected capabilities/*.json manifests at repo root"
    pkg_caps = sorted(pkg_caps_dir.glob("*.json"))
    assert [p.name for p in repo_caps] == [p.name for p in pkg_caps]
    for repo_file, pkg_file in zip(repo_caps, pkg_caps):
        assert pkg_file.read_text(encoding="utf-8") == repo_file.read_text(encoding="utf-8"), (
            f"{pkg_file} is out of sync with {repo_file}"
        )


def test_core_wheels_include_all_runtime_assets_and_run_clean_room(tmp_path: Path) -> None:
    wheel_dir = tmp_path / "wheels"
    wheel_dir.mkdir()
    wheels = _build_core_wheels(wheel_dir)

    expected_core_assets = {
        "engine_core/data/colors.json",
        "engine_core/data/constants.json",
        "engine_core/data/easings.json",
        "engine_core/data/light_presets.json",
        "engine_core/data/material_presets.json",
        "engine_core/data/model_limits.json",
        "engine_core/data/capabilities/blender.json",
        "engine_core/data/capabilities/threejs.json",
        "engine_core/builtin_models/bottle.model.yaml",
        "engine_core/builtin_models/device_body.model.yaml",
        "engine_core/builtin_models/gear.model.yaml",
        "engine_core/builtin_models/pedestal.model.yaml",
        "engine_core/schema/model.schema.json",
    }
    discovered_core_assets = _iter_package_non_py_assets(
        REPO_ROOT / "packages" / "engine_core" / "src" / "engine_core"
    )
    assert expected_core_assets.issubset(discovered_core_assets)

    with zipfile.ZipFile(wheels["engine_core"], "r") as zf:
        core_names = set(zf.namelist())
    missing_core = sorted(discovered_core_assets - core_names)
    assert not missing_core, f"Missing runtime assets in engine_core wheel: {missing_core}"

    discovered_ir_assets = _iter_package_non_py_assets(
        REPO_ROOT / "packages" / "engine_ir" / "src" / "engine_ir"
    )
    assert "engine_ir/branding.json" in discovered_ir_assets
    with zipfile.ZipFile(wheels["engine_ir"], "r") as zf:
        ir_names = set(zf.namelist())
    missing_ir = sorted(discovered_ir_assets - ir_names)
    assert not missing_ir, f"Missing runtime assets in engine_ir wheel: {missing_ir}"

    # Extract wheels into an isolated site-packages outside REPO_ROOT and verify runtime loading.
    site_packages = tmp_path / "site-packages"
    site_packages.mkdir()
    for whl in wheels.values():
        with zipfile.ZipFile(whl, "r") as zf:
            zf.extractall(site_packages)

    probe_script = (
        "import pathlib, sys\n"
        f"sp = pathlib.Path({str(site_packages)!r}).resolve()\n"
        f"repo = pathlib.Path({str(REPO_ROOT)!r}).resolve()\n"
        "sys.path = [str(sp)] + [\n"
        "    p for p in sys.path\n"
        "    if p and not pathlib.Path(p).resolve().is_relative_to(repo)\n"
        "]\n"
        "import engine_ir, engine_geometry, engine_core\n"
        "import engine_core.cli as cli\n"
        "from engine_core.compile import compile_text\n"
        "from engine_core.data import (\n"
        "    get_capabilities, get_colors_table, get_constants,\n"
        "    get_easings_table, get_light_presets, get_material_presets,\n"
        ")\n"
        "from engine_core.models import load_model_limits\n"
        "from engine_core.web_export import export_web_bundle\n"
        "assert pathlib.Path(engine_core.__file__).resolve().is_relative_to(sp)\n"
        "assert pathlib.Path(engine_ir.__file__).resolve().is_relative_to(sp)\n"
        "assert pathlib.Path(engine_geometry.__file__).resolve().is_relative_to(sp)\n"
        "assert get_constants()['limits']['max_objects'] > 0\n"
        "assert 'white' in get_colors_table()\n"
        "assert 'linear' in get_easings_table()['canonical']\n"
        "assert 'studio_soft' in get_light_presets()\n"
        "assert get_material_presets()\n"
        "assert get_capabilities('blender')['target'] == 'blender'\n"
        "assert get_capabilities('threejs')['target'] == 'threejs'\n"
        "assert load_model_limits()['model_file_max_bytes'] > 0\n"
        "scene = (\n"
        "    'video: {length: 1s, fps: 24, size: 640x480, quality: low, seed: 1}\\n'\n"
        "    'objects: {ped: {use: builtin:pedestal, position: center}}\\n'\n"
        "    'camera: {view: three_quarter, shot: medium, fit: box, look_at: ped}\\n'\n"
        "    'output: out.mp4\\n'\n"
        ")\n"
        "for tgt in ('blender', 'threejs'):\n"
        "    out = compile_text(scene, target=tgt)\n"
        "    assert out.ir.objects\n"
        "scene_file = pathlib.Path('scene.yaml')\n"
        "scene_file.write_text(scene, encoding='utf-8')\n"
        "assert cli.main(['check', str(scene_file), '--verify-geometry', '--json']) == 0\n"
        "web_res = export_web_bundle(scene_file, pathlib.Path('web_out'), include_player=False)\n"
        "assert web_res.ir_path.is_file()\n"
        "assert web_res.mesh_files\n"
    )
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    run_res = subprocess.run(
        [sys.executable, "-c", probe_script],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert run_res.returncode == 0, f"Clean-room wheel execution failed:\nSTDOUT:\n{run_res.stdout}\nSTDERR:\n{run_res.stderr}"
