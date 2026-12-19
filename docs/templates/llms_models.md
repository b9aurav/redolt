# {{NAME}}: Parametric Model Files (`*.model.yaml`)

Model files let you describe closed, manifold hard-surface and mechanical shapes with typed parameters instead of raw vertices.

> Sections 1 to 9 describe what the engine accepts. Sections 10 and 11 are authoring & scene look-dev advice that works today (including v0.9 framing, part/anchor DoF, `studio_soft` lighting, and `export-web`). **Section 12 lists future planned features that do not exist yet: do not use them.** Section 13 shows verification commands.

## 1. Quoting Rule (YAML 1.2)

- **Always quote** any expression containing an operator (`+ - * / **`), space, comma, `#`, `:`, or function call:
  - Good: `"$neck * $radius"`, `"-$width * 0.45"`, `"clamp($r, 0.01, 0.2)"`
  - Bad: `$neck * $radius` or `-$width * 0.45` (can break YAML parsing)
- **Unquoted** values are allowed only for plain numbers (`0.24`, `32`) and bare `$param` references (`$height`, `$glass`).
- Non-numeric fields (`color`, `bool`, `enum`) accept a literal or a bare `$param` whose declared type matches.

## 2. Allowed Expression Functions & Constants

- Operators: `+`, `-`, `*`, `/`, `**`, unary `-`, parentheses `(...)`
- Constant: `pi`
- Functions: `abs(x)`, `min(a, b, ...)`, `max(a, b, ...)`, `sqrt(x)`, `sin(x)`, `cos(x)`, `radians(deg)`, `clamp(x, lo, hi)`, `lerp(a, b, t)`
- Integer fields (`segments`, `fillet_segments`, `count`) must evaluate to a whole number.

## 3. Limits (`E_LIMIT`)

| Limit | Value |
|---|---|
| Expression length / nesting depth | 256 chars / 16 levels |
| `segments` | 3 to 128 (`tube`: 3 to 64; `tube.path_segments`: 1 to 32) |
| `fillet_segments` | 1 to 16 |
| `array.count` | 1 to 256 |
| `extrude.holes` | max 64 |
| Profile points / hole points | max 256 each |
| Pockets per `extrude` | max 64 |
| `tube` path points | max 64 |
| `loft` sections | max 32 |
| `sdf` grid / shapes | max 96 per axis / max 64 shapes |
| Decals per model / image size | max 16 / max 4096x4096 |
| Parts per model | max 64 |
| Model file size | max 256 KB |
| Unique triangles per recipe | max 500,000 |

## 4. Operations & Modifiers

Fixed order per part: **base `op`** -> optional **`orient`** / **`rotate_deg`** -> optional **`mirror`** -> optional **`array`**.

- `rounded_box`: `size: [x, y, z]`, `radius`, `fillet_segments`
- `cylinder`: `radius`, `height`, `segments`, optional `cap_bevel: {width, segments}`
- `cone`: `radius`, optional `top_radius`, `height`, `segments`, optional `cap_bevel`
- `revolve`: `profile: [[r, z], ...]` (first and last `r == 0`, all `z >= 0`), `segments`, optional `fillet`, `fillet_segments`
- `extrude`: `profile: [[x, y], ...]`, optional `holes`, `depth`, optional `fillet`, `fillet_segments`, optional `scale_end`, optional `cap_bevel: {width, segments}` (convex profiles only), optional `pockets` (`[{profile, depth, side?: top|bottom, fillet?, fillet_segments?}]`)
- `tube`: `path: [[x, y, z], ...]`, `radius` or `radii: [...]`, `segments` (3–64), `path_segments` (1–32), `cap: flat|round`
- `loft`: `sections: [{z, profile: [[x, y], ...]}, ...]` (strictly increasing `z`, consistent winding, no holes), optional `twist_deg`
- `sdf`: `shapes` (`sphere`, `ellipsoid`, `capsule`, `rounded_box` with `pos`, optional `rotate_deg`, optional `op`), optional `subtract` shapes, `blend` (>= 0), `grid` (default 32, max 96). Pair low `grid` with `crease_deg: 0` for faceted sculpted forms.
- `decal`: `image: <png>`, `size: [w, h]`, `facing: +z|-z|+x|-x|+y|-y` (or `orient`), `emission_strength`, `roughness` (`roll_deg` is not allowed on decals)
- `orient`: `+x|-x|+y|-y|+z|-z` (plus optional `roll_deg: 0|90|180|270`) points local `+z` along the named axis
- `rotate_deg`: `[rx, ry, rz]` Euler rotation baked after `orient`
- `mirror`: `{axis: x|y|z, merge: true|false}`
- `array`: `{count, offset?: [dx, dy, dz], rotate_deg?: [rx, ry, rz]}`

