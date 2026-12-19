# {{NAME}}

**Write parametric 3D scenes and animations in YAML. Preview live in Three.js, render reproducibly in headless Blender.**

https://github.com/user-attachments/assets/78da837b-ae2d-49fb-8531-a9072aa2e158

{{NAME}} compiles declarative YAML scene files into deterministic 3D scenes—giving you a fast, split-screen browser editor for iterating on geometry, PBR materials, lighting, and camera shots, and headless Blender 5.x execution for final studio renders.

## Highlights

- **Parametric YAML scenes** — Define reusable `params`, hard-surface geometry, PBR materials, lighting presets, and multi-shot camera timelines in plain, Git-diffable text.
- **Live browser preview** — Split-screen YAML editor + Three.js viewport with hot-reload and inline schema validation hints as you type.
- **Reproducible Blender renders** — Render the exact same scene headlessly through Blender 5.x without manual GUI clicks.
- **Clean MIT / GPL boundary** — Core compiler, geometry kernel, and web preview are MIT-licensed with zero `bpy` imports.

## Example

The snippet below imports the `audio_dial` model defined in `examples/models/audio_dial.model.yaml`:

```yaml
import: [models/audio_dial.model.yaml]

objects:
  rotary_dial:
    use: audio_dial
    params:
      knurl_count: 24
      dial_height: 0.038
      dial_color: "#262834"
      accent_color: "blue"

scene:
  light: studio

camera:
  view: three_quarter
  shot: close
  look_at: rotary_dial
```

*(See [`examples/`](examples/) for complete, runnable scenes)*

## Requirements

- **Python 3.11+** (for the YAML compiler and CLI)
- **Node.js 20+** (optional — only needed to build the interactive Three.js preview)
- **Blender 5.x** (optional — tested on 5.2 and 5.3; Blender 4.x and earlier are not supported. Install separately; only needed for final headless renders)

## Quick Start

### 1. Clone and install the core CLI

```bash
git clone https://github.com/b9aurav/{{SLUG}}.git
cd {{SLUG}}

pip install -e packages/engine_ir -e packages/engine_geometry -e packages/engine_core
```

*(`engine_core` provides the `{{CLI}}` CLI entry point.)*

### 2. Validate and compile a scene

```bash
{{CLI}} check examples/demo_showcase.yaml
{{CLI}} compile examples/demo_showcase.yaml
```

*(Run `{{CLI}} --help` to see all available commands, including headless Blender rendering.)*

### 3. Launch the interactive Three.js preview + live YAML editor

```bash
cd packages/engine_three && npm install && npm run build && cd ../..
{{CLI}} export-web examples --approx --watch
```

Edit any YAML file in `examples/` (or directly in the browser editor) to see the 3D viewport hot-reload in real time.

## Authoring with AI

Paste [`docs/llms_models.md`](docs/llms_models.md) into Claude/ChatGPT, or point your coding agent at it (and [`AGENTS.md`](AGENTS.md)), then validate generated scenes with:
```bash
{{CLI}} check scene.yaml --verify-geometry --json
```

## License

{{NAME}} uses one license per package so the core toolchain stays MIT-licensed and free of `bpy` imports:

- **MIT:** `engine_ir`, `engine_core`, `engine_geometry`, `engine_three`, `examples/`, and `docs/`
- **GPL-3.0-or-later:** `engine_blender` (runs in a separate Blender 5.x subprocess; Blender is not bundled)
- **Your renders belong to you:** Output images, videos, and 3D assets are not subject to the GPL.

See [`LICENSE`](LICENSE) (and [`LICENSES/`](LICENSES/)) for the full license breakdown, [`THIRD_PARTY.md`](THIRD_PARTY.md) for third-party notices, and [`CONTRIBUTING.md`](CONTRIBUTING.md) for DCO sign-off guidelines.
