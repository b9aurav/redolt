# Target Capabilities (`capabilities/`)

Stage 1 checks each compiled scene's `features` list against the active target matrix before handoff, raising `E_UNSUPPORTED_BY_TARGET` when a scene requires features a target cannot execute natively.

## Capability Files

- [`blender.json`](blender.json): Stage 2 headless Blender 5.x target (`packages/engine_blender/`). Supports all primitive/procedural geometry kinds (`primitive`, `mesh_recipe`, `asset`, `camera`, five-layer procedural IR), `bend` deforms, `boolean` (`cut`) differences, procedural `material_noise`, `material_pbr2`, `sky_nishita`, `sky_hdri`, `post_glare`, `dof`, and `shape_keys`.
- [`threejs.json`](threejs.json): Interactive WebGL2 preview target (`packages/engine_three/`, used by `redolt export-web` and Redolt Studio).
  - Supports native WebGL preview of `group`, `primitive`, `mesh_recipe`, `asset` (`.glb`/`.gltf`), `camera`, `material_pbr`, `camera_nodes`, `camera_cuts`, `camera_clip`, `light_area`, `color_management`, `rest_scale`, `shading_bevel`, and `shape_keys`, plus Redolt Studio five-layer procedural geometry compiled in `geometry.worker.ts`.
  - When invoking `redolt export-web --approx` (or previewing inside Redolt Studio), `preview_approximations` downgrades unsupported look/post features (`dof`, `material_noise`, `material_pbr2`, `post_glare`, `sky_nishita`) into `W_PREVIEW_APPROXIMATION` warnings while continuing to reject unsupported geometry/deforms (`bend`, `boolean`, `text`, `.blend`).