### Stage 2 Boolean Difference (`cut`)
When `pockets` and `orient` are insufficient, subtract cutter parts using Blender's exact solver:
```yaml
cut: {from: body, with: [bore, slot]}
```
Cutter parts listed in `with` are validated in Stage 1, subtracted in Stage 2 (`boolean` feature), and not rendered directly. Note: `cut` (`boolean`) is supported in Blender renders only and is not supported by `{{CLI}} export-web` (`threejs` target).

### PBR Materials v2 & Asset Controls
- Extra material fields: `roughness_variation`, `anisotropy`, `anisotropy_rotation`, `clearcoat`, `clearcoat_roughness`, `sheen`, `subsurface`, `bump: {strength, scale, seed}`.
- Extended presets: `anodized_aluminum`, `brushed_titanium`, `brushed_metal`, `matte_stone`, `clay`, `painted_metal`, `glass`, `glow`, `rubber`, `water`.
- Assets with sidecar `shape_keys` / `materials` accept `shape: {key: value}`, `material_override: {slot: ...}`, and `shape_key.<name>` animation tracks.
- For `{{CLI}} export-web` (`threejs` target), `material_pbr` (`color`, `roughness`, `metallic`, `emission`, `transmission`, `ior`) renders natively; `roughness_variation` (`material_noise`) and PBR2 fields (`anisotropy`, `clearcoat`, `sheen`, `subsurface`, `bump`) require passing `--approx`.

Recipe parts never take node-level `bevel` or `smooth`. Objects using `use:` never take `size` or `scale`.

## 5. Starter Built-in Library

- `builtin:pedestal`: chamfered plinth + metallic cap disc
- `builtin:bottle`: revolved glass bottle + cap (`anchors.mouth`)
- `builtin:device_body`: rounded chassis + extruded faceplate with two cutouts
- `builtin:gear`: extruded gear body with bore hole + radial `array` teeth

## 6. Worked Example 1: Revolved Bottle

```yaml
model: bottle
model_version: 1.0.0
crease_deg: 30
params:
  height: {type: number, default: 0.24, min: 0.05, max: 1.0}
  radius: {type: number, default: 0.035, min: 0.01, max: 0.2}
  neck:   {type: number, default: 0.35, min: 0.2, max: 0.9}
  glass:  {type: color, default: "#9fd3c7"}
anchors:
  mouth: [0, 0, $height]
parts:
  body:
    op: revolve
    profile:
      - [0, 0]
      - [$radius, 0]
      - [$radius, "$height * 0.6"]
      - ["$neck * $radius", "$height * 0.8"]
      - ["$neck * $radius", $height]
      - [0, $height]
    fillet: 0.004
    fillet_segments: 6
    segments: 48
    material: {color: $glass, roughness: 0.05, transmission: 1.0, ior: 1.5}
```

## 7. Worked Example 2: Radial Array Gear

```yaml
model: simple_gear
model_version: 1.0.0
params:
  teeth:     {type: integer, default: 12, min: 6, max: 64}
  pitch_r:   {type: number, default: 0.08, min: 0.02, max: 0.5}
  thickness: {type: number, default: 0.016, min: 0.004, max: 0.1}
parts:
  hub:
    op: cylinder
    radius: "$pitch_r * 0.85"
    height: $thickness
    segments: 48
  tooth_ring:
    op: extrude
    profile:
      - ["$pitch_r * 0.82", "-$pitch_r * 0.08"]
      - ["$pitch_r * 1.08", "-$pitch_r * 0.05"]
      - ["$pitch_r * 1.08", "$pitch_r * 0.05"]
      - ["$pitch_r * 0.82", "$pitch_r * 0.08"]
    depth: $thickness
    array:
      count: $teeth
      offset: [0, 0, 0]
      rotate_deg: [0, 0, "360 / $teeth"]
```

