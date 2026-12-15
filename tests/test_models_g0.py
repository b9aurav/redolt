import math
from pathlib import Path

import pytest
from engine_core.expr import ExprError, eval_int_expr, eval_number_expr, resolve_typed_value
from engine_core.models import (
    ModelError,
    compile_model_instance,
    load_model_file,
    resolve_model_name,
)
from engine_geometry import build_mesh, verify_mesh


def test_expr_arithmetic_precedence_and_functions():
    params = {"w": 0.6, "h": 0.8, "n": 4}
    assert eval_number_expr("$w * 0.5 + $h / 2", params) == pytest.approx(0.7)
    assert eval_number_expr("2 ** 3 ** 2", params) == pytest.approx(512.0)
    assert eval_number_expr("-2 ** 2", params) == pytest.approx(-4.0)
    assert eval_number_expr("(-2) ** 2", params) == pytest.approx(4.0)
    assert eval_number_expr("abs(-3.5)", params) == pytest.approx(3.5)
    assert eval_number_expr("min(1, 5, -2)", params) == pytest.approx(-2.0)
    assert eval_number_expr("max(1, 5, -2)", params) == pytest.approx(5.0)
    assert eval_number_expr("sqrt(9) + sin(pi / 2) + cos(0)", params) == pytest.approx(5.0)
    assert eval_number_expr("radians(180)", params) == pytest.approx(math.pi)
    assert eval_number_expr("clamp(1.5, 0, 1)", params) == pytest.approx(1.0)
    assert eval_number_expr("lerp(10, 20, 0.25)", params) == pytest.approx(12.5)
    assert eval_int_expr("$n * 2", params) == 8


def test_expr_error_cases():
    for bad in [
        "1 / 0",
        "sqrt(-1)",
        "unknown_fn(1)",
        "$missing + 1",
        "(" * 17 + "1" + ")" * 17,
        "1+" * 130 + "1",
    ]:
        with pytest.raises(ExprError) as e:
            eval_number_expr(bad, {})
        assert e.value.code == "E_EXPR"

    with pytest.raises(ExprError) as e:
        eval_int_expr("3.5", {})
    assert e.value.code == "E_EXPR"


def test_non_numeric_param_substitution():
    val = resolve_typed_value("$glass", "color", {"glass": "#9fd3c7"}, {"glass": "color"})
    assert val == "#9fd3c7"
    with pytest.raises(ExprError) as e:
        resolve_typed_value("$w", "color", {"w": 0.5}, {"w": "number"})
    assert e.value.code == "E_MODEL_PARAM"


def test_compile_model_and_verify_with_geometry_kernel():
    spec = {
        "model": "pedestal",
        "model_version": "1.0.0",
        "crease_deg": 30,
        "params": {
            "width": {"type": "number", "default": 0.6, "min": 0.1, "max": 3.0},
            "height": {"type": "number", "default": 0.8, "min": 0.1, "max": 3.0},
            "stone": {"type": "color", "default": "#3a3a3d"},
        },
        "anchors": {"top_surface": [0, 0, "$height + 0.04"]},
        "parts": {
            "plinth": {
                "op": "rounded_box",
                "size": ["$width", "$width", "$height"],
                "radius": 0.015,
                "fillet_segments": 4,
                "material": {"color": "$stone", "roughness": 0.85},
            },
            "cap_disc": {
                "op": "cylinder",
                "radius": "$width * 0.42",
                "height": 0.04,
                "segments": 48,
                "cap_bevel": {"width": 0.006, "segments": 3},
                "elevation": "$height",
                "material": {"color": "#1f1f22", "roughness": 0.35},
            },
        },
    }
    inst = compile_model_instance("stage_plinth", spec, {"height": 1.0})
    assert inst.anchors["top_surface"] == [0.0, 0.0, 1.04]
    assert len(inst.parts) == 2

    inst2 = compile_model_instance("stage_plinth", spec, {"height": 1.0})
    assert [p.geometry["recipe_hash"] for p in inst.parts] == [
        p.geometry["recipe_hash"] for p in inst2.parts
    ]

    for p in inst.parts:
        g = p.geometry
        mesh = build_mesh(g["op"], g["args"])
        verify_mesh(mesh)
        assert mesh.triangle_count == g["triangles"]


def test_builtin_pedestal_resolves_and_compiles(tmp_path: Path):
    spec = resolve_model_name("builtin:pedestal", tmp_path)
    inst = compile_model_instance("hero_pedestal", spec, {"width": 0.8})
    assert inst.model_name == "pedestal"
    assert inst.total_triangles > 0


def test_model_validation_negative_codes(tmp_path: Path):
    base = {
        "model": "boxy",
        "model_version": "1.0.0",
        "parts": {"body": {"op": "rounded_box", "size": [1, 1, 1], "radius": 0}},
    }

    with pytest.raises(ModelError) as e:
        compile_model_instance("x", {**base, "controls": {}})
    assert e.value.code == "E_RESERVED_KEY"

    with pytest.raises(ModelError) as e:
        compile_model_instance("x", {**base, "import": ["other.model.yaml"]})
    assert e.value.code == "E_NOT_IMPLEMENTED"

    with pytest.raises(ModelError) as e:
        compile_model_instance("x", base, object_keys={"use", "size"})
    assert e.value.code == "E_SCHEMA"

    bad_part = {**base, "parts": {"body": {**base["parts"]["body"], "bevel": "none"}}}
    with pytest.raises(ModelError) as e:
        compile_model_instance("x", bad_part)
    assert e.value.code == "E_SCHEMA"

    with pytest.raises(ModelError) as e:
        compile_model_instance("x", base, extra_parts={"body": {"shape": "box"}})
    assert e.value.code == "E_DUPLICATE_ID"

    bad_op = {**base, "parts": {"body": {"op": "helix"}}}
    with pytest.raises(ModelError) as e:
        compile_model_instance("x", bad_op)
    assert e.value.code == "E_UNKNOWN_OP"

    with pytest.raises(ModelError) as e:
        resolve_model_name("../escape", tmp_path)
    assert e.value.code == "E_PATH_ESCAPE"

    with pytest.raises(ModelError) as e:
        resolve_model_name("does_not_exist", tmp_path)
    assert e.value.code == "E_MODEL_NOT_FOUND"

    dup = tmp_path / "dup.model.json"
    dup.write_text('{"model": "dup", "model": "dup2", "model_version": "1.0.0", "parts": {}}', encoding="utf-8")
    with pytest.raises(ModelError) as e:
        load_model_file(Path("dup.model.json"), project_root=tmp_path)
    assert e.value.code == "E_SCHEMA"
