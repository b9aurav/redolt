# Redolt Studio Architecture (`apps/studio/`)

Redolt Studio is a pure static, zero-backend client-side Open Agentic Website backed by WebAssembly workers (Pyodide CPython + `manifold-3d`), a live Three.js viewport (`engine_three`), and Open Agentic Web discovery + confirmation UX (`public/runtime/`).

## 1. Security, Sandboxing, and Runtime Invariants

- **Unmodified runtime (`public/runtime/`):** Vendored verbatim from `cognizant-ai-labs/agentic-web` (commit `e6dff3da8360aa374c775ca04c8e79b584e14475`, Apache-2.0). All Studio customization happens outside `public/runtime/` (`src/main.ts`, `src/styles.css`, `src/ui/composer.ts`, `src/transport/llm-fetch.ts`).
- **Zero `SharedArrayBuffer` / COOP / COEP:** Static GitHub Pages hosts (`https://b9aurav.github.io/redolt/`) cannot emit custom COOP/COEP headers. `compiler.worker.ts` and `geometry.worker.ts` run single-threaded WASM inside dedicated ES module Web Workers.
- **Zero external CDNs:** Pyodide `0.29.5`, pure-Python wheels, bundled example assets, Three.js, `manifold-3d` WASM, and inline SVG typography are bundled locally inside `apps/studio/dist/`.
- **Strict resource limits (`src/worker/limits.ts`):**
  - Enforces 64 KB / 1,500-line / YAML nesting-depth (`32`) limits on scenes and overrides.
  - Rejects dynamic traversal (`..`, Windows separators) and restricts custom `.model.yaml` writes to `models/<slug>.model.yaml`.
  - Runs a 5-second worker timeout for external bridge checks and rate-limits external `check_scene` origins to 6 calls/minute.
  - Caps in-session agent `check_scene` calls at `MAX_CHECKS_PER_TURN = 2` (`TurnCheckLimiter`) so models read compiler enum hints instead of brute-forcing presets.
- **Untrusted draft isolation:** `website_check_scene` and pre-confirmation checks inside `website_patch_yaml`, `website_apply_bundle`, `website_update_scene_yaml`, and `website_update_model_yaml` validate in isolated compiler state. Failed drafts never mutate live editor tabs, gutter markers, or the `Problems` panel.
- **Confirmation-gated writes & modal-pausable timer (`src/actions/confirm-queue.ts`):**
  - All file mutations (`patch_yaml`, `apply_bundle`, `load_example_scene`, `update_scene_yaml`, `update_model_yaml`) validate BEFORE opening a confirmation dialog and are serialized through `ConfirmationManager` (FIFO queue).
  - `PausableRunTimer` tracks an active budget of `180_000 ms` per message, suspending countdown while the visitor reviews a confirmation modal and cancelling stale pending modals on timeout, `Stop`, or `New chat`.

## 2. Browser Execution Pipeline

```text
User YAML / Agent Action
   |
   +--> [compiler.worker.ts] (Pyodide 0.29.5 + redolt_ir / redolt_geometry / redolt_core)
   |         |  Produces SceneIR + Diagnostics (with allowed enum lists & line:col spans)
   |         v
   +--> [geometry.worker.ts] (manifold-3d WASM, when IR contains extrude/lathe/csg/sdf)
   |         |  Evaluates CSG boolean trees & levelSet SDF voxel grids (capped at 262,144 voxels)
   |         v
   +--> [src/ui/viewport.ts + packages/engine_three]
             |  Renders Three.js WebGL2 scene inside canonical worldRoot (-pi/2 X rotation),
             |  full-resolution optical transmission, adaptive shadow frustums, and 60fps HUD
```

## 3. UI & Workspace Modules

- **Topbar & Navigation (`index.html`, `src/ui/examples-menu.ts`, `src/actions/llm-status.ts`):**
  - Inline SVG branding (`#FF551A` glyph + Saira wordmark outlines), live Pyodide readiness indicator, unified `Model` status pill synchronized with the Assistant header badge (`No key`, `Ready`, `Connected`, `Timed out`, `Call failed`, `Invalid key`), `Examples` popover menu (never freezes on stale preset labels), `New Scene` reset, and `Export` ZIP generator.
- **Viewport & Reactive HUD (`src/ui/viewport.ts`, `src/main.ts`):**
  - Top-left collapsible telemetry badge (`<scene> · <N> nodes · <M> meshes`) that clears stale preset names immediately on custom edits or `New Scene`.
  - Camera preset buttons (`Left`, `Front`, `Top`, `Reset`, plus `Shot Camera` / `Orbit Inspect` toggle) and timeline scrubber with `Pause`/`Play` and native Fullscreen toggle (`F` hotkey with CSS fixed-position fallback).