## 8. Worked Example 3: Oriented Pocket, Tube Branch & Lofted Leaf

```yaml
model: botanical_bot_parts
model_version: 1.0.0
parts:
  visor:
    op: extrude
    profile: [[-0.018, -0.008], [0.018, -0.008], [0.018, 0.008], [-0.018, 0.008]]
    depth: 0.004
    fillet: 0.006
    cap_bevel: {width: 0.0008, segments: 3}
    orient: -y
    pockets:
      - {profile: [[-0.015, -0.005], [0.015, -0.005], [0.015, 0.005], [-0.015, 0.005]], depth: 0.001, fillet: 0.004}
  branch:
    op: tube
    path: [[0, 0, 0], [0.01, 0.005, 0.04], [0.03, 0.01, 0.07]]
    radii: [0.006, 0.004, 0.002]
    segments: 12
    path_segments: 8
    cap: round
  leaf:
    op: loft
    sections:
      - {z: 0.000, profile: [[0, -0.002], [0.010, 0], [0, 0.030], [-0.010, 0]]}
      - {z: 0.003, profile: [[0, -0.001], [0.006, 0], [0, 0.022], [-0.006, 0]]}
    rotate_deg: [20, 0, 35]
```

## 9. Worked Example 4: Organic SDF & Boolean Cut

```yaml
model: sculpted_bracket
model_version: 1.0.0
crease_deg: 0
parts:
  pod:
    op: sdf
    grid: 24
    blend: 0.012
    shapes:
      - {type: ellipsoid, pos: [0, 0, 0.04], radii: [0.035, 0.03, 0.04]}
      - {type: sphere, pos: [0, 0, 0.08], radius: 0.025}
  bore:
    op: cylinder
    radius: 0.008
    height: 0.12
    segments: 16
cut: {from: pod, with: [bore]}
```

## 10. Authoring Patterns That Work Today

These patterns shorten files and make scenes look better without any engine change.

### 10.1 Keep files short
- **Omit values that equal the default.** `metallic` defaults to `0.0` and `roughness` defaults to `0.5` (`data/constants.json`); do not write `metallic: 0.0` on every part. In `array`, `rotate_deg` may be omitted when copies are only translated (`offset`).
- **Name a preset instead of spelling a look.** `material: clay` gives a consistent roughness, bump, and variation in one line. To override a single field on a preset, write `material: {material: clay, color: "#9C523B"}` inside a model part (or sibling `material: clay` and `color: "#9C523B"` keys on a scene part). Presets: see section 4.
- **Omit `seed` unless you need a custom pattern.** When `bump.seed` or `roughness_variation.seed` is omitted, Stage 1 derives a deterministic seed from `<video.seed>:<node_id>`.
- **Share one definition for repeated copies.** Use `array` (below) instead of copy-pasting parts.

### 10.2 Symmetric pairs
- **Exact translations (eyes, feet, bolts, side lights): use an array of two.** Author the left one and add the offset to the right one.

```yaml
  eye_disc:
    op: cylinder
    radius: 0.0205
    height: 0.012
    segments: 12
    cap_bevel: {width: 0.0025, segments: 2}
    orient: -y
    offset: [-0.019, -0.036]
    elevation: 0.101
    array: {count: 2, offset: [0.038, 0, 0]}
    material: {color: $cream_color, roughness: 0.86}
```

- **Pairs that are rotated differently (ears, wings, scallops) stay two parts.** An array repeats the same rotation pattern for every copy.
- **`mirror` works across the plane through the part's own origin.** It cannot mirror a placed cylinder about the model's centre. It does work for an `extrude` whose profile is authored off-centre with `offset: [0, y]`: the profile is used as written, so the mirror plane is the model's `x = 0`.

```yaml
  fin:
    op: extrude
    profile: [[0.010, 0], [0.030, 0.004], [0.030, 0.020], [0.010, 0.016]]   # written on the +x side
    depth: 0.004
    mirror: {axis: x, merge: false}
```

- **Anything that must move on its own is its own part.** All copies made by an array move together, so split the part if one copy must animate separately.

### 10.3 Hinges and stems: use custom anchors, not `bottom`
`pivot: bottom` is the bottom of the part's bounding box. For a part with baked `rotate_deg` (a tilted leaf, a wing) that is not the stem end, so a sway looks wrong. Declare the real hinge point as an anchor and use it as the pivot.

