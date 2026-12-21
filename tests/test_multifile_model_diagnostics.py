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


def test_audio_console_parametric_deck_width_and_depth():
    from engine_core.spatial_checks import analyze_compiled_scene

    base_yaml = (PRELOAD_DIR / "audio_dial.yaml").read_text(encoding="utf-8")
    p_default = parse_config_text(base_yaml, file_label="audio_dial.yaml")
    out_default = compile_parsed(
        p_default, target="threejs", project_root=PRELOAD_DIR, allow_preview_approximations=True
    )
    sp_default = analyze_compiled_scene(
        json.loads(out_default.ir_json), raw_data=p_default.data, source_map=p_default.source_map
    )
    assert sp_default["warnings"] == []
    deck_default = next(o for o in sp_default["spatial_summary"]["objects"] if o["id"] == "console_deck")
    assert deck_default["size_m"][0] == pytest.approx(0.19, abs=1e-4)
    assert deck_default["size_m"][1] == pytest.approx(0.1955, abs=1e-4)

    wide_yaml = base_yaml.replace(
        'deck_color: "#1B1F27"',
        'deck_width: 0.28\n      deck_depth: 0.22\n      deck_color: "#1B1F27"',
    )
    p_wide = parse_config_text(wide_yaml, file_label="audio_dial.yaml")
    out_wide = compile_parsed(
        p_wide, target="threejs", project_root=PRELOAD_DIR, allow_preview_approximations=True
    )
    sp_wide = analyze_compiled_scene(
        json.loads(out_wide.ir_json), raw_data=p_wide.data, source_map=p_wide.source_map
    )
    assert sp_wide["warnings"] == []
    deck_wide = next(o for o in sp_wide["spatial_summary"]["objects"] if o["id"] == "console_deck")
    assert deck_wide["size_m"][0] == pytest.approx(0.28, abs=1e-4)
    assert deck_wide["size_m"][1] >= 0.22


def test_schema_param_and_placement_conflict_hints():
    # Unknown model param includes allowed params hint
    bad_param_yaml = (PRELOAD_DIR / "audio_dial.yaml").read_text(encoding="utf-8").replace(
        'deck_color: "#1B1F27"',
        'deck_color: "#1B1F27"\n      chassis_width: 0.26',
    )
    with pytest.raises(Stage1Error) as exc_param:
        compile_parsed(
            parse_config_text(bad_param_yaml, file_label="bad_param.yaml"),
            target="threejs",
            project_root=PRELOAD_DIR,
            allow_preview_approximations=True,
        )
    param_diag = exc_param.value.items[0]
    assert param_diag.code == "E_MODEL_PARAM"
    assert param_diag.hint is not None
    assert "Allowed params for audio_console:" in param_diag.hint
    assert "deck_width" in param_diag.hint and "deck_depth" in param_diag.hint

    # Combining placement modes triggers E_PLACEMENT_CONFLICT with rule hint
    conflict_yaml = """
video: {length: 2s, fps: 24, size: 1280x720, quality: low}
objects:
  base:
    position: center
    parts:
      p: {shape: box, size: [0.5, 0.5, 0.02]}
  top:
    position: [0.0, 0.0, 0.02]
    on_top_of: base
    parts:
      p: {shape: box, size: [0.1, 0.1, 0.1]}
camera: {view: front, shot: medium, look_at: base}
output: out.mp4
"""
    with pytest.raises(Stage1Error) as exc_place:
        compile_parsed(
            parse_config_text(conflict_yaml, file_label="conflict.yaml"),
            target="threejs",
            project_root=PRELOAD_DIR,
            allow_preview_approximations=True,
        )
    place_diag = exc_place.value.items[0]
    assert place_diag.code == "E_PLACEMENT_CONFLICT"
    assert place_diag.hint == "Use exactly one placement mode: position, on_top_of, or attach_to."


def test_overlap_parent_support_hint_allow_overlap_and_r4_rounding():
    from engine_core.spatial_checks import analyze_compiled_scene

    base_scene = """
import: [models/audio_console.model.yaml, models/audio_dial.model.yaml]
video: {length: 2s, fps: 24, size: 1280x720, quality: low}
objects:
  console_deck:
    use: audio_console
    position: center
  dial_1:
    use: audio_dial
    on_top_of: console_deck
  dial_2:
    use: audio_dial
    on_top_of: console_deck
camera: {view: three_quarter, shot: medium, look_at: console_deck}
output: out.mp4
"""
    p = parse_config_text(base_scene, file_label="parent_overlap.yaml")
    out = compile_parsed(p, target="threejs", project_root=PRELOAD_DIR, allow_preview_approximations=True)
    sp = analyze_compiled_scene(json.loads(out.ir_json), raw_data=p.data, source_map=p.source_map)
    overlap_warns = [w for w in sp["warnings"] if w["code"] == "W_OBJECT_OVERLAP"]
    assert overlap_warns
    assert overlap_warns[0]["severity"] == "warning"
    assert "Supporting 'console_deck' size_m=" in overlap_warns[0]["hint"]

    # Every float in spatial_summary has at most 4 decimal places
    for obj in sp["spatial_summary"]["objects"]:
        for vec_key in ("size_m", "min_m", "max_m"):
            for v in obj[vec_key]:
                assert round(v, 4) == v

    # allow_overlap suppresses W_OBJECT_OVERLAP for intentional embedded/interlocking geometry
    allowed_scene = base_scene.replace(
        "  dial_2:\n    use: audio_dial\n    on_top_of: console_deck",
        "  dial_2:\n    use: audio_dial\n    on_top_of: console_deck\n    allow_overlap: [dial_1]",
    )
    p2 = parse_config_text(allowed_scene, file_label="allowed_overlap.yaml")
    out2 = compile_parsed(p2, target="threejs", project_root=PRELOAD_DIR, allow_preview_approximations=True)
    sp2 = analyze_compiled_scene(json.loads(out2.ir_json), raw_data=p2.data, source_map=p2.source_map)
    assert [w for w in sp2["warnings"] if w["code"] == "W_OBJECT_OVERLAP"] == []
