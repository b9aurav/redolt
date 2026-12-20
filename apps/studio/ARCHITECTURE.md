# ARCHITECTURE.md: Redolt Studio (`apps/studio/`)

Status: Phases S1 (Conformance-First Minimal Deploy), S2 (Self-Hosted Pyodide Compiler, Guardrails, Inline Diagnostics & Scripted Replay), and S3 (Bridge Action Sharing & Cross-Origin Caller `apps/studio-caller/`) implemented.
Written for contributors and AI coding agents. Read both the root `ARCHITECTURE.md` and this file before modifying `apps/studio/`.

## 0. Rules for Implementation

1. **Do not add AI or agent-network code to `packages/engine_three`.** `engine_three` remains a zero-AI, MIT-licensed Three.js viewer and local `--watch` editor. `apps/studio/` wraps it.
2. **Never add a backend server or proxy.** All YAML validation, geometry compilation, scripted replay, and agent orchestration run 100% client-side in the visitor's browser. *Rationale:* this is a core design constraint for $0 static hosting and zero server-side trust (no visitor YAML or API keys ever touch a Redolt server); changing it requires an explicit architectural decision.
3. **No third-party origins by default.** Self-host Pyodide assets in `public/pyodide/` and bundle all Python wheels (`engine_ir`, `engine_geometry`, `engine_core`, `ruamel.yaml`, and dependencies) in `public/py/`. Use system fonts (or self-hosted fonts) and zero external CDNs, web fonts, or analytics. External origins may only be contacted after explicit user action (BYOK LLM configuration or peer consent approval).
4. **Never hardcode API keys or fabricate tool results.** Live LLM inference is strictly Bring-Your-Own-Key (BYOK) via the browser runtime. Scripted replays must call the real validator and viewport and be explicitly labeled **"Scripted replay (real validator)"**.
5. **Copy and pin the reference `runtime/` unchanged.** Keep the pinned `cognizant-ai-labs/agentic-web` Apache-2.0 `runtime/` strictly separated from MIT code under `apps/studio/public/runtime/`. Record the exact pinned commit SHA and spec URL in `apps/studio/public/runtime/PIN` and root `THIRD_PARTY.md`.
6. **Enforce strict effect classification and DoS limits.** Every mutating scene action uses `effect: "irreversible"` (native visitor confirmation gate). Enforce input limits on both the main thread and inside the Web Worker, return `E_NOT_READY` until `READY`, start timeouts only after `READY`, and apply per-caller rate limiting and restart backoff.
7. **One source of truth for agent files.** Author the agent graph in `agent/redolt_studio.hocon` and generate `.network.json`, `bridge/`, and `.well-known/` via `build_network.mjs`. Never hand-edit generated outputs.

---

## 1. Goal & Scope

**Redolt Studio** is a static, client-side **Open Agentic Website** where visitors and external web agents author, deterministically validate, repair, and preview parametric Redolt 3D scenes in real time—with zero server infrastructure and no third-party origins by default.

### Core Workflow (Closed-Loop Agent-to-Compiler Cycle)
1. **Author:** An agent (or user) drafts or edits declarative Redolt YAML.
2. **Deterministic Validate:** Redolt's Stage 1 validator returns exact YAML **`line:col` errors** (`E_SCHEMA`, `E_COLOR`, layout/geometry violations).
3. **Self-Repair:** The agent reads the structured diagnostics and patches the offending lines.
4. **Live Preview:** Validated scenes compile to `scene_ir.json` + `EMSH` v1 binary meshes and update the Three.js viewport immediately.
5. **Benchmark Transparency:** Surface aggregate **`model_agent_bench`** metrics (with sample size and tested models) in the Studio UI to document how deterministic `line:col` feedback affects agent repair rates.

