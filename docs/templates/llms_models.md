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
| Holes per `extrude` | max 64 |
| Parts per model | max 64 |
| Model file size | max 256 KB |
| Unique triangles per recipe | max 500,000 |

## 4. Operations & Modifiers

Fixed order per part: **base `op`** -> optional **`mirror`** -> optional **`array`**.

- `rounded_box`: `size: [x, y, z]`, `radius`, `fillet_segments`
- `cylinder`: `radius`, `height`, `segments`, optional `cap_bevel: {width, segments}`
- `cone`: `radius`, optional `top_radius`, `height`, `segments`, optional `cap_bevel`
- `revolve`: `profile: [[r, z], ...]` (first and last `r == 0`, all `z >= 0`), `segments`, optional `fillet`, `fillet_segments`
- `extrude`: `profile: [[x, y], ...]`, optional `holes`, `depth`, optional `fillet`, `fillet_segments` (preserves authored `x, y`)
- `mirror`: `{axis: x|y|z, merge: true|false}`
- `array`: `{count, offset: [dx, dy, dz], rotate_deg: [rx, ry, rz]}`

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

Verify any model or scene before rendering with:
```bash
{{CLI}} check scene.yaml --verify-geometry --json
```
