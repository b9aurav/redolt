# <img src="apps/studio/public/logo.svg" alt="{{NAME}} logo" width="30" height="30" align="absmiddle" /> {{NAME}} & {{NAME}} Studio

**Declarative parametric 3D scenes in YAML. Browser-native AI authoring with Open Agentic Web discovery, WebAssembly compilation, live Three.js preview, and headless Blender 5.x renders.**

- **Live {{NAME}} Studio:** [https://b9aurav.github.io/redolt/](https://b9aurav.github.io/redolt/)
- **Demo Video (1:45):** [https://youtu.be/ViGgsvRKeQY](https://youtu.be/ViGgsvRKeQY)
- **Agent Manifest:** [https://b9aurav.github.io/redolt/agent-manifest.json](https://b9aurav.github.io/redolt/agent-manifest.json)
- **Studio Architecture & Actions:** [`apps/studio/README.md`](apps/studio/README.md) | [`apps/studio/ARCHITECTURE.md`](apps/studio/ARCHITECTURE.md)
- **System Architecture & Spec:** [`ARCHITECTURE.md`](ARCHITECTURE.md) | [`docs/llms_models.md`](docs/llms_models.md)

<!-- TODO: Add annotated screenshots under docs/images/ (Studio split-pane workspace, confirmation diff modal, Developer execution trace) -->

---

## Why Browser-Native Declarative 3D?

Handcrafted 3D scenes normally force a choice between brittle procedural scripts, opaque binary files, or server-locked SaaS tools. {{NAME}} separates scene intent from rendering:

- **Git-diffable declarative YAML:** Scenes (`.yaml`) and reusable parametric components (`models/*.model.yaml`) define solids (`rounded_box`, `cylinder`, `cone`, `revolve`, `extrude`, `tube`, `loft`, `sdf`, `csg`, `.glb` assets), PBR materials, studio lighting, multi-shot camera cuts, and keyframed animations in plain text.
- **Zero-backend browser compilation & preview:** {{NAME}} Studio compiles YAML client-side inside a self-hosted **Pyodide 0.29.5** Web Worker (`compiler.worker.ts`), evaluates complex manifold booleans and voxel SDFs in a dedicated **`manifold-3d` WASM** Web Worker (`geometry.worker.ts`), and renders in real time via **`engine_three`** (Three.js WebGL2). Zero server round-trips, zero external CDNs, and zero `SharedArrayBuffer` / COOP / COEP requirements.
- **Human-in-the-loop Open Agentic Web assistants:** Visitors bring their own key (Otari OAuth, OpenRouter OAuth free tier, Google AI Studio, Groq, OpenAI, Anthropic, or custom OpenAI-compatible endpoints) and steer a multi-agent Neuro-SAN network (`studio_director`, `scene_author`, `scene_validator`, `lookdev_agent`) where every file write is validated first and gated behind an explicit confirmation diff dialog.
- **Two-path Export (Browser Preview Video + Local Blender 5.x):** Click **Export** in Studio to open the two-tab **Export Scene** modal:
  1. **Quick Preview Video (Browser):** Client-side WebGL viewport capture (`canvas.captureStream` + `MediaRecorder`), zero server upload, saving `MP4 (H.264)` or `WebM` directly from the browser.
  2. **High-Quality Render (Blender):** One-click `.zip` YAML bundle download preserving `models/*.model.yaml` imports, paired with copyable one-time setup, `{{CLI}} check`, and `{{CLI}} render` commands for full Cycles/EEVEE renders (see [Local CLI, Three.js Watch Mode, and Blender Rendering](#local-cli-threejs-watch-mode-and-blender-rendering)).

---

## Try {{NAME}} Studio Live (2-Minute Quickstart)

1. Open **[https://b9aurav.github.io/redolt/](https://b9aurav.github.io/redolt/)** in a modern desktop browser. Wait until the top bar displays `Ready`.
2. Click **Model** in the top bar (or open **AI model settings** in the right-hand Assistant panel):
   - Use **Connect with OpenRouter** (OAuth PKCE, free tier available) or **Connect with Otari** (OAuth PKCE), or paste an API key from **Google AI Studio**, **Groq**, **OpenAI**, **Anthropic**, or a custom OpenAI-compatible endpoint under Advanced settings. Keys stay strictly in your browser.
   - For accurate 3D YAML authoring, use a strong tool-calling coding model (frontier API models or 24B+ open-weight coding models).
3. Load a scene from **Examples** (`audio_dial`, `showcase_phone_v2`, `owl_and_plant_cinematic`, `cinema_camera_showcase`, `five_layer_geometry_showcase`, etc.) or click **New Scene** to start from scratch.
4. Ask the assistant naturally, for example:
   - *"Switch the 3D preview camera to the top view."*
   - *"Change the rotary dial body to brushed copper with warm rim lighting."*
   - *"Create a custom knurled brass pedestal model and place the current hero object on top of it."*
   - *"Audit this scene for spatial overlaps, schema errors, and camera clipping."*
5. Inspect the proposed file diff in the confirmation modal before approving the action (**Apply bundle**, **Apply patch**, or **Load example scene**). Use **Shot Camera / Orbit Inspect**, **Pause / Play** and the bottom playback scrubber, **`F` (Fullscreen)**, the **Developer** drawer (live execution trace and outgoing request telemetry), and **Export** to inspect the scene, record a quick browser preview video, or download the `.zip` bundle for local rendering (see [Local CLI setup](#local-cli-threejs-watch-mode-and-blender-rendering)).

---

## Open Agentic Web Challenge Conformance

{{NAME}} Studio ships a complete static Open Agentic Web bundle generated from [`apps/studio/agent/redolt_studio.hocon`](apps/studio/agent/redolt_studio.hocon) alongside a vendored unmodified runtime (`cognizant-ai-labs/agentic-web`):

| Artifact / Capability | Repository Path | Live Challenge URL | Notes |
|---|---|---|---|
| Site Agent Manifest | [`apps/studio/public/agent-manifest.json`](apps/studio/public/agent-manifest.json) | [`agent-manifest.json`](https://b9aurav.github.io/redolt/agent-manifest.json) | Declares `redolt_studio` (`front_man: studio_director`), `agentTools`, and `direct_byok: true`; `peer_policy: closed` restricts **outbound** partner-network calls to local tools only (inbound callers use the Bridge below) |
| Compiled Network Graph | [`apps/studio/public/redolt_studio.network.json`](apps/studio/public/redolt_studio.network.json) | [`redolt_studio.network.json`](https://b9aurav.github.io/redolt/redolt_studio.network.json) | Built via `build_network.mjs` from `redolt_studio.hocon` |
| Well-Known Discovery | [`apps/studio/public/.well-known/nsdeploy.json`](apps/studio/public/.well-known/nsdeploy.json) | [`.well-known/nsdeploy.json`](https://b9aurav.github.io/redolt/.well-known/nsdeploy.json) | Pairs with `.well-known/nsdeploy-agent.json` and `links.json` |
| Static MCP Envelope | [`apps/studio/public/agent-mcp.json`](apps/studio/public/agent-mcp.json) | [`agent-mcp.json`](https://b9aurav.github.io/redolt/agent-mcp.json) | Declares static hosting (`available: false`, WebMCP actions live via page runtime) |
| Pinned Agentic Web Runtime | [`apps/studio/public/runtime/PIN`](apps/studio/public/runtime/PIN) | [`runtime/index.js`](https://b9aurav.github.io/redolt/runtime/index.js) | Vendored Apache-2.0 runtime (`cognizant-ai-labs/agentic-web` commit `588a6b15`) |
| Site Action Registry | [`apps/studio/src/actions/site-actions.ts`](apps/studio/src/actions/site-actions.ts) | `site-actions.js` bundle | Registers 11 typed `website_*` actions (9 in `agentTools` + 2 legacy write compatibility actions) |
| Cross-Origin Action Bridge | [`apps/studio/public/bridge/action-bridge.html`](apps/studio/public/bridge/action-bridge.html) | [`bridge/action-bridge.html`](https://b9aurav.github.io/redolt/bridge/action-bridge.html) | Frameable bridge + `bridge/agent-manifest.json` + top-level origin confirmation window (`update-window.ts`) |
| Cross-Origin Caller App | [`apps/studio-caller/`](apps/studio-caller/) | Reference two-origin caller | Standalone site calling `redolt_studio` cross-origin with origin allowlist & read-only/confirmed split |

---

## Architecture & Multi-Agent Flow

```mermaid
flowchart LR
  Visitor["Visitor Browser (BYOK Key / OAuth PKCE)"] --> Runtime["Open Agentic Web Runtime (apps/studio/public/runtime)"]
  Runtime --> Director["studio_director (front_man)"]
  Director --> Author["scene_author"]
  Director --> Validator["scene_validator (read-only)"]
  Director --> Lookdev["lookdev_agent (read-only)"]
  Author --> Actions["website_* Actions (patch_yaml / apply_bundle / check_scene)"]
  Validator --> Actions
  Lookdev --> Actions
  Actions --> Gate{"Isolated Pre-Check Valid? -> Visitor Diff Modal"}
  Gate -- Confirmed --> Compiler["Pyodide 0.29.5 Worker (engine_ir + engine_core + engine_geometry)"]
  Compiler --> Geo["manifold-3d WASM Worker (CSG + SDF + Extrude + Lathe)"]
  Geo --> Viewport["Three.js WebGL2 Viewport (engine_three) + Export Video / .zip"]
  Viewport --> Blender["Local Blender 5.x (redolt render scene.yaml)"]
```

### Tool & Safety Contract

All browser agent tools execute locally against sandboxed studio state (details and full parameter tables live in [`apps/studio/README.md`](apps/studio/README.md)):

- **Read & viewport inspection:** `website_get_scene_yaml`, `website_get_model_yaml`, `website_check_scene` (isolated compiler + spatial audit; capped at 2 calls/turn locally and 6 checks/minute over bridge), `website_list_available_models`, `website_get_scene_metadata` (3D bounds + camera frustum telemetry), and `website_set_camera_view`.
- **Confirmation-gated mutations:**
  - `website_patch_yaml`: Dot-path YAML AST edits preserving existing geometry and comments verbatim; blocks geometry-mutation keys (`op`, `profile`, `path`, `anchors`, `parts` replacement) with `E_PATCH_BLOCKED`.
  - `website_apply_bundle`: Atomic multi-file write for new scenes and parametric models (`verify_geometry: true` in isolated memory BEFORE opening the confirmation modal).
  - `website_load_example_scene` (plus compatibility actions `website_update_scene_yaml` and `website_update_model_yaml`).
- **Payload & runtime guardrails:** 64 KB / 1,500-line / depth-32 YAML limits (`src/worker/limits.ts`), `180s` modal-pausable active run budget (`PausableRunTimer`), `60s` TTFT/idle SSE watchdog (`src/transport/llm-fetch.ts`), and an origin-isolated cross-origin confirmation popup for external bridge writes.

---

## The {{NAME}} Compiler & 3D Engine

### Two-Stage Deterministic Pipeline

- **Declarative YAML to Canonical IR (`scene_ir.json`):** Stage 1 parses scenes (`.yaml`) and parameterized models (`models/*.model.yaml`), evaluates typed expressions, resolves `on_top_of` / anchor placement and control orbits, validates spatial overlaps and camera frustums, and verifies manifold topology before emitting versioned `.ir.json`.
- **Single Python Compiler Core Everywhere:** The exact same Python stack (`engine_ir` + `engine_core` + `engine_geometry`) runs both offline in the `{{CLI}}` CLI and client-side inside {{NAME}} Studio's Pyodide 0.29.5 Web Worker, ensuring schema and diagnostic parity across browser and desktop workflows.
- **Two Interchangeable Targets:** Compiled IR drives real-time WebGL2 playback in `engine_three` (paired with `manifold-3d` WASM in Studio) and reproducible headless renders in `engine_blender` (Blender 5.0+, EEVEE and Cycles) validated against capability matrices in `capabilities/`.

### Engine Package Map

| Package | Role & License | Highlights |
|---|---|---|
| [`packages/engine_ir/`](packages/engine_ir/) | IR Schema & Branding (MIT, no `bpy`) | Pydantic v2 IR models (`scene_ir.json`), semantic versioning, migration helpers, and the five-layer Geometry IR (`extrude`, `lathe`, `mesh`, `csg`, `sdf`, normalized `asset`) |
| [`packages/engine_core/`](packages/engine_core/) | Stage 1 Compiler & CLI (MIT, no `bpy`) | YAML 1.2 line-tracked parser, expression/param expansion, `on_top_of` & anchor/control pivots, timeline/cut compiler, frustum/spatial checks, target capability checks, and `web_export` / `render` orchestration |
| [`packages/engine_geometry/`](packages/engine_geometry/) | Parametric Mesh Kernel (MIT, no `bpy`) | Pure-stdlib solid generator (`rounded_box`, `cylinder`, `cone`, `revolve`, `extrude`, `tube`, `loft`, `sdf`), modifiers (`orient`, `rotate_deg`, `mirror`, `array`), crease normals, `MeshCache`, and manifold checks |
| [`packages/engine_three/`](packages/engine_three/) | Interactive WebGL2 Player (MIT, no `bpy`) | Canonical Z-up `worldRoot` mapping, `EMSH` binary mesh decoder, `QUAD`/`LINEAR`/`CONSTANT` track & cut evaluator, optical transmission PBR, morph targets, and browser video/watch playback |
| [`packages/engine_blender/`](packages/engine_blender/) | Stage 2 Blender Executor (GPL-3.0-or-later) | Isolated Blender 5.x subprocess worker (`5.2`/`5.3` tested) for EEVEE/Cycles renders, Boolean `cut` differences, `bend` deforms, `manifold3d` solids, HDRI/Nishita skies, DoF, compositing, and `.assetinfo.json` inspection |

See [`ARCHITECTURE.md`](ARCHITECTURE.md), [`capabilities/README.md`](capabilities/README.md), and [`docs/llms_models.md`](docs/llms_models.md) for full specification and capability details.

### Declarative Scene Snapshot

Below is a complete, validated 16-line {{NAME}} scene (`{{CLI}} check <scene>.yaml --verify-geometry` -> `status: ok`, `0` warnings):

```yaml
video: {length: 4s, fps: 24, size: 1280x720, quality: low, seed: 1}
objects:
  plinth:
    position: center
    parts:
      base: {shape: cylinder, size: [0.36, 0.36, 0.04], segments: 48, color: "#1B1F27", roughness: 0.7}
  dial:
    on_top_of: plinth
    parts:
      knob: {shape: box, size: [0.14, 0.14, 0.08], color: "#FF551A", metallic: 0.85, roughness: 0.25}
    controls: {spin: {part: knob, type: rotate, axis: z, pivot: center}}
    states: {start: {spin: 0}, turned: {spin: 360}}
story: [{object: dial, from: start, to: turned, time: 0-4s}]
scene: {background: "#0F131A", floor: {color: "#151A23"}, light: studio_soft}
camera: {view: three_quarter, shot: medium, fit: box, look_at: dial}
output: preview.mp4
```

---

## Local CLI, Three.js Watch Mode, and Blender Rendering

### 1. Install the Python CLI (`Python 3.11+`)

```bash
git clone https://github.com/b9aurav/{{SLUG}}.git
cd {{SLUG}}

pip install -e packages/engine_ir -e packages/engine_geometry -e packages/engine_core
```

*(`packages/engine_blender` is located automatically from the cloned repository when rendering; if `{{CLI}}` is not on your `PATH`, invoke commands with `python -m engine_core.cli` instead.)*

### 2. Validate, Compile, and Preview Locally

*(When working from an exported Studio `.zip` archive, unzip it first and run `check` / `render` from inside the unzipped bundle directory or pass the path to the unzipped `.yaml` file. Headless renders require Blender 5.0+, tested on 5.2 and 5.3, on `PATH` or configured via `REDOLT_BLENDER_BIN`.)*

```bash
# Stage 1 validation + manifold geometry verification
{{CLI}} check examples/demo_showcase.yaml --verify-geometry --json

# Compile deterministic Stage 1 Intermediate Representation (.ir.json)
{{CLI}} compile examples/demo_showcase.yaml

# Interactive Three.js web preview with live reload on file edits
cd packages/engine_three && npm ci && npm run build && cd ../..
{{CLI}} export-web examples/demo_showcase.yaml --approx --watch

# Headless Blender 5.x renders (requires Blender 5.0+, tested on 5.2 and 5.3)
{{CLI}} preview examples/demo_showcase.yaml --frame 0
{{CLI}} render examples/demo_showcase.yaml
```

*(Run `{{CLI}} --help` for `assets add`, `frame-strip`, `init`, and `migrate-ir` subcommands.)*

### 3. Run {{NAME}} Studio Locally (`Node 22+`, `Python 3.13+`)

```bash
python apps/studio/scripts/prepare_pyodide.py
cd packages/engine_three && npm ci && npm run build && cd ../..
cd apps/studio && npm ci && npm test && npm run dev
```

---

## Testing & Model Authoring Benchmarks

- **Architecture boundaries & branding checks:**
  ```bash
  pytest tests/test_m0_boundaries.py tests/test_m0_branding.py -q
  python scripts/apply_branding.py --check
  ```
- **Stage 1 + Three.js target tests (auto-skips Blender tests when Blender 5.x is absent):**
  ```bash
  pytest -q
  cd packages/engine_three && npm run typecheck && npm run build && cd ../..
  ```
- **Studio guardrails & production bundle:**
  ```bash
  cd apps/studio && npm test && npm run build && cd ../..
  ```
- **Single-prompt model authoring benchmark (`benchmarks/model_agent_bench/`):**
  ```bash
  python -m benchmarks.model_agent_bench.harness
  ```
  *(See [`benchmarks/model_agent_bench/README.md`](benchmarks/model_agent_bench/README.md) and [`capabilities/README.md`](capabilities/README.md).)*

---

## License

{{NAME}} uses per-package licensing so the core compiler, procedural kernel, Studio app, Three.js player, capabilities, and benchmarks stay MIT-licensed with zero `bpy` imports:

- **MIT:** `packages/engine_ir`, `packages/engine_core`, `packages/engine_geometry`, `packages/engine_three`, `apps/studio` (excluding vendored Apache-2.0 `public/runtime/` and bundled Pyodide/WASM assets), `apps/studio-caller` (excluding `public/runtime/`), `capabilities/`, `benchmarks/`, `examples/`, and `docs/`
- **GPL-3.0-or-later:** `packages/engine_blender` (executes exclusively in a separate headless Blender 5.x subprocess; Blender is not bundled)
- **Apache-2.0:** `apps/studio/public/runtime/` and `apps/studio-caller/public/runtime/` (`cognizant-ai-labs/agentic-web`)
- **Output Ownership:** Rendered frames, videos, exported bundles, and compiled IR/mesh files belong to you and are not subject to the GPL.

See [`LICENSE`](LICENSE), [`LICENSES/`](LICENSES/), [`THIRD_PARTY.md`](THIRD_PARTY.md), and [`CONTRIBUTING.md`](CONTRIBUTING.md).
