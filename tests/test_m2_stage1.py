"""M2 tests: Stage 1 parser, schema, error reporting, expand, timeline, and golden IR."""

from __future__ import annotations

import json
import math
from pathlib import Path
import subprocess
import sys

import pytest

from engine_core.cli import main as cli_main
from engine_core.compile import compile_file, compile_text
from engine_core.data import deg_to_rad, round_half_up
from engine_core.errors import Stage1Error
from engine_core.schema import get_config_json_schema
from test_m0_ir_schema import SECTION_6_EXAMPLE_IR
from test_m1_executor import BLENDER_BIN, WORKER_PY

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLES_DIR = REPO_ROOT / "examples"
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures"


def _assert_ir_approx_equal(actual: object, expected: object, path: str = "") -> None:
    if isinstance(expected, dict):
        assert isinstance(actual, dict), f"Expected dict at {path}"
        assert set(actual.keys()) == set(expected.keys()), f"Key mismatch at {path}"
        for k in expected:
            _assert_ir_approx_equal(actual[k], expected[k], f"{path}.{k}")
    elif isinstance(expected, list):
        assert isinstance(actual, list), f"Expected list at {path}"
        assert len(actual) == len(expected), f"Length mismatch at {path}"
        for idx, (a_item, e_item) in enumerate(zip(actual, expected)):
            _assert_ir_approx_equal(a_item, e_item, f"{path}[{idx}]")
    elif isinstance(expected, float):
        assert isinstance(actual, (int, float)), f"Expected float at {path}"
        assert float(actual) == pytest.approx(expected, abs=1e-6), f"Float mismatch at {path}"
    else:
        assert actual == expected, f"Value mismatch at {path}: {actual!r} != {expected!r}"


# ---------------------------------------------------------------------------
# Golden IR & Section 5 -> Section 6 verification
# ---------------------------------------------------------------------------


def test_examples_golden_ir(update_golden: bool) -> None:
    yaml_files = sorted(EXAMPLES_DIR.glob("*.yaml")) + sorted(FIXTURES_DIR.glob("*.yaml"))
    assert yaml_files, "Expected at least one example YAML under examples/ or tests/fixtures/"

    for yaml_path in yaml_files:
        compiled = compile_file(yaml_path, project_root=yaml_path.parent)
        golden_path = yaml_path.with_suffix(".ir.json")
        if update_golden:
            golden_path.write_text(compiled.ir_json, encoding="utf-8", newline="\n")
            continue

        assert golden_path.is_file(), f"Missing golden file {golden_path}; run pytest --update-golden"
        actual_dict = json.loads(compiled.ir_json)
        expected_dict = json.loads(golden_path.read_text(encoding="utf-8"))
        _assert_ir_approx_equal(actual_dict, expected_dict)

        # Determinism: compiling twice yields byte-identical output
        compiled_again = compile_file(yaml_path, project_root=yaml_path.parent)
        assert compiled.ir_json == compiled_again.ir_json


