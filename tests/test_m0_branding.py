"""M0 branding & rename tests (Section 18.5)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_apply_branding_check_passes_on_clean_tree() -> None:
    script = os.path.join(REPO_ROOT, "scripts", "apply_branding.py")
    res = subprocess.run([sys.executable, script, "--check"], cwd=REPO_ROOT, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


def test_rename_workflow_in_temp_copy(tmp_path: Path | None = None) -> None:
    cleanup_dir = None
    if tmp_path is None:
        cleanup_dir = tempfile.mkdtemp(prefix="m0_rename_")
        tmp_path = Path(cleanup_dir)

    try:
        temp_repo = tmp_path / "renamed_repo"
        shutil.copytree(
            REPO_ROOT,
            temp_repo,
            ignore=shutil.ignore_patterns(".git", "__pycache__", "*.egg-info", ".pytest_cache"),
        )

        b_path = temp_repo / "packages" / "engine_ir" / "src" / "engine_ir" / "branding.json"
        b_data = json.loads(b_path.read_text(encoding="utf-8"))
        b_data["name"] = "MotionForge"
        b_data["slug"] = "motionforge"
        b_data["cli_command"] = "mforge"
        b_data["dist_prefix"] = "motionforge"
        b_data["env_prefix"] = "MOTIONFORGE"
        b_path.write_text(json.dumps(b_data, indent=2) + "\n", encoding="utf-8")

        script = temp_repo / "scripts" / "apply_branding.py"
        subprocess.run([sys.executable, str(script)], cwd=str(temp_repo), check=True)
        subprocess.run([sys.executable, str(script)], cwd=str(temp_repo), check=True)
        subprocess.run([sys.executable, str(script), "--check"], cwd=str(temp_repo), check=True)

        env_vars = os.environ.copy()
        env_vars["PYTHONPATH"] = os.pathsep.join(
            [
                str(temp_repo / "packages" / "engine_ir" / "src"),
                str(temp_repo / "packages" / "engine_core" / "src"),
            ]
        )
        help_res = subprocess.run(
            [sys.executable, "-m", "engine_core.cli", "--help"],
            cwd=str(temp_repo),
            env=env_vars,
            capture_output=True,
            text=True,
            check=True,
        )
        assert "mforge" in help_res.stdout
        assert "MotionForge" in help_res.stdout
        assert "ENGINE" not in help_res.stdout

        # Run all M0 tests inside the renamed copy
        runner_code = (
            "import sys; sys.path.insert(0, 'tests'); "
            "import test_m0_ir_schema as t1, test_m0_boundaries as t2; "
            "t1.test_section_6_example_ir_validates(); "
            "t2.test_stage1_never_imports_bpy(); "
            "t2.test_stage2_uses_only_stdlib_and_bpy(); "
            "t2.test_stage2_registry_covers_ir_schema_and_capabilities(); "
            "t2.test_no_hardcoded_brand_name_in_packages()"
        )
        sub_res = subprocess.run(
            [sys.executable, "-c", runner_code],
            cwd=str(temp_repo),
            env=env_vars,
            capture_output=True,
            text=True,
        )
        assert sub_res.returncode == 0, sub_res.stdout + "\n" + sub_res.stderr
    finally:
        if cleanup_dir:
            shutil.rmtree(cleanup_dir, ignore_errors=True)
