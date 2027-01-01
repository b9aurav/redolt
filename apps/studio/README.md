# Redolt Studio (`apps/studio/`)

Client-side Open Agentic Website for authoring, validating, and previewing parametric Redolt 3D scenes in a browser, with zero backend server and zero external CDN calls at runtime.

- **Live deployment:** [https://b9aurav.github.io/redolt/](https://b9aurav.github.io/redolt/)
- **Demo Video (1:45):** [https://youtu.be/ViGgsvRKeQY](https://youtu.be/ViGgsvRKeQY)
- **Source & spec root:** [`apps/studio/`](./)
- **Studio architecture details:** [`apps/studio/ARCHITECTURE.md`](ARCHITECTURE.md)

## Quick Start (Local Development)

From the repository root:

```bash
# 1. Stage self-hosted Pyodide 0.29.5 + local Redolt Python wheels + preload examples
python apps/studio/scripts/prepare_pyodide.py

# 2. Typecheck & build the shared Three.js player package
cd packages/engine_three
npm ci
npm run typecheck
npm run build
cd ../..

# 3. Install Studio dependencies, run guardrail tests, and start Vite dev server
cd apps/studio
npm ci
npm test
npm run dev
```

Vite serves the app under the configured base path (default `/redolt/` from `VITE_BASE_PATH`), e.g. `http://localhost:5173/redolt/`.

### Production Build & Cross-Origin Bridge Serving

Build static production output into `apps/studio/dist/`:

```bash
cd apps/studio
npm run build
```

When testing cross-origin caller flows (for example [`apps/studio-caller/`](../studio-caller/)), serve the built static directory with CORS headers enabled (such as `serve_site.mjs` from `agentic-web`):

```bash
node "$AGENTIC_WEB_DIR/skills/agentify-website/scripts/serve_site.mjs" \
  apps/studio/dist --port 8081
```

Cross-origin bridge manifest discovery requires CORS access for `agent-manifest.json`, `redolt_studio.network.json`, and `bridge/agent-manifest.json`, plus frameability for `bridge/action-bridge.html`. Note that Redolt Studio uses single-threaded WASM inside dedicated Web Workers (no `SharedArrayBuffer`, so `COOP`/`COEP` headers are not required and GitHub Pages works out of the box).

## Rebuilding Agent Discovery Artifacts

[`agent/redolt_studio.hocon`](agent/redolt_studio.hocon) is the source of truth for the multi-agent network (`studio_director` coordinator + `scene_author`, `scene_validator`, `lookdev_agent` specialists). Whenever you edit `agent/redolt_studio.hocon`, regenerate `public/redolt_studio.network.json`, `public/bridge/action-bridge.html`, `public/bridge/agent-manifest.json`, `public/agent-mcp.json`, and `public/.well-known/*` instead of editing them by hand:

```bash
cd apps/studio
node "$AGENTIC_WEB_DIR/skills/agentify-website/scripts/build_network.mjs" \
  agent/redolt_studio.hocon \
  --manifest public/agent-manifest.json \
  --runtime public/runtime \
  --out public/redolt_studio.network.json

node "$AGENTIC_WEB_DIR/skills/agentify-website/scripts/build_network.mjs" \
  agent/redolt_studio.hocon \
  --manifest public/agent-manifest.json \
  --runtime public/runtime \
  --out public/redolt_studio.network.json \
  --check
```

Never edit `public/runtime/` directly (vendored unmodified from `cognizant-ai-labs/agentic-web`; see [`public/runtime/PIN`](public/runtime/PIN)).

## Registered Website Actions (`website_*`)

Local actions are registered in [`src/actions/site-actions.ts`](src/actions/site-actions.ts). Nine actions are advertised to agents in `public/agent-manifest.json` (`agentTools`), while legacy replacement actions (`update_scene_yaml`, `update_model_yaml`) remain registered for compatibility and cross-origin bridge support in [`src/bridge/bridge-actions.ts`](src/bridge/bridge-actions.ts):

| Action (`website_*`) | Effect | Modal Gate | Availability | Purpose & Arguments |
|---|---|---|---|---|
| `get_scene_yaml` | `read` | No | `local-only` | Reads active scene YAML text, filename, version, line count, and byte length |
| `get_model_yaml` | `read` | No | `local-only` + `bridge` | Reads `models/<slug>.model.yaml` (`path`) from editor tabs or bundled catalog |
| `check_scene` | `read` | No | `local-only` + `bridge` | Isolated Stage 1 compilation + spatial validation (`yaml?`, `model_overrides?`, `verify_geometry?`; capped at 2 calls per turn locally, rate-limited at 6/min over bridge) |
| `list_available_models` | `read` | No | `local-only` + `bridge` | Lists bundled, workspace-local, and `builtin:*` parametric models with param names |
| `get_scene_metadata` | `read` | No | `local-only` + `bridge` | Returns compiled objects, Z-up bounding extents, cameras/frustum telemetry, lights, and video timing |
| `set_camera_view` | `write` | No | `local-only` | Reversible viewport camera preset switch (`front`, `back`, `left`, `right`, `top`, `three_quarter`, `close`, `medium`, `wide`, `reset`) |
| `patch_yaml` | `irreversible` | Yes | `local-only` | Dot-path AST patch (`patches: [{file, path, value}]`) preserving geometry/comments; validated before confirmation |
| `apply_bundle` | `irreversible` | Yes | `local-only` | Atomic multi-file write (`models?: [{path, yaml}]`, `scene_yaml?`, `summary?`) validated with `verify_geometry: true` before confirmation |
| `load_example_scene` | `irreversible` | Yes | `local-only` | Replaces active workspace with a bundled example scene (`example`) after confirmation |
| `update_scene_yaml` | `irreversible` | Yes | `local-only` + `bridge` | Legacy full-scene replacement (`yaml`, optional `summary`); bridge opens a top-level confirmation window on Redolt's origin |
| `update_model_yaml` | `irreversible` | Yes | `local-only` | Legacy single-model upsert (`path`, `yaml`, optional `summary`) |

## Workspace Directory Layout

- `index.html`, `src/main.ts`, `src/styles.css`: Main split-pane Studio shell, toolbar, Examples popover, reactive viewport HUD, fullscreen toggle (`F` shortcut), YAML editor tabs, Problems drawer, and assistant slot mounting.
- `src/worker/`: Dedicated Web Workers: `compiler.worker.ts` (Pyodide Stage 1 compiler) and `geometry.worker.ts` (`manifold-3d` WASM evaluator for `extrude`, `lathe`, `csg`, `sdf`) plus `limits.ts` and `protocol.ts`.
- `src/actions/`: `site-actions.ts`, `confirm-queue.ts` (FIFO modal queue + 180s modal-pausable active timer), `llm-status.ts`, and `run-status.ts`.
- `src/transport/`: `llm-fetch.ts` (provider-agnostic SSE/JSON BYOK fetch middleware with 60s TTFT/idle watchdog and HTTP 400 param fallback cache) and `studio-transport.ts`.
- `src/catalog/`: Bundled examples catalog, model parameter extraction, metadata snapshots, YAML templates, and safe dot-path `yaml-patch.ts`.
- `src/ui/`: `composer.ts`, `editor.ts`, `examples-menu.ts`, `export-modal.ts`, `icons.ts`, and `viewport.ts`.
- `src/export/`: `bundle.ts` and `zip.ts` for exporting reproducible multi-file `.zip` project bundles for local Blender rendering (`redolt check <scene>.yaml --verify-geometry` and `redolt render <scene>.yaml`), plus `preview-video.ts` for client-side WebGL viewport capture (`MediaRecorder` + `captureStream`).
- **Two-Tab Export Scene Modal (`Export` toolbar button):**
  1. **Quick Preview Video (Browser):** Records the live Three.js viewport at 30 fps (`MP4 (H.264)` or `WebM (VP9)` / `WebM (VP8)` / `WebM` detected dynamically via `MediaRecorder.isTypeSupported`) with timeline reset/restore and clean cancellation. Shows an explicit fallback notice directing to Option B if `captureStream` or `MediaRecorder` is unsupported.
  2. **High-Quality Render (Blender):** Downloads a `.zip` YAML bundle containing the active scene and imported `models/*.model.yaml` files alongside copyable setup (`Python 3.11+` + `Blender 5.0+` on `PATH` or `REDOLT_BLENDER_BIN`), unzipped `redolt check <scene>.yaml --verify-geometry`, and `redolt render <scene>.yaml` commands.
- `src/bridge/`: `bridge-actions.ts` and `update-window.ts` for cross-origin Open Agentic Web invocation.
- `tests/guardrails.test.ts`: Guardrail, confirmation-queue, timer, patch validator, BYOK streaming, and prompt integrity tests.

## Running Tests & Typecheck

```bash
cd apps/studio
npx tsc --noEmit
npm test
npm run build
```

Both `npm test` (which bundles and executes `tests/guardrails.test.ts` with `node --test`) and `npm run build` (`tsc --noEmit && vite build`) run cleanly offline once `public/pyodide/` and `public/py/` have been prepared by `prepare_pyodide.py`.
