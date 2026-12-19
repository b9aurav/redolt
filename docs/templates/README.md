# {{NAME}}

Config-driven 3D animation compiler and headless Blender executor.

## Quick Start

```bash
pip install -e packages/engine_ir -e packages/engine_geometry -e packages/engine_core
{{CLI}} check examples/owl_and_plant_cinematic.yaml
{{CLI}} compile examples/owl_and_plant_cinematic.yaml

# Optional: interactive Three.js preview + split YAML editor
cd packages/engine_three && npm install && npm run build && cd ../..
{{CLI}} export-web examples --approx --watch
```

## License

This repository uses one license per package. Each package folder contains its own `LICENSE` file (canonical texts are also in `LICENSES/`):

| Package / path | License | Scope |
| :--- | :--- | :--- |
| `packages/engine_ir/` | MIT | Scene models and schema |
| `packages/engine_core/` | MIT | YAML parser, compiler, and CLI |
| `packages/engine_geometry/` | MIT | Standard-library geometry kernel |
| `packages/engine_three/` | MIT | Local editor and Three.js preview |
| `packages/engine_blender/` | GPL-3.0-or-later | Blender 5.x renderer adapter (all `import bpy` code) |
| `examples/`, `docs/` | MIT, except third-party files listed in `THIRD_PARTY.md` | Sample scenes and documentation |

This layout is designed so that the MIT packages stay free of `bpy`: the CLI runs `engine_blender` in a separate subprocess using the compiled scene file, and the GPL-3.0-or-later adapter imports the permissive MIT geometry kernel. Blender is not bundled; install Blender 5.x separately. If you only use the YAML toolchain and the web preview, only the MIT licenses apply.

- **Your renders belong to you:** Rendered images, videos, and 3D assets you create with this tool (including renders produced via Blender) are your own work and are not subject to the GPL.
- **Contributions:** Contributions are accepted under the target package's license with a DCO `Signed-off-by` commit sign-off. See [`CONTRIBUTING.md`](CONTRIBUTING.md).
- **Trademarks:** The project name and logo are not covered by the MIT or GPL licenses.
- **Third-party code & assets:** See [`THIRD_PARTY.md`](THIRD_PARTY.md) for licenses of third-party dependencies and any third-party files in `examples/` or `docs/`.
