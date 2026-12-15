from __future__ import annotations

import json
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from engine_core.models import (
    ModelError,
    compile_model_instance,
    load_model_file,
    verify_model_geometry,
)


@dataclass(frozen=True)
class ModelEvalResult:
    prompt_id: str
    passed: bool
    error_code: str | None
    error_message: str | None
    total_triangles: int


def evaluate_model_text(prompt_id: str, content: str, suffix: str = ".model.yaml") -> ModelEvalResult:
    """Validate, compile, and topology-verify an agent-authored model file."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        model_path = tmp_path / f"{prompt_id}{suffix}"
        model_path.write_text(content, encoding="utf-8")
        try:
            spec = load_model_file(model_path.name, project_root=tmp_path)
            inst = compile_model_instance("bench_obj", spec, verify_geometry=True)
            verify_model_geometry(inst)
            return ModelEvalResult(
                prompt_id=prompt_id,
                passed=True,
                error_code=None,
                error_message=None,
                total_triangles=inst.total_triangles,
            )
        except ModelError as exc:
            return ModelEvalResult(
                prompt_id=prompt_id,
                passed=False,
                error_code=exc.code,
                error_message=exc.message,
                total_triangles=0,
            )


def summarize_runs(results: list[ModelEvalResult], model_name: str, repair_turns: list[int] | None = None) -> dict[str, Any]:
    total = len(results)
    passed = sum(1 for r in results if r.passed)
    turns = sorted(repair_turns or [0] * total)
    median_turns = turns[len(turns) // 2] if turns else 0
    return {
        "model_name": model_name,
        "total": total,
        "passed": passed,
        "pass_rate": round(passed / total, 4) if total else 0.0,
        "median_repair_turns": median_turns,
        "results": [
            {
                "prompt_id": r.prompt_id,
                "passed": r.passed,
                "error_code": r.error_code,
                "error_message": r.error_message,
                "total_triangles": r.total_triangles,
            }
            for r in results
        ],
    }


if __name__ == "__main__":
    print(json.dumps({"status": "ready", "usage": "import evaluate_model_text, summarize_runs"}))