### In Scope
- Spec-conformant Open Agentic Website (`agent-manifest.json`, `redolt_studio.network.json`, unchanged `runtime/`, `site-actions.ts`, `.well-known/`, `bridge/`, `.nojekyll`).
- Split-screen browser UI: YAML editor with inline `line:col` diagnostics, Three.js viewport (`engine_three`), `model_agent_bench` drawer, and agent chat / BYOK panel.
- Self-hosted Pyodide Web Worker running `engine_ir`, `engine_geometry`, and `engine_core` offline from `public/pyodide/` + `public/py/`.
- External agent drivability (`get_scene_yaml`, `check_scene`, `set_camera_view`, and confirmation-gated `update_scene_yaml`), verified by a minimal second-origin caller (`apps/studio-caller/`).
- No-key **"Scripted replay (real validator)"** mode so visitors without API keys can step through the real validation and repair loop.
- **Export for Blender:** Download validated `scene.yaml` with the local CLI render command (`redolt render scene.yaml`).

### Out of Scope
- Hosted backends, server-side LLM proxies, CDN runtime fetches, or external web fonts/analytics.
- Headless Blender rendering in the browser (`engine_blender` / `bpy` remains local-only).
- User accounts, cloud persistence, or SSR frameworks.

---

## 2. Architectural & Licensing Boundaries

| Layer | Location | Runtime | License | Allowed Dependencies |
| :--- | :--- | :--- | :--- | :--- |
| **Core Compiler** | `packages/engine_ir`, `engine_geometry`, `engine_core` | Self-hosted Pyodide Worker | MIT | Pure Python stdlib, bundled Pydantic v2, bundled `ruamel.yaml` wheel. **Zero `bpy`, zero PyPI/CDN fetches.** |
| **3D Preview Engine** | `packages/engine_three` | Browser Main Thread | MIT | Three.js + existing viewer deps. **Zero AI/agent code.** |
| **Studio Shell & Bridge** | `apps/studio/src/` | Browser Main Thread + Worker | MIT | Vite, TypeScript, `engine_three`, Pyodide loader, `site-actions.ts`. System fonts only. |
| **Agent Runtime** | `apps/studio/public/runtime/` | Browser Main Thread | Apache-2.0 | Pinned `cognizant-ai-labs/agentic-web` reference runtime, copied **unchanged**. |
| **External Caller** | `apps/studio-caller/` | Separate Static Origin | MIT | Minimal single-page Open Agentic Web caller exercising Redolt Studio's cross-origin bridge. |

### Licensing & Pinning Checklist
- Keep `public/runtime/` (Apache-2.0) strictly isolated from MIT source code.
- Create `apps/studio/public/runtime/PIN` recording the exact `cognizant-ai-labs/agentic-web` repository URL, commit SHA, copy date, and spec URL.
- Document `cognizant-ai-labs/agentic-web` (Apache-2.0), Pyodide (MPL-2.0), and every bundled Python wheel (`pydantic`, `pydantic-core`, `ruamel.yaml`, etc.) in root `THIRD_PARTY.md` and `LICENSES/`.
- Keep `apps/studio/` decoupled from `packages/engine_blender` (GPL-3.0-or-later).

---

## 3. Repository Layout

Built with **Vite + TypeScript** for static output (`dist/`), native ES module Web Workers, and drop-in `public/` passthrough.

