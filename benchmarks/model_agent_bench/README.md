# Model Agent Benchmark (`benchmarks/model_agent_bench/`)

Evaluation suite for measuring how reliably an AI model or coding agent authors valid parametric `.model.yaml` + scene YAML assemblies from natural-language prompts across Stage 1 compilation, manifold geometry verification, and spatial sanity checks.

## Files

- [`prompts.json`](prompts.json): Seven benchmark tasks covering revolved vessels (`bottle_revolve`), extruded recesses and faceplates (`device_enclosure`), arrayed mechanical teeth (`spur_gear`), multi-part smartphone assemblies (`phone_v2`), procedural robot rigs (`stylized_robot`), organic sculpted characters (`owl_figurine`), and curved loft/tube foliage (`potted_plant`).
- [`harness.py`](harness.py): Compiles reference or candidate scenes through `engine_core.compile.compile_file(..., verify_geometry=True)`, collects Stage 1 diagnostics and spatial warnings, and summarizes pass/fail results.

## Running the Harness

From the repository root (with editable packages installed):

```bash
python -m benchmarks.model_agent_bench.harness
```

See also `tests/test_g3_budgets_and_bench.py` for automated G3 benchmark budget and validation assertions.