- **Multi-Tab YAML Editor & Export Modal (`src/ui/editor.ts`, `src/ui/export-modal.ts`, `src/export/`):**
  - Tabbed editing for the active `.yaml` scene and imported `models/*.model.yaml` files with syntax-highlighted overlay, line gutter error indicators, collapsible `Problems` panel, and `+ New` popover for scaffolding blank scenes or models.
  - **Export Scene Modal** (`Export` button) offers two paths: (1) **Quick Preview Video (Browser)** (`src/export/preview-video.ts` via `canvas.captureStream(30)` + `MediaRecorder`) with friendly codec labels (`MP4 (H.264)`, `WebM (VP9)`, `WebM (VP8)`, `WebM`), live progress, cancel cleanup, and automatic banner resets on scene switch or modal close/reopen; and (2) **High-Quality Render (Blender)** for `.zip` project bundle download (`src/export/bundle.ts` + `src/export/zip.ts`) with copyable setup (`Python 3.11+`, `Blender 5.0+` via `PATH` or `REDOLT_BLENDER_BIN`), unzipped `redolt check <scene>.yaml --verify-geometry`, and `redolt render <scene>.yaml` commands.
- **Assistant Composer, Streaming BYOK & Activity UI (`src/ui/composer.ts`, `src/transport/llm-fetch.ts`, `src/activity-tracker.ts`, `src/actions/run-status.ts`):**
  - Auto-resizing multiline `<textarea>` (`Enter` to send, `Shift+Enter` newline, `New chat`, `Stop` abort button) plus live step-status indicator (`Routing request…`, `Drafting 3D changes…`, `Waiting for your approval…`).
  - Provider-agnostic SSE streaming middleware (`src/transport/llm-fetch.ts`): sends `stream: true`, `max_tokens: 8192`, `reasoning_effort: "low"`, avoids hardcoded `temperature`, resets a `60s` TTFT/idle-chunk watchdog per stream chunk, preserves provider extension fields on multi-turn tool calls, caches HTTP 400 unsupported optional params per `(endpoint, model)`, and logs sanitized request diagnostics into the Developer Execution Log.

## 4. Surgical Patching vs. Bundle Authoring (`src/catalog/yaml-patch.ts`)

- **`website_patch_yaml`:** Performs in-memory YAML dot-path updates for visuals (`color`, `metallic`, `roughness`, `transmission`, `ior`), lighting/camera/video/actions/story/controls/states, and existing scalar params while strictly blocking geometry-destructive edits (`op`, `shape`, `profile`, `path`, `size`, `anchors`, `parts` replacement, prototype keys, or file creation) with `E_PATCH_BLOCKED`.
- **`website_apply_bundle`:** Validates new or rewritten `models/*.model.yaml` files and replacement `scene_yaml` together (`verify_geometry: true`) before opening a single consolidated confirmation dialog (`summary` optional with deterministic filename fallback).

## 5. Multi-Agent Network (`agent/redolt_studio.hocon`)

Generated into `public/redolt_studio.network.json` via `build_network.mjs`:

1. `studio_director` (`front_man`): Coordinates read-only queries, `set_camera_view`, and specialist delegation with `cruse` UI widgets enabled. Enforces current-turn write honesty and immediate stop on HTTP 402 budget refusal.
2. `scene_author`: Authors scenes and models (`website_patch_yaml` for edits, `website_apply_bundle` for new geometry/scenes), respects bottom-up `+Z` stacking and anchor-based multi-part rotations, never calls `render_cruse`, and never brute-forces `website_check_scene`.
3. `scene_validator`: Read-only diagnostic and spatial/geometry (`verify_geometry: true`) auditor returning exact line:col patch prescriptions.
4. `lookdev_agent`: Read-only camera frustum (`in_frame`, `viewport_height_pct`, `clipped_edges`) and lighting reviewer.

## 6. Cross-Origin Action Bridge (`src/bridge/`)

`public/bridge/action-bridge.html` and `public/bridge/agent-manifest.json` expose five safe actions over iframe `MessageChannel` to partner Open Agentic Websites (verified against [`apps/studio-caller/`](../studio-caller/)):
- Unauthenticated cross-origin reads (`["*"]`): `check_scene`, `get_model_yaml`, `list_available_models`, `get_scene_metadata`.
- Origin-allowlisted confirmed write (`confirmsInWindow: true`): `update_scene_yaml`, which opens a top-level confirmation UI (`src/bridge/update-window.ts`) on Redolt Studio's own origin before writing via `localStorage` / `BroadcastChannel`.