```text
apps/
  studio/
    ARCHITECTURE.md
    package.json
    vite.config.ts                   # base: '/redolt/' (or '/' on custom domain), ES worker format
    index.html                       # Studio shell + BYOK / Scripted Replay UI (no external fonts)
    agent/
      redolt_studio.hocon            # Source-of-truth multi-agent graph
    public/
      .nojekyll                      # Ensures GitHub Pages serves dot-folders like .well-known/
      agent-manifest.json            # Public GET + CORS; declares networks & actions.agentTools
      redolt_studio.network.json     # Generated by build_network.mjs
      agent-mcp.json                 # Generated discovery metadata
      links.json                     # Optional named peer bindings
      .well-known/                   # Generated by build_network.mjs
      bridge/                        # Peer action bridge (generated by build_network.mjs)
      runtime/                       # Copied unchanged from pinned agentic-web commit (Apache-2.0)
        PIN                          # Records repo URL, pinned commit SHA, copy date, and spec link
      pyodide/                       # Self-hosted Pyodide WASM + JS + stdlib + pydantic wheels
      py/                            # Bundled wheels: engine_ir, engine_geometry, engine_core, ruamel.yaml
      preload/
        audio_dial.yaml              # Default editor YAML
        audio_dial.ir.json           # Pre-compiled IR for instant first paint
        audio_dial.emsh              # Pre-compiled binary meshes for instant first paint
        models/                      # Bundled library models (e.g., audio_dial.model.yaml)
    src/
      main.ts                        # Boot: instant preload -> mount runtime -> boot worker
      transport/
        studio-transport.ts          # Worker seam, READY gate (E_NOT_READY), timeout, per-caller backoff
      worker/
        compiler.worker.ts           # Self-hosted Pyodide Worker + Emscripten virtual FS + internal limits
        limits.ts                    # Shared pre-build input guards (imported by main thread AND worker)
        protocol.ts                  # Typed RPC (INIT, READY, CHECK, COMPILE, LIST_MODELS)
      actions/
        site-actions.ts              # Registered agent tools (read / write / irreversible)
      demo/
        scripted-runs.ts             # "Scripted replay (real validator)" runs using E_SCHEMA/E_COLOR
      ui/
        editor.ts                    # Split-pane YAML editor + inline line:col diagnostics + Export YAML
        viewport.ts                  # Thin host mounting packages/engine_three
        bench-panel.ts               # Displays aggregate model_agent_bench metrics (N scenes, models)
        agent-panel.ts               # Chat UI, Scripted Replay trigger, BYOK settings
  studio-caller/
    index.html                       # Minimal second-origin static page calling Redolt Studio's bridge
    caller.hocon                     # Minimal peer agent network pointing to Redolt Studio's URL
    public/                          # Generated manifest, network.json, unchanged runtime/
```

---

## 4. Client-Side Compilation, Performance Budget & Worker Guardrails

### 4.1 Boot & Instant First Paint
1. **Instant Render (T = 0ms):** `main.ts` loads static `public/preload/audio_dial.ir.json` + `.emsh` directly into `engine_three` so the 3D viewport is interactive immediately.
2. **Background Worker Init (T = 0ms):** `compiler.worker.ts` loads self-hosted Pyodide from `public/pyodide/`, installs bundled wheels from `public/py/` with `deps=False` (zero PyPI/CDN requests), mounts `/tmp/project/models/` in Emscripten FS (preserving `engine_core/resolve.py` imports and path sandboxing), and posts `READY`.
3. **Zero-Copy Mesh Transfer:** `COMPILE` returns `scene_ir.json` plus `EMSH` v1 `ArrayBuffer`s in the `postMessage` transfer list, avoiding main-thread serialization overhead.

### 4.2 Performance Budget (Targets)
- **Worker cold boot (`BOOTING` -> `READY`):** under **8 seconds** (masked by instant pre-compiled scene render).
- **Warm compile (`demo_showcase.yaml`):** under **1.5 seconds**.
- **Heavy parametric scene (e.g., owl scene):** completes cleanly within the **10-second** `COMPILE` timeout without OOM.
- **Validation (`CHECK`):** completes cleanly within the **5-second** `CHECK` timeout.

### 4.3 Worker RPC Protocol (`protocol.ts`)

| Message Type | Payload | Response |
| :--- | :--- | :--- |
| `INIT` | `{ preloadModels: Record<string, string> }` | `{ ok: true }` or `{ ok: false, error }` |
| `CHECK` | `{ yaml: string, verifyGeometry: boolean }` | `{ valid: boolean, diagnostics: Diagnostic[] }` *(exact `line`, `column`, `code`, `message`)* |
| `COMPILE` | `{ yaml: string }` | `{ ok: true, ir: SceneIR, meshes: Record<string, ArrayBuffer>, diagnostics: Diagnostic[] }` |
| `LIST_MODELS` | `{}` | `{ models: Array<{ name: string, path: string, params: string[] }> }` |

### 4.4 Worker DoS Protection, Boot Gating & Backoff (`limits.ts` + `studio-transport.ts`)
Because external peer agents can submit arbitrary YAML to `check_scene`, every request passes four hard defenses:

1. **Duplicated Input Limits (Main Thread AND Inside Worker):**
   - `limits.ts` is imported on both sides so neither a main-thread caller nor a direct worker message can bypass limits.
   - Max YAML payload size: **64 KB**
   - Max line count: **1,500 lines**
   - Max object/part/action count and nesting depth caps matching `engine_core` limits.
   - Rejections return structured `{ ok: false, reason: "E_LIMIT_EXCEEDED" }` immediately.