```yaml
anchors:
  leaf_l_stem: [-0.018, -0.005, 0.160]
```

```yaml
# in the scene file
controls:
  sway_l: {part: leaf_l, type: rotate, axis: y, pivot: leaf_l_stem}
```

### 10.4 Organic branches and leaves (stylized plants)
A first attempt usually gives straight branches that fan out from one point and small, thin leaves. Improve it:
- Give each branch **4 to 5 path points** that bend in alternating directions, and a radius that **tapers about 3x** from base to tip.
- Vary the heights and directions of the branch tips. Do not leave a regular spoke pattern.
- Make leaves **chunkier and larger** (try 1.5 to 2 times your first size), with 3 sections so the middle is the widest.
- Put the leaf's `offset` and `elevation` at the **last path point** of its branch. The leaf base must sit within about one branch radius of that point, or it will look unattached.

```yaml
  branch_a:
    op: tube
    path: [[0, 0, 0.074], [-0.010, -0.004, 0.100], [-0.004, -0.006, 0.128], [-0.020, -0.006, 0.152], [-0.030, -0.005, 0.170]]
    radii: [0.0075, 0.0058, 0.0044, 0.0030, 0.0020]
    segments: 8
    path_segments: 6
    cap: round
  leaf_a:
    op: loft
    sections:
      - {z: 0.000, profile: [[0, -0.002], [0.008, 0.016], [0, 0.046], [-0.008, 0.016]]}
      - {z: 0.004, profile: [[0, -0.003], [0.019, 0.020], [0, 0.058], [-0.019, 0.020]]}
      - {z: 0.008, profile: [[0, -0.001], [0.007, 0.020], [0, 0.048], [-0.007, 0.020]]}
    rotate_deg: [52, -20, 130]
    offset: [-0.030, -0.005]
    elevation: 0.170
```

