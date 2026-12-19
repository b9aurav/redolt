"""H6 showcase & hardening tests: reference YAML builds, timing budget, agent benchmark, llms.txt chapters."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from engine_core.compile import compile_file
from engine_core.executor import run_blender_executor
from engine_core.models import compile_model_instance, compute_recipe_hash, load_model_file, verify_model_geometry
from engine_geometry import MeshCache, build_mesh
from test_h0_look_quality import _mean_rec709_luminance
from test_m1_executor import requires_blender

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLES_DIR = REPO_ROOT / "examples"
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures"
sys.path.insert(0, str(REPO_ROOT / "benchmarks" / "model_agent_bench"))


def _resolve_scene_root(scene_name: str) -> Path:
    return EXAMPLES_DIR if (EXAMPLES_DIR / scene_name).is_file() else FIXTURES_DIR


def _resolve_model_root(model_name: str) -> Path:
    return EXAMPLES_DIR if (EXAMPLES_DIR / "models" / f"{model_name}.model.yaml").is_file() else FIXTURES_DIR

from harness import evaluate_model_text, summarize_runs  # noqa: E402

SHOWCASE_MODELS = ("iphone_v2", "robot", "owl", "potted_plant")
SHOWCASE_SCENES = ("showcase_phone_v2.yaml", "showcase_robot.yaml", "showcase_owl_plant.yaml")
MODEL_BUILD_BUDGET_S = 5.0


def test_h6_showcase_scenes_compile_clean_and_deterministic() -> None:
    expected_features = {
        "showcase_phone_v2.yaml": {"decal", "material_pbr2", "mesh_recipe"},
        "showcase_robot.yaml": {"material_pbr2", "mesh_recipe"},
        "showcase_owl_plant.yaml": {"material_pbr2", "mesh_recipe"},
    }
    for scene_name in SHOWCASE_SCENES:
        root_dir = _resolve_scene_root(scene_name)
        scene_path = root_dir / scene_name
        out1 = compile_file(scene_path, project_root=root_dir)
        out2 = compile_file(scene_path, project_root=root_dir)
        assert out1.ir_json == out2.ir_json, f"{scene_name} compilation is not deterministic"
        assert out1.warnings == [], f"{scene_name} produced unexpected warnings: {out1.warnings}"
        assert expected_features[scene_name].issubset(set(out1.ir.features))


def test_h6_timing_budget_cold_and_warm_cache(tmp_path: Path) -> None:
    cache = MeshCache(tmp_path / "mesh_cache")
    seen_hashes: set[str] = set()

    for model_name in SHOWCASE_MODELS:
        t0 = time.perf_counter()
        spec = load_model_file(f"models/{model_name}.model.yaml", project_root=_resolve_model_root(model_name))
        inst = compile_model_instance("showcase", spec, verify_geometry=True)
        verify_model_geometry(inst)

        # Populate pure-Python MeshCache for all recipe parts
        for part in inst.parts:
            g = part.geometry
            if g.get("kind") != "mesh_recipe":
                continue
            rhash = g["recipe_hash"]
            kver = g["kernel_version"]
            _, hit = cache.get_or_build(
                rhash,
                kver,
                lambda g=g: build_mesh(g["op"], g["args"], g.get("modifiers")),
            )
            if rhash not in seen_hashes:
                assert not hit
                seen_hashes.add(rhash)
            else:
                assert hit
        cold_elapsed = time.perf_counter() - t0
        assert cold_elapsed < MODEL_BUILD_BUDGET_S, (
            f"{model_name} cold build took {cold_elapsed:.3f}s, exceeding {MODEL_BUILD_BUDGET_S}s budget"
        )

        # Warm repeat: every solid part must hit MeshCache cleanly in sub-second time
        t1 = time.perf_counter()
        inst2 = compile_model_instance("showcase", spec, verify_geometry=False)
        for part in inst2.parts:
            g = part.geometry
            if g.get("kind") != "mesh_recipe":
                continue
            rhash = compute_recipe_hash(g["op"], g["args"], g.get("modifiers"))
            _, hit = cache.get_or_build(
                rhash,
                g["kernel_version"],
                lambda: (_ for _ in ()).throw(AssertionError("expected warm cache hit")),
            )
            assert hit
        warm_elapsed = time.perf_counter() - t1
        assert warm_elapsed < 1.0, f"{model_name} warm repeat took {warm_elapsed:.3f}s"


def test_h6_extended_agent_benchmark_prompts_and_reference_pass_rate() -> None:
    prompts_path = REPO_ROOT / "benchmarks" / "model_agent_bench" / "prompts.json"
    prompts = json.loads(prompts_path.read_text(encoding="utf-8"))
    by_id = {p["id"]: p for p in prompts}

    for pid in ("bottle_revolve", "device_enclosure", "spur_gear", "phone_v2", "stylized_robot", "owl_figurine", "potted_plant"):
        assert pid in by_id, f"missing benchmark prompt '{pid}'"

    builtin_dir = REPO_ROOT / "packages" / "engine_core" / "src" / "engine_core" / "builtin_models"
    ref_sources = {
        "bottle_revolve": (builtin_dir / "bottle.model.yaml").read_text(encoding="utf-8"),
        "device_enclosure": (builtin_dir / "device_body.model.yaml").read_text(encoding="utf-8"),
        "spur_gear": (builtin_dir / "gear.model.yaml").read_text(encoding="utf-8"),
        "phone_v2": (EXAMPLES_DIR / "models" / "iphone_v2.model.yaml").read_text(encoding="utf-8"),
        "stylized_robot": (EXAMPLES_DIR / "models" / "robot.model.yaml").read_text(encoding="utf-8"),
        "owl_figurine": (FIXTURES_DIR / "models" / "owl.model.yaml").read_text(encoding="utf-8"),
        "potted_plant": (EXAMPLES_DIR / "models" / "potted_plant.model.yaml").read_text(encoding="utf-8"),
    }

    results = [evaluate_model_text(pid, text) for pid, text in ref_sources.items()]
    summary = summarize_runs(results, model_name="h6-reference")
    assert summary["pass_rate"] == 1.0, summary
    assert summary["passed"] == 7


def test_h6_llms_docs_cover_all_new_operations() -> None:
    docs_text = (REPO_ROOT / "docs" / "llms_models.md").read_text(encoding="utf-8")
    for token in (
        "cap_bevel",
        "pockets",
        "orient",
        "rotate_deg",
        "tube",
        "loft",
        "sdf",
        "cut:",
        "boolean",
        "decal",
        "clearcoat",
        "anisotropy",
        "shape_keys",
        "fit: box",
        "camera.fill",
        "focus_on:",
        "studio_soft",
        "focus_on` on the eyes",
    ):
        assert token in docs_text, f"missing '{token}' chapter/documentation in docs/llms_models.md"


@requires_blender
def test_h6_showcase_scenes_render_clean_in_blender(tmp_path: Path) -> None:
    for scene_name in SHOWCASE_SCENES:
        root_dir = _resolve_scene_root(scene_name)
        compiled = compile_file(root_dir / scene_name, project_root=root_dir)
        ir_dict = json.loads(compiled.ir_json)
        ir_dict["output"]["preview"]["width"] = 240
        ir_dict["output"]["preview"]["height"] = 180
        ir_dict["output"]["preview"]["samples"] = 4

        out_dir = tmp_path / Path(scene_name).stem
        rc, err, _, _ = run_blender_executor(
            json.dumps(ir_dict, sort_keys=True),
            mode="preview",
            out_dir=out_dir,
            project_root=root_dir,
            frames="0-0",
        )
        assert rc == 0, f"{scene_name} preview render failed: {err}"
        frame_png = sorted(out_dir.rglob("frame_000000.png"))[0]
        assert frame_png.is_file()
        w, h, mean_luma = _mean_rec709_luminance(frame_png)
        assert w == 240 and h == 180
        assert 0.03 < mean_luma < 0.90, f"{scene_name} unexpected exposure mean_luma={mean_luma:.4f}"
