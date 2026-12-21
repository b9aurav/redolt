import json
from pathlib import Path
import shutil

import pytest

from engine_core.compile import compile_parsed
from engine_core.errors import Stage1Error
from engine_core.models import ModelError
from engine_core.parse import parse_config_text

REPO_ROOT = Path(__file__).resolve().parents[1]
PRELOAD_DIR = REPO_ROOT / "apps" / "studio" / "public" / "preload"


def _copy_audio_dial_project(tmp_path: Path) -> tuple[Path, str]:
    models_dir = tmp_path / "models"
    models_dir.mkdir(parents=True, exist_ok=True)
    for name in ("audio_dial.model.yaml", "audio_console.model.yaml"):
        shutil.copy2(PRELOAD_DIR / "models" / name, models_dir / name)
    scene_yaml = (PRELOAD_DIR / "audio_dial.yaml").read_text(encoding="utf-8")
    return tmp_path, scene_yaml


def test_model_yaml_override_changes_compiled_recipe_hash(tmp_path: Path):
    proj_dir, scene_yaml = _copy_audio_dial_project(tmp_path)

    parsed_base = parse_config_text(scene_yaml, file_label="audio_dial.yaml")
    out_base = compile_parsed(parsed_base, target="threejs", project_root=proj_dir, allow_preview_approximations=True)
    hashes_base = {
        obj["id"]: (obj.get("geometry") or {}).get("recipe_hash")
        for obj in json.loads(out_base.ir_json)["objects"]
        if (obj.get("geometry") or {}).get("kind") == "mesh_recipe"
    }

    dial_path = proj_dir / "models" / "audio_dial.model.yaml"
    orig_model = dial_path.read_text(encoding="utf-8")
    modified_model = orig_model.replace("default: 0.044", "default: 0.050")
    assert modified_model != orig_model
    dial_path.write_text(modified_model, encoding="utf-8")

    parsed_mod = parse_config_text(scene_yaml, file_label="audio_dial.yaml")
    out_mod = compile_parsed(parsed_mod, target="threejs", project_root=proj_dir, allow_preview_approximations=True)
    hashes_mod = {
        obj["id"]: (obj.get("geometry") or {}).get("recipe_hash")
        for obj in json.loads(out_mod.ir_json)["objects"]
        if (obj.get("geometry") or {}).get("kind") == "mesh_recipe"
    }

    assert any(
        oid.startswith("rotary_dial.") and hashes_mod.get(oid) != hashes_base.get(oid)
        for oid in hashes_base
    )


def test_model_yaml_syntax_error_reports_model_file_and_line(tmp_path: Path):
    proj_dir, scene_yaml = _copy_audio_dial_project(tmp_path)
    dial_path = proj_dir / "models" / "audio_dial.model.yaml"
    dial_path.write_text("model: audio_dial\nparams:\n  knob_radius: [1, 2\nparts: []\n", encoding="utf-8")

    parsed = parse_config_text(scene_yaml, file_label="audio_dial.yaml")
    with pytest.raises((Stage1Error, ModelError)) as exc_info:
        compile_parsed(parsed, target="threejs", project_root=proj_dir, allow_preview_approximations=True)

    err = exc_info.value
    if isinstance(err, Stage1Error):
        src = err.items[0].src
        assert "audio_dial.model.yaml" in str(src.file)
        assert int(src.line) >= 3
    else:
        assert isinstance(err.src, dict)
        assert "audio_dial.model.yaml" in str(err.src.get("file"))
        assert int(err.src.get("line", 0)) >= 3


def test_model_yaml_part_error_reports_model_file_and_line(tmp_path: Path):
    proj_dir, scene_yaml = _copy_audio_dial_project(tmp_path)
    dial_path = proj_dir / "models" / "audio_dial.model.yaml"
    orig_model = dial_path.read_text(encoding="utf-8")
    broken_model = orig_model.replace('"$dial_height"', '"$unknown_param_xyz"', 1)
    dial_path.write_text(broken_model, encoding="utf-8")

    parsed = parse_config_text(scene_yaml, file_label="audio_dial.yaml")
    with pytest.raises((Stage1Error, ModelError)) as exc_info:
        compile_parsed(parsed, target="threejs", project_root=proj_dir, allow_preview_approximations=True)

    err = exc_info.value
    if isinstance(err, Stage1Error):
        src = err.items[0].src
        assert "audio_dial.model.yaml" in str(src.file)
        assert int(src.line) > 1
    else:
        assert isinstance(err.src, dict)
        assert "audio_dial.model.yaml" in str(err.src.get("file"))
        assert int(err.src.get("line", 0)) > 1
