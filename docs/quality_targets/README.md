# Quality Targets & P0/P1 Visual Verification

Reference frames in this directory anchor look-dev parity between EEVEE (`preview`) and Cycles (`final`) across the four quality targets defined in `ARCHITECTURE.md` Section 21.

| # | Target | Benchmark Scene | Reference File |
|---|---|---|---|
| 1 | Dark-stage product hero | `pbr_showcase` | `target_1_pbr_showcase.png` |
| 2 | Architectural and water diorama | `zen_courtyard` | `target_2_zen_courtyard.png` |
| 3 | Precision mechanical assembly | `rocket_launch` | `target_3_rocket_launch.png` |
| 4 | 3D diagram and title composition | `titles` (added in P4) | `target_4_titles.png` |

## Generating Golden IRs & Golden Frames

Run the helper script from the repository root to compile all `examples/*.yaml` scenes to deterministic `.ir.json` files and render single-frame golden PNGs (when Blender 5.x is installed):

```bash
python scripts/generate_p0_goldens.py
```

Or refresh golden IRs and golden images via `pytest`:

```bash
pytest --update-golden -q
```

## Review Checklist (Section 21 Acceptance Rule)

- **Framing:** Camera position, focal length, and object silhouettes match identically between `preview` and `final`.
- **Exposure:** Mean luminance stays within the provisional acceptance tolerance without blown highlights.
- **Shadow Direction:** Key-light shadow angles and contact shadows match across presets.
- **Material Silhouette:** Surface roughness, metallic contrast, and beveled highlights read cleanly without artifacts.
