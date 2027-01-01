# Contributing to Redolt

Thank you for contributing to Redolt.

## Licensing & Hard Architecture Boundaries

Redolt enforces a strict package boundary so the core compiler, geometry kernel, Studio frontend, and WebGL player stay MIT-licensed with zero Blender (`bpy`) imports:

- **MIT packages and directories:** `packages/engine_ir`, `packages/engine_core`, `packages/engine_geometry`, `packages/engine_three`, `apps/studio` (excluding vendored Apache-2.0 `public/runtime/`), `apps/studio-caller` (excluding vendored Apache-2.0 `public/runtime/`), `capabilities/`, `benchmarks/`, `examples/`, `docs/`, `scripts/`, and `tests/`.
- **GPL-3.0-or-later package:** `packages/engine_blender` (runs exclusively inside a separate Blender 5.x subprocess).
- **Never import `bpy`** inside `engine_ir`, `engine_core`, `engine_geometry`, `engine_three`, or `apps/`.
- **Never hand-edit vendored runtime files** inside `apps/studio/public/runtime/` or `apps/studio-caller/public/runtime/`, and never hand-edit generated agent network artifacts (`redolt_studio.network.json`, `bridge/action-bridge.html`, `.well-known/*`). Regenerate them from `.hocon` using `build_network.mjs`.

## Developer Certificate of Origin (DCO)

All commits must include a `Signed-off-by` trailer matching your real name and email address:

```bash
git commit -s -m "feat(studio): describe your change"
```

By adding `Signed-off-by`, you certify that you authored or have permission to submit the contribution under the target directory's license (MIT for core/Studio/docs/examples/benchmarks/capabilities; GPL-3.0-or-later for `packages/engine_blender`).

## Branding & Documentation Templates

`README.md` and `docs/*.md` files backed by `docs/templates/` are rendered by `scripts/apply_branding.py` using `packages/engine_ir/src/engine_ir/branding.json`. When editing `README.md` or `docs/getting_started.md` or `docs/llms_models.md`, edit their source templates under `docs/templates/` and run:

```bash
python scripts/apply_branding.py
python scripts/apply_branding.py --check
```

## Verification Before Opening a PR

1. Python boundary, schema, branding, and Stage 1 tests (Blender tests auto-skip when Blender 5.x is not installed):
   ```bash
   pytest tests/test_m0_boundaries.py tests/test_m0_branding.py -q
   pytest -q
   ```
2. Target UI and WebGL player (`packages/engine_three`):
   ```bash
   cd packages/engine_three && npm run typecheck && npm run build && cd ../..
   ```
3. Redolt Studio (`apps/studio`):
   ```bash
   cd apps/studio && npm test && npm run build && cd ../..
   ```
4. Model & scene verification when editing YAML files:
   ```bash
   redolt check <scene.yaml> --verify-geometry --json
   redolt export-web <scene.yaml>
   ```
