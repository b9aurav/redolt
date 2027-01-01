# Getting Started with {{NAME}}

## 1. Try {{NAME}} Studio in Your Browser

Open **[https://b9aurav.github.io/redolt/](https://b9aurav.github.io/redolt/)** to edit, validate, and preview YAML scenes and parametric `.model.yaml` parts in real time (zero backend server; runs Pyodide WASM + `manifold-3d` WASM + Three.js locally in your browser). See [`apps/studio/README.md`](../apps/studio/README.md) for local Vite development and Open Agentic Web setup.

## 2. Install the Local CLI (Python 3.11+)

```bash
pip install -e packages/engine_ir -e packages/engine_geometry -e packages/engine_core
```

Run `{{CLI}} --help` to inspect all subcommands. Common workflows:

```bash
# Scaffold a starter project in a new folder
{{CLI}} init my_scene

# Validate YAML syntax, schema, spatial bounds, and manifold geometry
{{CLI}} check examples/demo_showcase.yaml --verify-geometry --json

# Compile deterministic Stage 1 Intermediate Representation (.ir.json)
{{CLI}} compile examples/demo_showcase.yaml -o scene_ir.json

# Export and serve interactive Three.js preview with live reload
cd packages/engine_three && npm ci && npm run build && cd ../..
{{CLI}} export-web examples/demo_showcase.yaml --approx --watch

# Render with local Blender 5.x (EEVEE preview or Cycles final render)
{{CLI}} preview examples/demo_showcase.yaml --frame 0
{{CLI}} render examples/demo_showcase.yaml
```

All generated project files use `{{SLUG}}` workspace conventions. See [`docs/llms_models.md`](llms_models.md) for the parametric model specification.
