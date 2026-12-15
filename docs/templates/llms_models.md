# {{NAME}} — Parametric Model Files (`*.model.yaml`)

Model files let you describe closed, manifold hard-surface and mechanical shapes with typed parameters instead of raw vertices.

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
| `segments` | 3 to 128 |
| `fillet_segments` | 1 to 16 |
| `array.count` | 1 to 256 |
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
- `extrude`: `profile: [[x, y], ...]`, optional `holes`, `depth`, optional `fillet`, `fillet_segments`, optional `scale_end`, optional `cap_bevel: {width, segments}` (convex profiles only), optional `pockets` (`[{profile, depth, fillet?, fillet_segments?}]`)
- `tube`: `path: [[x, y, z], ...]`, `radius` or `radii: [...]`, `segments`, `path_segments`, `cap: flat|round|open`
- `loft`: `sections: [{z, profile: [[x, y], ...]}, ...]` (strictly increasing `z`, consistent winding, no holes), `cap: true|false`, optional `fillet`, `fillet_segments`
- `sdf`: `shapes` (`sphere`, `ellipsoid`, `capsule`, `rounded_box` with `pos`, optional `rotate_deg`), optional `subtract` shapes, `blend` (>= 0), `grid` (default 32, max 96). Pair low `grid` with `crease_deg: 0` for faceted sculpted forms.
- `decal`: `image: <png>`, `size: [w, h]`, `facing: +z|-z|+x|-x|+y|-y` (or `orient` + `roll_deg`), `emission_strength`, `roughness`
- `orient`: `+x|-x|+y|-y|+z|-z` (plus optional `roll_deg: 0|90|180|270`) points local `+z` along the named axis
- `rotate_deg`: `[rx, ry, rz]` Euler rotation baked after `orient`
- `mirror`: `{axis: x|y|z, merge: true|false}`
- `array`: `{count, offset: [dx, dy, dz], rotate_deg: [rx, ry, rz]}`

### Stage 2 Boolean Difference (`cut`)
When `pockets` and `orient` are insufficient, subtract cutter parts using Blender's exact solver:
```yaml
cut: {from: body, with: [bore, slot]}
```
Cutter parts listed in `with` are validated in Stage 1, subtracted in Stage 2 (`boolean` feature), and not rendered directly.

### PBR Materials v2 & Asset Controls
- Extra material fields: `roughness_variation`, `anisotropy`, `anisotropy_rotation`, `clearcoat`, `clearcoat_roughness`, `sheen`, `subsurface`, `bump: {strength, scale, seed}`.
- Extended presets: `anodized_aluminum`, `brushed_titanium`, `brushed_metal`, `matte_stone`, `clay`, `painted_metal`, `glass`, `glow`, `rubber`, `water`.
- Assets with sidecar `shape_keys` / `materials` accept `shape: {key: value}`, `material_override: {slot: ...}`, and `shape_key.<name>` animation tracks.

Recipe parts never take node-level `bevel` or `smooth`. Objects using `use:` never take `size` or `scale`.

## 5. Starter Built-in Library

- `builtin:pedestal` — chamfered plinth + metallic cap disc
- `builtin:bottle` — revolved glass bottle + cap (`anchors.mouth`)
- `builtin:device_body` — rounded chassis + extruded faceplate with two cutouts
- `builtin:gear` — extruded gear body with bore hole + radial `array` teeth

## 6. Worked Example 1 — Revolved Bottle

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

## 7. Worked Example 2 — Radial Array Gear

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

## 8. Worked Example 3 — Oriented Pocket, Tube Branch & Lofted Leaf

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

## 9. Worked Example 4 — Organic SDF & Boolean Cut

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

Verify any model or scene before rendering with:
```bash
{{CLI}} check scene.yaml --verify-geometry --json
```
