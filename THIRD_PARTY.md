# Third-Party Licenses & Notices

This project uses the following third-party libraries and external tools, each governed by its own license.

## Runtime & Web Dependencies

Verified directly from `packages/*/pyproject.toml`, `packages/engine_three/package.json`, `packages/engine_three/package-lock.json`, and installed package metadata. (`packages/engine_geometry` and `packages/engine_blender` declare no third-party dependencies in `pyproject.toml`.)

| Component | Version / Spec | License | Source / Notes |
| :--- | :--- | :--- | :--- |
| Three.js (`three`) | `^0.187.0` (`0.187.0`) | MIT | https://github.com/mrdoob/three.js (`packages/engine_three/package.json`; WebGL preview, `OrbitControls`, `GLTFLoader`) |
| `manifold-3d` | `^4.0.0` (`4.0.0`) | Apache-2.0 | https://github.com/elalish/manifold (`apps/studio/package.json`; client-side WebAssembly CSG/SDF geometry worker + Python `manifold3d>=4.0.0` in Blender parity) |
| `cognizant-ai-labs/agentic-web` (`runtime/`) | Commit `588a6b150af31d513a3a8df1be2349d51eabeb58` | Apache-2.0 | https://github.com/cognizant-ai-labs/agentic-web (copied unchanged into `apps/studio/public/runtime/`, pinned in `apps/studio/public/runtime/PIN`; license in `LICENSES/Apache-2.0.txt`) |
| Saira (`Saira-Italic`, Bold `700`) | Google Fonts variable release (`wght=700, wdth=100`) | SIL OFL-1.1 | https://github.com/Omnibus-Type/Saira (used as outlined `<svg>` path wordmark `"redolt"` in `apps/studio/index.html`; license in `LICENSES/OFL-Saira.txt`) |
| Pyodide (`pyodide-core`) | `0.29.5` (CPython 3.13 WASM) | MPL-2.0 | https://github.com/pyodide/pyodide (self-hosted at build time into `apps/studio/public/pyodide/` via `apps/studio/scripts/prepare_pyodide.py`; not committed to git) |
| Studio Pyodide Wheels | `pydantic` `2.12.5` (MIT), `pydantic-core` `2.41.5` (MIT), `annotated-types` `0.7.0` (MIT), `typing-inspection` `0.4.2` (MIT), `typing-extensions` `4.15.0` (PSF-2.0), `ruamel.yaml` `0.19.1` (MIT) | MIT / PSF-2.0 | Bundled at build time from `pyodide-lock.json` (`0.29.5`) and PyPI pure-Python wheel into `apps/studio/public/pyodide/` & `apps/studio/public/py/` via `apps/studio/scripts/prepare_pyodide.py` |
| Web YAML Editor | Built-in | MIT (first-party) | Native `<textarea>` in `packages/engine_three/index.html` and `src/main.ts`; no third-party web editor library is used |
| Pydantic (`pydantic`) | `>=2.0` (`2.14.1`) | MIT | https://github.com/pydantic/pydantic (`packages/engine_ir/pyproject.toml`, `packages/engine_core/pyproject.toml`; transitive runtime deps: `pydantic-core` `2.50.1` MIT, `annotated-types` `0.7.0` MIT, `typing-inspection` `0.4.4` MIT, `typing-extensions` `4.16.0` PSF-2.0) |
| `ruamel.yaml` | `>=0.18` (`0.18.16`) | MIT | https://sourceforge.net/p/ruamel-yaml/ (`packages/engine_core/pyproject.toml`; C extension `ruamel.yaml.clib` `0.2.14` MIT) |
| Pillow (`Pillow`, optional `[sheet]` extra) | `>=10.0` (`12.0.0`) | MIT-CMU | https://github.com/python-pillow/Pillow (`packages/engine_core/pyproject.toml`; optional extra for `--contact-sheet` and `frame-strip`) |

## Build & Typecheck Tooling (Dev-Only, Not Bundled at Runtime)

Declared in `packages/engine_three/package.json` (`devDependencies`) and `packages/*/pyproject.toml` (`[build-system]`):

| Component | Version / Spec | License | Source / Notes |
| :--- | :--- | :--- | :--- |
| `esbuild` | `^0.28.2` (`0.28.2`) | MIT | https://github.com/evanw/esbuild (bundles `packages/engine_three` ESM output) |
| TypeScript (`typescript`) | `^5.9.3` (`5.9.3`) | Apache-2.0 | https://www.typescriptlang.org/ (https://github.com/microsoft/TypeScript; typecheck & Node test build) |
| `@types/three` | `^0.187.0` (`0.187.0`) | MIT | https://github.com/DefinitelyTyped/DefinitelyTyped/tree/master/types/three (TypeScript declarations for Three.js) |
| `setuptools` | `>=68.0` (`80.9.0`) | MIT | https://github.com/pypa/setuptools (Python PEP 517 build backend) |

## External Tools (Not Bundled)

- **Blender 5.x:** GNU GPL (`GPL-3.0-or-later`, installed separately by the user; see https://www.blender.org/about/license/).

## Example & Documentation Assets (`examples/`, `docs/`)

None currently included (sample files in `examples/assets/` and reference frames in `docs/quality_targets/` are project-generated).