def test_ball_bounce_matches_section_6_spec() -> None:
    compiled = compile_file(FIXTURES_DIR / "ball_bounce.yaml", project_root=FIXTURES_DIR)
    ir = json.loads(compiled.ir_json)

    assert set(ir.keys()) == set(SECTION_6_EXAMPLE_IR.keys()) | {"features"}
    assert "camera_clip" in ir["features"]
    assert [o["id"] for o in ir["objects"]] == [o["id"] for o in SECTION_6_EXAMPLE_IR["objects"]]
    for a_obj, e_obj in zip(ir["objects"], SECTION_6_EXAMPLE_IR["objects"]):
        assert a_obj["parent"] == e_obj["parent"]
        assert a_obj["attach"] == e_obj["attach"]
        assert a_obj["geometry"] == e_obj["geometry"]
        assert a_obj["transform"]["location"] == pytest.approx(e_obj["transform"]["location"])
        assert a_obj["transform"]["rotation_euler"] == pytest.approx(e_obj["transform"]["rotation_euler"])
        assert a_obj["transform"]["rotation_order"] == e_obj["transform"]["rotation_order"]
        assert a_obj["transform"]["scale"] == pytest.approx(e_obj["transform"]["scale"])
        assert a_obj["src"]["line"] == e_obj["src"]["line"]
        assert a_obj["src"]["column"] == e_obj["src"]["column"]

    assert ir["tracks"][0]["target"] == SECTION_6_EXAMPLE_IR["tracks"][0]["target"]
    assert ir["tracks"][0]["keys"] == SECTION_6_EXAMPLE_IR["tracks"][0]["keys"]
    assert ir["camera"]["location"] == pytest.approx(SECTION_6_EXAMPLE_IR["camera"]["location"], abs=1e-3)
    assert ir["camera"]["look_at"] == pytest.approx(SECTION_6_EXAMPLE_IR["camera"]["look_at"], abs=1e-6)
    assert ir["camera"]["clip_start_m"] > 0.0
    assert ir["camera"]["clip_end_m"] > ir["camera"]["clip_start_m"]
    assert ir["lights"][0]["rotation_euler"] == pytest.approx(
        SECTION_6_EXAMPLE_IR["lights"][0]["rotation_euler"], abs=1e-6
    )


def test_config_json_schema_exports() -> None:
    schema = get_config_json_schema()
    assert schema["type"] == "object"
    assert "video" in schema["properties"]
    assert "objects" in schema["properties"]


# ---------------------------------------------------------------------------
# Parser, YAML 1.2, JSON input, and source locations
# ---------------------------------------------------------------------------


def test_yaml_1_2_no_stays_string_and_json_compiles() -> None:
    # In YAML 1.1 `no` became False; in YAML 1.2 it must remain string "no" -> E_COLOR
    yaml_cfg = """
video: {length: 2s, fps: 24, size: 640x480, quality: low}
objects:
  box_a:
    parts:
      body: {shape: box, size: 1, color: no}
output: out.mp4
"""
    with pytest.raises(Stage1Error) as exc_info:
        compile_text(yaml_cfg, file_label="test.yaml")
    diag = exc_info.value.items[0]
    assert diag.code == "E_COLOR"
    assert "no" in diag.message

    # JSON input goes through the exact same pipeline
    json_cfg = json.dumps(
        {
            "video": {"length": "2s", "fps": 24, "size": "640x480", "quality": "low"},
            "objects": {"box_a": {"parts": {"body": {"shape": "box", "size": 1, "color": "red"}}}},
            "output": "out.mp4",
        }
    )
    out = compile_text(json_cfg, file_label="video.json")
    assert out.ir.objects[0].id == "box_a"


def test_yaml_tags_and_duplicate_keys_rejected() -> None:
    with pytest.raises(Stage1Error) as exc_tag:
        compile_text("video: !evil {length: 2s, fps: 24, size: 640x480, quality: low}\nobjects: {}\noutput: out.mp4\n")
    assert exc_tag.value.items[0].code == "E_SCHEMA"

    with pytest.raises(Stage1Error) as exc_dup_id:
        compile_text(
            "video: {length: 2s, fps: 24, size: 640x480, quality: low}\n"
            "objects:\n  a: {parts: {p: {shape: box, size: 1}}}\n  a: {parts: {p: {shape: box, size: 1}}}\n"
            "output: out.mp4\n"
        )
    assert exc_dup_id.value.items[0].code == "E_DUPLICATE_ID"

    with pytest.raises(Stage1Error) as exc_dup_key:
        compile_text(
            "video: {length: 2s, fps: 24, fps: 30, size: 640x480, quality: low}\n"
            "objects: {a: {parts: {p: {shape: box, size: 1}}}}\n"
            "output: out.mp4\n"
        )
    assert exc_dup_key.value.items[0].code == "E_SCHEMA"


# ---------------------------------------------------------------------------
# Schema multi-error collection & specific error codes
# ---------------------------------------------------------------------------


