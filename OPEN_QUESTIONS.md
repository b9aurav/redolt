# Open Questions

Items listed in `ARCHITECTURE.md` section 17 that remain undecided and require owner input before locking down:

## Product, Legal & Scope Decisions
- **Project name:** Decided — **Redolt** (`redolt`) configured in `packages/engine_ir/src/engine_ir/branding.json`.
- **License of Stage 1 (`engine_core`), `engine_ir`, `engine_geometry`, and `engine_three`:** Decided — `MIT` (`engine_blender` is `GPL-3.0-or-later`; see `LICENSE`).
- **Supported Blender version range:** Minimum and maximum supported Blender versions for Stage 2 executor compatibility.
- **Plugin manifest format:** Reserved for post-v1 extensibility.
- **Audio:** Reserved (`audio: []` in v1); track schema and sync rules undecided.
- **Additional targets and adapters:** Reserved (e.g., three.js, Unity, Unreal).
- **Surface / armature attachment:** Reserved (`attach.mode` supports `"rigid"` only in v1).
- **Light transitions over time:** Reserved (lights are static in v1).
- **Camera animation:** Reserved (camera is static in v1).
- **Text objects:** Reserved (`E_RESERVED_KEY` in v1).
- **Repeated parts:** Reserved (`count`, `repeat`, `under_corners`).
- **Hosted rendering:** Reserved.

## Provisional Constants (Under Review)
Located in `packages/engine_core/src/engine_core/data/`:
- **Position words (`constants.json`):** `center`, `left`, `right`, `front`, `back`.
- **Side fractions (`constants.json`):** `left`, `right`, `front`, `back`, `center`.
- **Camera framing constants (`constants.json`):** `lens_mm`, `sensor_width_mm`, `elevation_deg`, `shot_factor`, `default_radius_m`.
- **Quality presets (`constants.json`):** `low`, `medium`, `high` sample counts and preview/final defaults.
- **Default material properties (`constants.json`):** `roughness`, `metallic`.
- **Floor size (`constants.json`):** `floor_size_m`.
- **Named colors (`colors.json`):** sRGB hex mappings (e.g., `red`, `gray`, `soft_blue`).
- **Light presets (`light_presets.json`):** `morning`, `noon`, `sunset`, `studio`, `studio_soft` (area key/fill/rim positions, sizes, shapes, and energies).
- **Box framing (`constants.json` -> `camera.shot_fill`):** provisional `close: 0.85`, `medium: 0.65`, `wide: 0.40`, `camera.fill` range `[0.2, 0.95]`, and whether setting `camera.fill` alongside `fit: sphere` should warn/ignore or raise `E_SCHEMA`.
- **Soft studio lighting placement & verification thresholds (v0.9):** whether `studio_soft` area lights stay at fixed stage positions in `light_presets.json` or scale with scene/target bounds for large (>5 m) scenes, plus the provisional per-view luminance floor and back/front ratio (`>= 0.35`).
- **Diagnostic `--views` distance under `fit: box` (section 27.3):** whether `--views` keeps one uniform distance across all angles for apples-to-apples scale comparison or recomputes `fit: box` per view direction.
