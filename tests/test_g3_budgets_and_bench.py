from __future__ import annotations

import json
import sys
from pathlib import Path

from engine_core.budgets import check_scene_triangle_budgets

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "benchmarks" / "model_agent_bench"))

from harness import evaluate_model_text, summarize_runs  # noqa: E402


def test_g3_heavy_asset_warnings_and_rules():
    ir_objects = [
        {"id": "table", "geometry": {"kind": "group"}},
        {"id": "table.top", "geometry": {"kind": "primitive", "shape": "box", "size": [1, 1, 1], "segments": 1}},
        {"id": "hero.body", "geometry": {"kind": "mesh_recipe", "triangles": 200_000}},
        {
            "id": "car.mesh",
            "geometry": {"kind": "asset", "asset_id": "car"},
            "pre_subdivide": {"levels": 2, "mode": "SIMPLE"},
        },
        {"id": "old_sidecar.mesh", "geometry": {"kind": "asset", "asset_id": "legacy"}},
    ]
    # car has 60_000 * 4^2 = 960_000 -> exceeds 150k asset warn; total = 1_160_000 -> exceeds 1M scene warn
    report = check_scene_triangle_budgets(ir_objects, asset_triangles={"car": 60_000})
    assert report.total_triangles == 1_160_000
    assert "table.top" not in report.per_node
    assert "old_sidecar.mesh" not in report.per_node
    assert report.per_node["hero.body"] == 200_000
    assert report.per_node["car.mesh"] == 960_000
    assert len(report.warnings) == 3
    assert all(w.code == "W_HEAVY_ASSET" for w in report.warnings)


def test_g3_llms_models_template_has_no_hardcoded_name():
    tpl = (REPO_ROOT / "docs" / "templates" / "llms_models.md").read_text(encoding="utf-8")
    assert "{{NAME}}" in tpl
    assert "{{CLI}}" in tpl
    assert "ENGINE" not in tpl
    assert "Quoting Rule" in tpl
    assert "builtin:gear" in tpl


def test_g3_agent_benchmark_harness_pass_and_fail():
    valid_json_model = json.dumps(
        {
            "model": "tiny_box",
            "model_version": "1.0.0",
            "parts": {"body": {"op": "rounded_box", "size": [0.2, 0.2, 0.2], "radius": 0.01, "fillet_segments": 4}},
        }
    )
    bad_json_model = json.dumps(
        {
            "model": "bad_op",
            "model_version": "1.0.0",
            "parts": {"body": {"op": "boolean_union"}},
        }
    )
    r1 = evaluate_model_text("p1", valid_json_model, suffix=".model.json")
    r2 = evaluate_model_text("p2", bad_json_model, suffix=".model.json")
    assert r1.passed and r1.total_triangles > 0
    assert not r2.passed and r2.error_code == "E_UNKNOWN_OP"

    summary = summarize_runs([r1, r2], model_name="test-llm", repair_turns=[0, 2])
    assert summary["pass_rate"] == 0.5
    assert summary["passed"] == 1