def test_validate_config_collects_multiple_errors_with_line_numbers() -> None:
    bad = """
video: {length: 4s, fps: 24, size: 640x480, quality: low}
text: "reserved"
unknown_top: 123
objects:
  BadName:
    parts:
      p1: {shape: box, size: 1}
output: ../escape.mp4
"""
    with pytest.raises(Stage1Error) as exc_info:
        compile_text(bad, file_label="bad.yaml")
    codes = {d.code for d in exc_info.value.items}
    assert "E_RESERVED_KEY" in codes
    assert "E_SCHEMA" in codes
    assert "E_PATH_ESCAPE" in codes
    for d in exc_info.value.items:
        assert d.src.file == "bad.yaml"
        assert d.src.line >= 2
        assert d.src.column >= 1


def test_schema_negative_cases() -> None:
    # import must be string or list of strings -> E_SCHEMA
    with pytest.raises(Stage1Error) as exc_imp:
        compile_text(
            "video: {length: 2s, fps: 24, size: 640x480, quality: low}\n"
            "import: {other: other.yaml}\n"
            "objects: {a: {parts: {p: {shape: box, size: 1}}}}\n"
            "output: out.mp4\n"
        )
    assert exc_imp.value.items[0].code == "E_SCHEMA"

    # first step with ease -> E_SCHEMA
    with pytest.raises(Stage1Error) as exc_ease:
        compile_text(
            "video: {length: 2s, fps: 24, size: 640x480, quality: low}\n"
            "actions:\n  act:\n    steps:\n      - {at: 0%, up: 0, ease: ease_out}\n      - {at: 100%, up: 1}\n"
            "objects: {a: {parts: {p: {shape: box, size: 1}}}}\n"
            "output: out.mp4\n"
        )
    assert exc_ease.value.items[0].code == "E_SCHEMA"

    # boolean coerced to int -> E_SCHEMA
    with pytest.raises(Stage1Error) as exc_bool:
        compile_text(
            "video: {length: 2s, fps: true, size: 640x480, quality: low}\n"
            "objects: {a: {parts: {p: {shape: box, size: 1}}}}\n"
            "output: out.mp4\n"
        )
    assert exc_bool.value.items[0].code == "E_SCHEMA"


def test_output_path_normalization_and_escapes() -> None:
    ok = compile_text(
        "video: {length: 2s, fps: 24, size: 640x480, quality: low}\n"
        "objects: {a: {parts: {p: {shape: box, size: 1}}}}\n"
        "output: ./renders\\out.mp4\n"
    )
    assert ok.ir.output.path == "renders/out.mp4"

    for bad_path in ("/tmp/out.mp4", "../out.mp4", "https://example.com/v.mp4"):
        with pytest.raises(Stage1Error) as exc_info:
            compile_text(
                "video: {length: 2s, fps: 24, size: 640x480, quality: low}\n"
                "objects: {a: {parts: {p: {shape: box, size: 1}}}}\n"
                f"output: {bad_path}\n"
            )
        assert exc_info.value.items[0].code == "E_PATH_ESCAPE"


