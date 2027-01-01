# AGENTS.md

Guidance for coding agents (Antigravity, Claude Code, Cursor, Codex) working in **Redolt**.

## Authoring Scenes & Parametric Models

When creating or editing `*.model.yaml` or scene `*.yaml` files, always read and follow these references before writing YAML:

1. **Parametric Model Spec (`*.model.yaml`):** [`docs/llms_models.md`](docs/llms_models.md)
   - Authoritative rules for YAML 1.2 quoting, expression math, `E_LIMIT` bounds, operations (`rounded_box`, `cylinder`, `cone`, `revolve`, `extrude`, `tube`, `loft`, `sdf`, `decal`), modifiers (`orient`, `rotate_deg`, `mirror`, `array`), `cut` booleans, PBR materials, and planned-but-unimplemented syntax to avoid (Section 12).
   - If you update `docs/llms_models.md`, update [`docs/templates/llms_models.md`](docs/templates/llms_models.md) as well (checked by `scripts/apply_branding.py`).
2. **Scene-Level Schema (`video:`, `objects:`, `actions:`, `controls:`, `states:`, `story:`, `scene:`, `camera:` / `cameras:`, `post:`, `output:`):**
   - Canonical Pydantic v2 schema: [`packages/engine_core/src/engine_core/schema/config_schema.py`](packages/engine_core/src/engine_core/schema/config_schema.py)
   - Overview & stage semantics: [`ARCHITECTURE.md`](ARCHITECTURE.md) (Section 5, Config language)
   - Built-in presets: [`packages/engine_core/src/engine_core/data/light_presets.json`](packages/engine_core/src/engine_core/data/light_presets.json), [`material_presets.json`](packages/engine_core/src/engine_core/data/material_presets.json), [`colors.json`](packages/engine_core/src/engine_core/data/colors.json)
   - Target capability matrices: [`capabilities/threejs.json`](capabilities/threejs.json) (interactive WebGL preview) and [`capabilities/blender.json`](capabilities/blender.json) (full Stage 2 Blender renders)
   - Working examples: [`examples/demo_showcase.yaml`](examples/demo_showcase.yaml), [`examples/owl_and_plant_cinematic.yaml`](examples/owl_and_plant_cinematic.yaml), [`examples/showcase_phone_v2.yaml`](examples/showcase_phone_v2.yaml)

### Key Scene-Level Gotchas
- **Target differences:** `cut` (`boolean`) is Blender-only and is rejected by `redolt export-web` (`threejs`). `dof`, `material_noise` (`roughness_variation`), `material_pbr2` (`anisotropy`, `clearcoat`, `sheen`, `subsurface`, `bump`), `post_glare`, and `sky_nishita` require `--approx` in `redolt export-web`.
- **Single vs. multi-camera:** Use either `camera:` (static/single) or `cameras:` (with `cut:` entries in `story:`), never both.
- **Action step parameters:** Negative values are passed at call time (e.g., `dial_press(-0.0025)` with `up: $depth`), not written as `"-$depth"` in `ActionStepConfig`.

## Verification After Editing YAML

Always run Stage 1 validation (and web export if targeting the Three.js preview) before finishing:

```bash
redolt check <scene.yaml> --verify-geometry --json
redolt export-web <scene.yaml>          # add --approx if using PBR2/noise/DoF/glare/nishita
```

## Architecture, Studio & Licensing Boundaries

- **Never import `bpy`** in `packages/engine_ir`, `packages/engine_core`, `packages/engine_geometry`, `packages/engine_three`, or `apps/` (all `bpy` usage belongs strictly in `packages/engine_blender`).
- **Never hand-edit vendored runtime or generated network files:** Leave `apps/studio/public/runtime/` and `apps/studio-caller/public/runtime/` untouched; regenerate `apps/studio/public/redolt_studio.network.json`, `bridge/`, `agent-mcp.json`, and `.well-known/*` from `apps/studio/agent/redolt_studio.hocon` via `build_network.mjs` (see [`apps/studio/README.md`](apps/studio/README.md)).
- Run `pytest` (including `tests/test_m0_boundaries.py` and `tests/test_m0_branding.py`), `python scripts/apply_branding.py --check`, and Studio checks (`cd apps/studio && npm test && npm run build`) after relevant changes.