2. **Cold-Boot Gating (`E_NOT_READY`, No False Timeouts):**
   - Track explicit worker state: `BOOTING` -> `READY` -> `RESTARTING`.
   - Execution timeout clocks start **only after the worker is `READY`**.
   - While `BOOTING` or `RESTARTING`, `check_scene` and `compile` immediately return `{ ok: false, reason: "E_NOT_READY", retry_after_ms: 2000 }` rather than falsely returning `E_COMPILE_TIMEOUT`.
3. **Execution Timeout + Terminate-and-Restart:**
   - Once `READY`, `CHECK` has a **5,000 ms** timeout and `COMPILE` has a **10,000 ms** timeout.
   - On timeout, `studio-transport.ts` calls `worker.terminate()`, transitions state to `RESTARTING`, rejects the pending call with `{ ok: false, reason: "E_COMPILE_TIMEOUT" }`, and spawns a fresh worker instance in the background.
4. **Per-Caller Rate Limiting & Restart Backoff:**
   - Track requests and timeouts per caller origin (`"local"` or peer origin string).
   - Limit external callers to **6 checks/minute** (sufficient for a 3-round repair loop) and enforce **exponential backoff** (15s -> 30s -> 60s cooldown) for any caller that triggers a worker timeout, preventing repeated cold-boot loops.

---

## 5. Open Agentic Web Layer

### 5.1 External Tooling Prerequisite (`$AGENTIC_WEB_DIR`)
`build_network.mjs` and `conformance/check_site.mjs` are **not vendored** into `b9aurav/redolt`. Contributors running network builds or conformance checks need a sibling checkout of `cognizant-ai-labs/agentic-web` checked out at the exact commit recorded in `apps/studio/public/runtime/PIN`:

```bash
export AGENTIC_WEB_DIR=/path/to/agentic-web
git -C "$AGENTIC_WEB_DIR" checkout <PINNED_COMMIT_SHA>
```

### 5.2 Multi-Agent Network (`agent/redolt_studio.hocon`)
Compile from `apps/studio/` using the pinned `agentic-web` checkout:

```bash
node "$AGENTIC_WEB_DIR/skills/agentify-website/scripts/build_network.mjs" \
  agent/redolt_studio.hocon \
  --manifest public/agent-manifest.json
```

| Agent | Role | Allowed Tools |
| :--- | :--- | :--- |
| **`studio_director`** *(front_man)* | Entry point. Coordinates requests, enforces validate-before-apply, and returns structured summaries. | Sub-agents + `website_get_scene_yaml`, `website_list_available_models` |
| **`scene_author`** | Drafts or edits Redolt YAML following Z-up, meters, and `docs/llms_models.md` rules. | `website_get_scene_yaml`, `website_list_available_models` |
| **`scene_validator`** | Runs `check_scene` to catch exact `line:col` errors (`E_SCHEMA`, `E_COLOR`, layout/geometry) and feeds repairs back to `scene_author`. | `website_check_scene` |
| **`lookdev_agent`** | Adjusts PBR materials, lighting presets (`studio`, `studio_soft`, `morning`), and camera framing (`view`, `shot`, `fit: box`). | `website_get_scene_yaml`, `website_check_scene`, `website_set_camera_view` |

### 5.3 Site Actions Contract (`src/actions/site-actions.ts`)
Uses the runtime's 3-tier `effect` model (`read`, `write`, `irreversible`) so consent gating is consistent across all callers:

| Action Name | Spec `effect` | Confirmation Gate | Exposed to External Peers? | Behavior |
| :--- | :--- | :--- | :--- | :--- |
| `get_scene_yaml` | `read` | No | Yes | Returns active YAML text in the editor. |
| `check_scene` | `read` | No | Yes | Runs deterministic validation (duplicated limits, `E_NOT_READY` boot gate, timeout & backoff); returns `line:col` diagnostics without mutating state. |
| `list_available_models` | `read` | No | Yes | Lists bundled `.model.yaml` names and configurable `params`. |
| `get_scene_metadata` | `read` | No | Yes | Returns active objects, bounding extents, and camera/light settings from compiled IR. |
| `set_camera_view` | `write` | No *(reversible UI-only)* | Yes *(safe viewport op)* | Switches preview camera preset (`front`, `three_quarter`, `top`, `close`, `medium`) with one-click Reset View; never modifies YAML or scene data. |
| `update_scene_yaml` | `irreversible` | **Yes (mandatory)** | Yes *(consent-gated)* | Compiles validated YAML and updates the editor + Three.js viewport only after explicit visitor confirmation. |
| `load_example_scene` | `irreversible` | **Yes (mandatory)** | No | Replaces workspace YAML with a bundled example scene only after explicit visitor confirmation. |