def test_resolve_names_errors_and_hints() -> None:
    # Unknown object in story with hint
    with pytest.raises(Stage1Error) as e_obj:
        compile_text(
            "video: {length: 4s, fps: 24, size: 640x480, quality: low}\n"
            "actions: {hop: {steps: [{at: 0%, up: 0}, {at: 100%, up: 1}]}}\n"
            "objects: {ball: {parts: {body: {shape: sphere, size: 1}}}}\n"
            "story: [{object: bal, do: hop, time: 0-1s}]\n"
            "output: out.mp4\n"
        )
    assert e_obj.value.items[0].code == "E_UNKNOWN_OBJECT"
    assert "ball" in (e_obj.value.items[0].hint or "")

    # Unknown action & wrong params
    with pytest.raises(Stage1Error) as e_act:
        compile_text(
            "video: {length: 4s, fps: 24, size: 640x480, quality: low}\n"
            "actions: {bounce: {params: [h], steps: [{at: 0%, up: 0}, {at: 100%, up: $h}]}}\n"
            "objects: {ball: {parts: {body: {shape: sphere, size: 1}}}}\n"
            'story:\n  - {object: ball, do: "bounc(1)", time: 0-1s}\n  - {object: ball, do: "bounce(1, 2)", time: 1-2s}\n'
            "output: out.mp4\n"
        )
    codes = [d.code for d in e_act.value.items]
    assert "E_UNKNOWN_ACTION" in codes
    assert "E_PARAMS" in codes

    # Unknown part & unknown anchor
    with pytest.raises(Stage1Error) as e_part:
        compile_text(
            "video: {length: 4s, fps: 24, size: 640x480, quality: low}\n"
            "objects:\n  bot:\n    parts:\n      body: {shape: box, size: 1}\n      head: {shape: sphere, size: 0.5, attach_to: bod.tp}\n"
            "output: out.mp4\n"
        )
    codes2 = {d.code for d in e_part.value.items}
    assert codes2 == {"E_UNKNOWN_PART", "E_UNKNOWN_ANCHOR"}

    # Unknown param, unknown light preset, E_TIME_RANGE
    with pytest.raises(Stage1Error) as e_misc:
        compile_text(
            "video: {length: 4s, fps: 24, size: 640x480, quality: low}\n"
            "actions: {a: {params: [height], steps: [{at: 0%, up: 0}, {at: 100%, up: $heigt}]}}\n"
            "objects: {ball: {parts: {body: {shape: sphere, size: 1}}}}\n"
            "scene: {light: mornin}\n"
            "output: out.mp4\n"
        )
    codes3 = {d.code for d in e_misc.value.items}
    assert "E_UNKNOWN_PARAM" in codes3
    assert "E_UNKNOWN_PRESET" in codes3

    with pytest.raises(Stage1Error) as e_time:
        compile_text(
            "video: {length: 4s, fps: 24, size: 640x480, quality: low}\n"
            "actions: {a: {steps: [{at: 0%, up: 0}, {at: 100%, up: 1}]}}\n"
            "objects: {ball: {parts: {body: {shape: sphere, size: 1}}}}\n"
            "story: [{object: ball, do: a, time: 1-6s}]\n"
            "output: out.mp4\n"
        )
    assert e_time.value.items[0].code == "E_TIME_RANGE"


# ---------------------------------------------------------------------------
# Expand, repeats, base values, rounding, easing aliases, conflicts
# ---------------------------------------------------------------------------


def test_continuous_rotation_repeat_and_scale_by_accumulation() -> None:
    cfg = """
video: {length: 4s, fps: 10, size: 640x480, quality: low}
actions:
  spin:
    repeat: 2
    steps:
      - {at: 0%, turn: 0, scale_by: 1}
      - {at: 100%, turn: 360, scale_by: 2, ease: slow_down}
objects:
  top_obj:
    parts:
      p: {shape: box, size: 1}
story:
  - {object: top_obj, do: spin, time: 0-2s}
  - {object: top_obj, do: spin, time: 2-4s}
output: out.mp4
"""
    out = compile_text(cfg)
    tracks = {t.target.channel: t for t in out.ir.tracks}

    # Touching equal-value tracks at frame 20 merge into one continuous track (0..40)
    rot_z = tracks["rotation_euler.z"]
    assert [k.frame for k in rot_z.keys] == [0, 10, 20, 30, 40]
    assert [k.value for k in rot_z.keys] == pytest.approx(
        [0.0, deg_to_rad(360), deg_to_rad(720), deg_to_rad(1080), deg_to_rad(1440)],
        abs=1e-5,
    )
    # slow_down alias -> ease_out shifted to starting key of each segment
    assert [k.easing for k in rot_z.keys] == ["ease_out", "ease_out", "ease_out", "ease_out", "linear"]

    # scale_by=2 repeated 4 times: 1 -> 2 -> 4 -> 8 -> 16
    scale_x = tracks["scale.x"]
    assert [k.value for k in scale_x.keys] == pytest.approx([1.0, 2.0, 4.0, 8.0, 16.0], abs=1e-6)


