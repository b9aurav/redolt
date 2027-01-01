# Third-Party Software & Asset Notices

This file lists third-party software, libraries, runtimes, and fonts used across Redolt. Full license texts are stored in [`LICENSES/`](LICENSES/).

## 1. Python & CLI Core (`packages/engine_*`)

| Component | Purpose | License |
|---|---|---|
| `pydantic` (`>=2.0`) | Strict Stage 1 schema and Geometry IR validation | MIT |
| `ruamel.yaml` (`>=0.18`) | Comment- and line-number-preserving YAML 1.2 parsing | MIT |
| `Pillow` (`>=10.0`, optional `[sheet]` extra) | Diagnostic `--contact-sheet` and `frame-strip` PNG composition | HPND / MIT-CMU |
| `pytest` (dev/test) | Stage 1, Stage 2, branding, and boundary test runner | MIT |
| Blender 5.x (external subprocess, not bundled) | Stage 2 headless `preview` / `render` / `assets add` execution | GPL-3.0-or-later |

## 2. Three.js Player (`packages/engine_three/`)

| Package | Version | Purpose | License |
|---|---|---|---|
| `three` | `^0.187.0` (`0.187.0`) | WebGL2 PBR, transmission, shadows, camera & `OrbitControls` runtime | MIT |
| `esbuild` | `^0.28.2` | Bundler for standalone `engine_three` web preview player | MIT |
| `typescript` | `^5.9.3` | Static type checking | Apache-2.0 |
| `@types/three` | `^0.187.0` | TypeScript declarations for Three.js | MIT |

## 3. Redolt Studio (`apps/studio/` & `apps/studio-caller/`)

Redolt Studio bundles all runtime dependencies locally inside `apps/studio/dist/` with **zero external CDN calls** at runtime (works offline and on static hosts such as GitHub Pages without COOP/COEP headers).

### Frontend & Build Tooling

| Component | Version | Purpose | License |
|---|---|---|---|
| `three` | `^0.187.0` (`0.187.0`) | Live interactive WebGL 3D viewport | MIT |
| `manifold-3d` | `^4.0.0` (`4.0.0`) | Single-threaded WASM manifold CSG/extrude/lathe/SDF kernel in `geometry.worker.ts` | Apache-2.0 |
| `vite` | `^6.2.0` (`6.4.6` in lockfile) | Static bundler & local dev server with WASM/module asset support | MIT |
| `typescript` | `^5.9.3` | Studio TypeScript compilation & checks | Apache-2.0 |
| `@types/node` | `^22.0.0` | Node.js type definitions for Studio tests & build scripts | MIT |
| `@types/three` | `^0.187.0` | TypeScript definitions for Three.js | MIT |

### In-Browser Python Compiler & Agent Runtime

| Component | Source / Version | Purpose | License |
|---|---|---|---|
| Open Agentic Web Runtime (`apps/studio/public/runtime/`, `apps/studio-caller/public/runtime/`) | `cognizant-ai-labs/agentic-web` (`e6dff3da8360aa374c775ca04c8e79b584e14475` in Studio, `588a6b150af31d513a3a8df1be2349d51eabeb58` in Caller; vendored unmodified) | Neuro-SAN browser runner, BYOK settings UI, Otari US/EU & OpenRouter PKCE flows, cross-origin action bridge, and Developer trace drawer | Apache-2.0 ([`LICENSES/Apache-2.0.txt`](LICENSES/Apache-2.0.txt)) |
| Pyodide Core | `pyodide-core-0.29.5` (CPython 3.13 WASM, self-hosted under `public/pyodide/`) | Client-side Python runtime for `compiler.worker.ts` | MPL-2.0 |
| Prebuilt Pure-Python Wheels (`public/py/`) | `redolt-ir`, `redolt-geometry`, `redolt-core`, `pydantic` lockfile tree, `ruamel.yaml` | In-browser YAML compilation, `mesh_recipe` evaluation, and spatial/frustum diagnostics | MIT |
| Brand Typography Outlines | `Saira` wordmark SVG paths in `apps/studio/index.html` (zero external font CDN requests) | Vector wordmark in Studio top bar | SIL OFL 1.1 ([`LICENSES/OFL-Saira.txt`](LICENSES/OFL-Saira.txt)) |
| `fflate` (lockfile `0.8.4`) | Custom/bundled ZIP builder in `apps/studio/src/export/zip.ts` (`buildZipBytes`) + Vite toolchain | Client-side multi-file bundle `.zip` export and build graph | MIT |

## 4. Bundled 3D Assets (`examples/assets/`)

All built-in showcase scenes (`audio_dial`, `showcase_phone_v2`, `owl_and_plant_cinematic`, `showcase_robot`, `demo_showcase`, `cinema_camera_showcase`, `zen_courtyard`, `rocket_launch`) and starter library recipes (`builtin:bottle`, `builtin:pedestal`, `builtin:device_body`, `builtin:gear`) are generated parametrically from MIT-licensed `.yaml` / `.model.yaml` recipes or original repository fixtures.