### 10.5 Faceted, low-poly style
- Use `crease_deg: 0` together with a low `segments` (8 to 12) on revolves and cylinders.
- Use `scale_end` on an `extrude` for tapered shards (pebbles, claws, toes) and a `loft` of 3 to 4 sections for leaves and wings.
- For a clean plate with a scalloped edge (an owl's belly), use one `extrude` with a scalloped outline. Many small overlapping cones read as a crumpled patch.

### 10.6 Do not model what cannot be seen
- A feature smaller than one pixel at the framing distance is wasted work; Stage 1 warns with `W_SUBPIXEL_FEATURE`. Merge or drop it.
- Ports and grilles on a hero asset are dark boxes unless they are large enough to show a recess; use `pockets` (with `orient`) when a real recess is visible.

## 11. Look-Dev & Camera Framing (Scene Side, v0.9)

- **A dark result is usually the scene, not the model.** Raise `scene.color_management.exposure`, use a lighter background than the plinth's shadow side, and check the `back` and `left` views with `--views`.
- **Soft studio lighting (`light: studio_soft`):** uses a large soft key area light, an opposite ~30% fill area light, and a soft rim/back light so silhouettes stay readable from every `--views` angle without harsh one-sided shadows. Keep `studio` unchanged for crisp directional shadows.
  ```yaml
  scene: {floor: {color: "#1e222a"}, background: "#141820", light: studio_soft}
  ```
- **Box camera framing (`camera.fit: box` + optional `camera.fill`):** fits all 8 corners of the `look_at` bounding box to the frame (`close: 0.85`, `medium: 0.65`, `wide: 0.40`, or explicit `fill` in `0.2..0.95`) instead of the circumscribing sphere, which prevents wide/flat plinths from looking too small. Inspect distance `d` and achieved fill per axis with `{{CLI}} check scene.yaml --json`.
  ```yaml
  camera: {view: three_quarter, shot: medium, fit: box, fill: 0.72, look_at: plinth}
  ```
- **Close-up shots and eye focus (`dof.focus_on`):** **close-up shots should use `fit: box` plus a part-level `focus_on` on the eyes** (or `<object>.<part>.<anchor>` for exact anchor tracking through parent animation) so narrow depth of field (`fstop` 2.2–2.8) keeps the eyes sharp instead of focusing on the object's base.
  ```yaml
  camera:
    view: front
    shot: close
    fit: box
    look_at: owl_fig
    dof: {focus_on: owl_fig.eyes_pupil, fstop: 2.2}
  ```
- **Controls belong in the scene today.** Put `controls` and `states` in the scene file; they are not allowed inside a model file yet (section 12.2).
- **Interactive web preview (`{{CLI}} export-web`):** Export a Three.js bundle or launch the live split-pane YAML editor with `{{CLI}} export-web scene.yaml --watch` (pass `--approx` if the scene uses `dof`, `material_noise`, `material_pbr2`, `post_glare`, or `sky_nishita`).

## 12. Planned Features (NOT AVAILABLE YET: using them raises `E_SCHEMA` or `E_RESERVED_KEY`)

Do not write these in model or scene files. They are listed so that the guide can be updated when they ship.

### 12.1 Named materials in a model file
```yaml
# NOT AVAILABLE YET
materials:
  wood: {color: $wood_color, roughness: 0.82, bump: {strength: 0.14, scale: 80.0}}
parts:
  branch_a: {op: tube, path: [[0, 0, 0], [0.01, 0, 0.05]], radius: 0.004, segments: 8, material: wood}
```
Purpose: remove repeated material blocks (an 8-branch plant repeats the same block 8 times today).

### 12.2 Controls and states inside a model file
```yaml
# NOT AVAILABLE YET
controls:
  wing_l_flap: {part: wing_l, type: rotate, axis: y, pivot: wing_l_hinge}
states:
  rest: {wing_l_flap: 0}
  flutter: {wing_l_flap: 24}
```
Purpose: the poses travel with the model, and the scene shrinks to one line per object. (Today `controls` and `states` in a model are `E_RESERVED_KEY`.)

### 12.3 Mirror about the model's centre plane
```yaml
# NOT AVAILABLE YET
  wing_l:
    op: loft
    sections: []        # authored once
    offset: [-0.042, 0.002]
    mirror: {axis: x, about: model}
```
Purpose: one definition for each left/right pair. Rules for the engine: the placement `offset.x` and the baked rotation signs are mirrored (`rotate_deg: [rx, ry, rz]` becomes `[rx, -ry, -rz]`), triangle winding is flipped, and the copy is a separate node `<part>_mirror`.

### 12.4 Reusable sub-models (macros)
```yaml
# NOT AVAILABLE YET
defs:
  leaf:
    params: {length: {type: number, default: 0.04}, width: {type: number, default: 0.024}}
    op: loft
    sections:
      - {z: 0.000, profile: [[0, -0.002], ["$width * 0.4", "$length * 0.35"], [0, $length], ["-$width * 0.4", "$length * 0.35"]]}
parts:
  leaf_crown_l: {use: leaf, params: {length: 0.05}, rotate_deg: [48, -22, 125], offset: [-0.018, -0.005], elevation: 0.160}
```
Purpose: twelve near-identical leaf definitions become twelve one-line instances. Today nested models are `E_NOT_IMPLEMENTED`.

### 12.5 Array with seeded variation
```yaml
# NOT AVAILABLE YET
    array: {count: 9, offset: [0, 0, 0], rotate_deg: [0, 0, 40], jitter: {rotate_deg: [8, 8, 15], scale: 0.12, offset: [0.002, 0.002, 0], seed: 3}}
```
Purpose: one definition gives an organic cluster (pebbles, leaves, rocks). It must be deterministic for a given `seed`.

### 12.6 Automatic anchors and aligned attachment
```yaml
# NOT AVAILABLE YET
  leaf_a:
    op: loft
    attach_to: branch_a.end
    align: true
```
Purpose: `tube` would expose `start` and `end` anchors with a direction, `revolve` would expose `top` and `bottom`, and `align: true` would orient the part along the anchor direction. Leaves could then not float away from branch tips.

### 12.7 Uniform recipe scale (needs an owner decision)
A `scale` on a `use` object that multiplies every length in the recipe (positions, sizes, radii; not angles), baked into the geometry and not an IR rest scale. Today `size` and `scale` on a `use` object are an error.

## 13. Verification Commands

Verify any model or scene before rendering or exporting with:
```bash
{{CLI}} check scene.yaml --verify-geometry --json
{{CLI}} export-web scene.yaml --watch
```