def test_repeat_discontinuity_and_conflicts() -> None:
    # Absolute rotate_to with repeat > 1 and unequal endpoints -> E_REPEAT_DISCONTINUITY
    with pytest.raises(Stage1Error) as exc_disc:
        compile_text(
            "video: {length: 4s, fps: 10, size: 640x480, quality: low}\n"
            "actions:\n  bad_abs:\n    repeat: 2\n    steps:\n      - {at: 0%, rotate_to: [0, 0, 0]}\n      - {at: 100%, rotate_to: [0, 0, 90]}\n"
            "objects: {a: {parts: {p: {shape: box, size: 1}}}}\n"
            "story: [{object: a, do: bad_abs, time: 0-2s}]\n"
            "output: out.mp4\n"
        )
    assert exc_disc.value.items[0].code == "E_REPEAT_DISCONTINUITY"

    # Overlapping tracks on same channel -> E_CONFLICT
    with pytest.raises(Stage1Error) as exc_ov:
        compile_text(
            "video: {length: 4s, fps: 10, size: 640x480, quality: low}\n"
            "actions: {lift: {steps: [{at: 0%, up: 0}, {at: 100%, up: 1}]}}\n"
            "objects: {a: {parts: {p: {shape: box, size: 1}}}}\n"
            "story:\n  - {object: a, do: lift, time: 0-2s}\n  - {object: a, do: lift, time: 1-3s}\n"
            "output: out.mp4\n"
        )
    assert exc_ov.value.items[0].code == "E_CONFLICT"

    # Touching tracks with unequal values at boundary -> E_CONFLICT
    with pytest.raises(Stage1Error) as exc_touch:
        compile_text(
            "video: {length: 4s, fps: 10, size: 640x480, quality: low}\n"
            "actions:\n  a1: {steps: [{at: 0%, rotate_to: [0, 0, 0]}, {at: 100%, rotate_to: [0, 0, 90]}]}\n"
            "  a2: {steps: [{at: 0%, rotate_to: [0, 0, 45]}, {at: 100%, rotate_to: [0, 0, 0]}]}\n"
            "objects: {a: {parts: {p: {shape: box, size: 1}}}}\n"
            "story:\n  - {object: a, do: a1, time: 0-2s}\n  - {object: a, do: a2, time: 2-4s}\n"
            "output: out.mp4\n"
        )
    assert exc_touch.value.items[0].code == "E_CONFLICT"


def test_color_action_targets_all_parts_and_rounding_half_up() -> None:
    assert round_half_up(2.5) == 3
    assert round_half_up(0.5) == 1
    assert round_half_up(1.0 / 3.0 * 30.0) == 10

    out = compile_text(
        "video: {length: 1s, fps: 30, size: 640x480, quality: low}\n"
        "actions:\n  flash:\n    steps:\n      - {at: 0%, color: black}\n      - {at: 100%, color: white}\n"
        "objects:\n  lamp:\n    parts:\n      base: {shape: box, size: 1}\n      shade: {shape: cone, size: 1}\n"
        "story: [{object: lamp, do: flash, time: 0-0.3333333333s}]\n"
        "output: out.mp4\n"
    )
    targets = {(t.target.object, t.target.channel): t for t in out.ir.tracks}
    assert ("lamp.base", "material.color.r") in targets
    assert ("lamp.shade", "material.color.b") in targets
    assert [k.frame for k in targets[("lamp.base", "material.color.r")].keys] == [0, 10]


