# Open Questions

Items from `ARCHITECTURE.md` section 17 that remain open and require owner input before locking down. Resolved decisions (project branding `Redolt`, MIT/GPL package boundary, Three.js target `packages/engine_three`, `camera_nodes` / `camera_cuts`, `array` repetition, five-layer Geometry IR, and browser-native Studio execution) are documented in `ARCHITECTURE.md`, `LICENSE`, and `apps/studio/ARCHITECTURE.md`.

## Remaining Undecided Scope & Features

- **Maximum Blender version policy:** Minimum Blender 5.0 (tested in CI on 5.2 and 5.3) is established; upper version cap policy across 5.x releases remains open.
- **Plugin manifest format:** Reserved for post-v1 extensibility.
- **Audio:** Reserved (`audio: []` in v1); track schema and sync rules remain undecided.
- **Native desktop engine adapters (Unity / Unreal):** Deferred pending long-term target demand (`Three.js` adapter is implemented in `packages/engine_three/`).
- **Surface / armature attachment:** Reserved (`attach.mode` supports `"rigid"` only today).
- **Animated light transitions over time:** Reserved (`light` presets are static today).
- **Text objects:** Reserved (`E_RESERVED_KEY` today).
- **Hosted server-side rendering:** Optional managed Cycles API remains undecided (Redolt Studio executes 100% client-side in-browser with `.zip` export for local Blender CLI renders).
- **Custom split normals API verification:** Exact cross-release Blender call for custom split normals and cross-platform float tolerances on corner-normal tests.

## Provisional Constants (Under Review)

Located in `packages/engine_core/src/engine_core/data/`:

- **Position words (`constants.json`):** `center`, `left`, `right`, `front`, `back`.
- **Side fractions (`constants.json`):** `left`, `right`, `front`, `back`, `center`.
- **Camera framing constants (`constants.json`):** `lens_mm`, `sensor_width_mm`, `elevation_deg`, `shot_factor`, `default_radius_m`, and `shot_fill` (`close: 0.85`, `medium: 0.65`, `wide: 0.40`, explicit `camera.fill` in `[0.2, 0.95]`).
- **Quality presets (`constants.json`):** `low`, `medium`, `high` sample counts and preview/final defaults.
- **Default material properties (`constants.json`):** `roughness`, `metallic`.
- **Floor size (`constants.json`):** `floor_size_m`.
- **Named colors (`colors.json`):** sRGB hex mappings (e.g., `red`, `gray`, `soft_blue`).
- **Light presets (`light_presets.json`):** `morning`, `noon`, `sunset`, `studio`, `studio_soft` (whether `studio_soft` area lights scale with large >5 m scenes, plus provisional per-view luminance thresholds).
- **Diagnostic `--views` distance under `fit: box`:** Whether `--views` keeps one uniform camera distance across all angles or recomputes `fit: box` per view direction.