### 5.4 Scripted Replay Mode (`src/demo/scripted-runs.ts`)
- Button and banner are explicitly labeled **"Scripted replay (real validator)"** so visitors never mistake scripted steps for live LLM output.
- **Replay 1 (Error -> `line:col` Self-Repair -> Render):** Submits YAML with an intentional `E_SCHEMA` or `E_COLOR` error -> calls the real `check_scene` validator -> displays the real `line:col` diagnostic -> applies repaired YAML after visitor confirmation -> updates the Three.js viewport.
- **Replay 2 (Lookdev & Camera Framing):** Updates lighting/color, validates via real `check_scene`, and calls `set_camera_view`.

### 5.5 Cross-Origin External Caller (`apps/studio-caller/`)
To verify real cross-origin bridge behavior, `apps/studio-caller/` is deployed on a **separate origin** (e.g., a dedicated GitHub organization Pages site `https://redolt-caller.github.io/` or a separate static host, never a subpath of `b9aurav.github.io`).
- Triggers the native cross-origin consent card, sends 1–3 `check_scene` calls (staying well within the 6/min rate limit), receives live `line:col` diagnostics, and can request a confirmation-gated scene update.

---

## 6. Export & Local Blender Handoff

Because headless Blender (`engine_blender` / `bpy`) cannot run in the browser, Redolt Studio serves as the authoring, validation, and real-time preview workbench:
- **Export for Blender:** Downloads validated `scene.yaml` (and referenced `.model.yaml` files) alongside the local render command:
```bash
redolt render scene.yaml
```
- **Quick Preview Capture (Optional):** Client-side PNG snapshot or WebM clip via `canvas.captureStream()` + `MediaRecorder` ($0, zero backend).

---

## 7. Deployment & Verification

### 7.1 Static Hosting & Subpath Rules
- Hosted on GitHub Pages at `https://b9aurav.github.io/redolt/` (subpath base-path resolution is supported by the Open Agentic Web MVP spec). `public/.nojekyll` is required so `.well-known/` is not skipped by Jekyll.
- If a custom apex/subdomain (e.g., `redolt.dev`) is attached, update `vite.config.ts` `base` to `'/'`.

### 7.2 Automated Verification Checks
1. **Network Build Check (from `apps/studio/`):**
```bash
node "$AGENTIC_WEB_DIR/skills/agentify-website/scripts/build_network.mjs" \
  agent/redolt_studio.hocon \
  --manifest public/agent-manifest.json \
  --runtime public/runtime \
  --out public/redolt_studio.network.json \
  --check
```
2. **Spec Conformance Check (`Result: PASS`):**
```bash
node "$AGENTIC_WEB_DIR/conformance/check_site.mjs" https://b9aurav.github.io/redolt/
```
3. **Live HTTP & CORS Verification:**
```bash
curl -sI https://b9aurav.github.io/redolt/agent-manifest.json
curl -sI https://b9aurav.github.io/redolt/redolt_studio.network.json
curl -sI https://b9aurav.github.io/redolt/links.json
curl -sI https://b9aurav.github.io/redolt/agent-mcp.json
curl -sI https://b9aurav.github.io/redolt/.well-known/nsdeploy.json
curl -sI https://b9aurav.github.io/redolt/.well-known/nsdeploy-agent.json
```
Confirm `200 OK` and `access-control-allow-origin: *` on all public agent artifacts.
4. **Default Egress Check:** Open the deployed URL in an incognito window with DevTools Network tab open. Before configuring BYOK or approving a peer call, confirm **no third-party origins are contacted** (no Pyodide CDN, no PyPI, no external fonts, no analytics).