def test_limits_enforced() -> None:
    # File size > 2MB -> E_LIMIT
    oversized = "video: {length: 1s, fps: 24, size: 640x480, quality: low}\n# " + ("x" * (2 * 1024 * 1024 + 10))
    with pytest.raises(Stage1Error) as exc_sz:
        compile_text(oversized)
    assert exc_sz.value.items[0].code == "E_LIMIT"

    # Total frames > 100000 -> E_LIMIT
    with pytest.raises(Stage1Error) as exc_fr:
        compile_text(
            "video: {length: 5000s, fps: 24, size: 640x480, quality: low}\n"
            "objects: {a: {parts: {p: {shape: box, size: 1}}}}\n"
            "output: out.mp4\n"
        )
    assert exc_fr.value.items[0].code == "E_LIMIT"


def test_unsupported_by_target_raises_error(monkeypatch: pytest.MonkeyPatch) -> None:
    import engine_core.emit as emit_mod

    monkeypatch.setattr(
        emit_mod,
        "get_capabilities",
        lambda target="blender": {
            "geometry_kinds": ["group", "primitive"],
            "primitive_shapes": ["box"],
            "channels": ["location.x"],
            "output_formats": ["mp4"],
        },
    )
    with pytest.raises(Stage1Error) as exc_info:
        compile_text(
            "video: {length: 2s, fps: 24, size: 640x480, quality: low}\n"
            "actions: {lift: {steps: [{at: 0%, up: 0}, {at: 100%, up: 1}]}}\n"
            "objects: {ball: {parts: {body: {shape: sphere, size: 1}}}}\n"
            "story: [{object: ball, do: lift, time: 0-1s}]\n"
            "output: out.mp4\n"
        )
    assert [d.code for d in exc_info.value.items] == [
        "E_UNSUPPORTED_BY_TARGET",
        "E_UNSUPPORTED_BY_TARGET",
        "E_UNSUPPORTED_BY_TARGET",
    ]


# ---------------------------------------------------------------------------
# CLI & Stage 1 -> Stage 2 end-to-end integration
# ---------------------------------------------------------------------------


def test_cli_check_and_compile_and_json_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc_ok = cli_main(["check", str(FIXTURES_DIR / "ball_bounce.yaml")])
    assert rc_ok == 0

    out_ir = tmp_path / "compiled.ir.json"
    rc_comp = cli_main(["compile", str(FIXTURES_DIR / "ball_bounce.yaml"), "-o", str(out_ir)])
    assert rc_comp == 0
    assert out_ir.is_file()

    bad_cfg = tmp_path / "bad.yaml"
    bad_cfg.write_text(
        "video: {length: 2s, fps: 24, size: 640x480, quality: low}\n"
        "objects: {ball: {parts: {body: {shape: sphere, size: 1}}}}\n"
        "story: [{object: bal, do: bounce, time: 0-1s}]\n"
        "output: out.mp4\n",
        encoding="utf-8",
    )
    rc_err = cli_main(["check", str(bad_cfg), "--json"])
    assert rc_err == 1
    captured = capsys.readouterr()
    err_payload = json.loads(captured.err)
    assert "errors" in err_payload
    codes = {e["code"] for e in err_payload["errors"]}
    assert "E_UNKNOWN_OBJECT" in codes
    assert "E_UNKNOWN_ACTION" in codes


@pytest.mark.skipif(BLENDER_BIN is None, reason="blender binary not installed")
def test_stage1_to_stage2_end_to_end(tmp_path: Path) -> None:
    out_ir = tmp_path / "ball_bounce.ir.json"
    assert cli_main(["compile", str(FIXTURES_DIR / "ball_bounce.yaml"), "-o", str(out_ir)]) == 0
    assert BLENDER_BIN is not None
    res = subprocess.run(
        [
            BLENDER_BIN,
            "--factory-startup",
            "-b",
            "-P",
            str(WORKER_PY),
            "--",
            "--ir",
            str(out_ir),
            "--mode",
            "preview",
            "--out",
            str(tmp_path),
            "--frames",
            "40-40",
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr + "\n" + res.stdout
    png = tmp_path / "video" / "frame_000040.png"
    assert png.is_file()
    assert png.stat().st_size > 1000
