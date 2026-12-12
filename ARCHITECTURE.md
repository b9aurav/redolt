# ARCHITECTURE.md — Config-to-Animation Engine (working title: `ENGINE`)

Status: design v0.2. Written for AI coding agents. Read it fully before writing code.
v0.2 fixes the v0.1 contradictions: object/part hierarchy, `elevation` instead of `height`, rotate pivots in the IR, the error-code list, package layout, color space, repeat merging, presets, asset import rules, MP4 encoding and the `src` format.

## 0. Rules for the implementing agent

1. **Do not invent features, keywords, fields or defaults.** If something is not in this file, stop and ask, or add it to `OPEN_QUESTIONS.md` and continue with something else.
2. **Fail loudly.** Unknown keyword, unknown channel, missing asset, unsupported mode: raise a structured error (section 10). Never skip silently, never guess.
3. **One source of truth per rule.** Constants (side offsets, light presets, color names, easing names, camera factors) live in one data file each under `engine_core/data/`. Do not duplicate them in code.
4. **Stage 1 never imports `bpy`. Stage 2 never contains validation or layout logic.** This is a legal and architectural boundary (section 2).
5. **Every behavior in this file needs a test** (section 14). No test, no merge.
6. Prefer boring code: small functions, plain dataclasses/Pydantic models (Stage 1 only), no metaprogramming.
7. **If this file contradicts itself, or a rule cannot be implemented as written, stop and report both locations (or the problem).** Do not pick an interpretation silently.

## 1. Goal and v1 scope

Turn a human-readable YAML/JSON file into an animated video, rendered by Blender.

```
video.yaml -> [Stage 1: engine-core] -> scene_ir.json -> [Stage 2: engine-blender] -> frames / video.mp4
```

**In v1:**
- Procedural primitives (box, sphere, cylinder, cone) and imported assets (`.glb`, `.blend`) described by an asset-info sidecar.
- Objects made of parts; controls (`rotate`, `bend`, `move`, `scale`, `color`), states, reusable actions, a story timeline.
- Static camera (view and shot presets), one light preset, optional floor, background color.
- Rigid attachment only. Preview and final render modes. Frame slicing.
- Errors that point back to the YAML line and column.

**Not in v1 (reserved, do not build):** audio, text objects, camera animation, light changes over time, effects/physics, humans/rigs, repeated parts (`count`, `repeat`, `under_corners`), surface/armature attachment, other targets (three.js/Unity/Unreal), Python plugins, raw property passthrough, hosted rendering.

## 2. Architecture and the hard boundary

| | Stage 1 `engine_core` | Stage 2 `engine_blender` |
|---|---|---|
| Role | Parse, validate, resolve, compile | Execute the IR in headless Blender |
| Imports `bpy` | **Never** | Yes |
| Third-party packages | Yes (Pydantic, ruamel.yaml, ...) | **No. Standard library + `bpy` only** |
| Input | YAML/JSON config, asset-info sidecars | `scene_ir.json` only |
| Output | `scene_ir.json` | Frames and/or video |
| License | TBD (see `OPEN_QUESTIONS.md`) | GPL-3.0-or-later |

Boundary rules:
- The stages communicate **only** through files and CLI subprocess calls. Neither imports the other's code.
- Stage 2 runs inside Blender's bundled Python, which has no third-party packages. It reads the IR with `json` and does only light checks (`ir_version` major, known kinds and channels). The Pydantic models and JSON Schema in `engine_ir` are used by Stage 1 and by tests, **not** by Stage 2 at runtime. A test must check that Stage 2's registry of kinds and channels covers every kind and channel in the IR JSON Schema.
- Do not put Blender property paths or Blender modifier names in the IR. The IR uses this engine's vocabulary (`bend`, `location.z`). Stage 2 translates.
- Licensing questions are decided by a lawyer, not by the agent. Do not add license headers other than the ones listed here.

## 3. Repository layout

Every package uses the same layout: `packages/<pkg>/src/<pkg>/`, with its own `pyproject.toml`. Install Stage 1 and `engine_ir` with editable installs (`pip install -e packages/engine_ir packages/engine_core`). `engine_blender` is not installed into Blender; `worker.py` adds its own `src` folder to `sys.path` at start.

```
repo/
  ARCHITECTURE.md
  OPEN_QUESTIONS.md
  packages/
    engine_ir/
      pyproject.toml
      src/engine_ir/
        models.py, schema.py     # IR Pydantic models + generated JSON Schema (no bpy)
        branding.json, branding.py   # section 18
    engine_core/                 # Stage 1 (no bpy)
      pyproject.toml
      src/engine_core/
        cli.py                   # engine check | compile | preview | render
        parse.py                 # YAML 1.2 loading with line/column tracking
        schema/                  # JSON Schema for the config language
        resolve.py               # imports, names, sandbox
        expand.py                # actions, states, repeats, parameters
        layout.py                # on_top_of, anchors, sides, camera framing
        timeline.py              # seconds -> frames, easing, conflicts, key merging
        colors.py                # named colors, hex, srgb_to_linear
        emit.py                  # build and validate scene_ir.json
        data/                    # constants.json, colors.json, light_presets.json, easings.json
    engine_blender/              # Stage 2 (imports bpy), GPL-3.0-or-later
      pyproject.toml, LICENSE
      src/engine_blender/
        worker.py                # entry: blender -b -P worker.py -- ...
        build/                   # one module per IR kind (registry)
        tools/inspect_asset.py   # writes *.assetinfo.json
  scripts/apply_branding.py      # section 18
  docs/templates/                # docs with {{NAME}} placeholders (section 18)
  capabilities/blender.json      # what Stage 2 supports (section 12)
  examples/                      # *.yaml with expected *.ir.json (golden files)
  tests/
```

Language for Stage 1: Python 3.11+, Pydantic v2, `ruamel.yaml` (YAML 1.2, preserves line numbers). Do **not** use PyYAML: it follows YAML 1.1 where `no`, `off`, `yes` become booleans.

## 4. Canonical conventions (never deviate)

| Topic | Rule |
|---|---|
| Handedness / up | Right-handed, **Z up** |
| Axes | `-Y` = front of scene (camera looks along `+Y`), `+Y` = back, `-X` = left, `+X` = right |
| Units | **Meters** for all lengths in config and IR |
| Angles | Config: **degrees**. IR: **radians**. Stage 1 converts in one function |
| Rotation | Euler with explicit `rotation_order` (default `XYZ`). **No quaternions in keyframes** (they cannot express a 720° spin). Keep angle values continuous; never wrap to [-pi, pi] |
| Transform order | Local deformations first (bend), then scale, rotate, translate; then the parent transform |
| Hierarchy | Every YAML object is a **root node** (`group`) in the IR. Its parts are child nodes. Object-level transforms and animation go on the root, never on a part (section 6) |
| Object-local frame | Origin = the object root, Z up. In v1 objects and parts have **no rest rotation and no rest scale**. Rotation, scale and bend appear only through animation or controls |
| Color | Config colors are **sRGB**. IR colors are **linear RGBA** floats 0..1. Stage 1 converts with one helper `srgb_to_linear` (standard piecewise sRGB transfer function). Stage 2 uses IR colors as they are. Color tracks interpolate in linear space |
| Time (config) | Seconds, written `0-4s`; fps is in `video` |
| Time (IR) | **Integer frames**, 0-based. IR frame `f` maps to Blender frame `f + 1` (done only in Stage 2) |
| Seconds to frame | `frame = round_half_up(seconds * fps)` |
| Frame range | Inclusive `[frame_start, frame_end]`. Default `frame_start = 0`, `frame_end = round_half_up(length_s * fps)`. A video of 8 s at 24 fps therefore has 193 frames, so the final pose is rendered |
| `size` | Always the **full bounding-box extents** in meters, for every primitive |
| Percent in actions | `at: 50%` is a fraction of one repeat of the action |

## 5. Config language (Stage 1 input)

Top-level keys (v1): `video`, `import`, `actions`, `objects`, `story`, `scene`, `camera`, `output`. Any other key is `E_SCHEMA`. Reserved keys `text`, `audio`, `advanced`, `effects` give `E_RESERVED_KEY`. `import` is implemented in milestone M6; before that, using it gives `E_NOT_IMPLEMENTED`. Input may be YAML or JSON; both go through the same schema.

Object, part, control, state and action names must match `^[a-z][a-z0-9_]*$` (no dots, so IR ids stay unambiguous). Otherwise `E_SCHEMA`.

```yaml
video: {length: 8s, fps: 24, size: 1920x1080, quality: high, seed: 1}

actions:
  bounce:
    params: [height, times]
    repeat: $times
    steps:
      - {at: 0%,   up: 0}
      - {at: 50%,  up: $height, ease: ease_out}
      - {at: 100%, up: 0,       ease: ease_in}

objects:
  table:
    position: center
    parts:
      top: {shape: box, size: [2, 1, 0.1], elevation: 0.9, color: "#8B5A2B"}
  ball:
    on_top_of: table
    side: left
    parts:
      body: {shape: sphere, size: [0.3, 0.3, 0.3], color: red}

story:
  - {object: ball, do: "bounce(0.8, 3)", time: 1-5s}

scene: {floor: {color: gray}, background: soft_blue, light: morning}
camera: {view: front, shot: medium, look_at: table}
output: video.mp4
```

### 5.1 `video`

`length` (seconds, e.g. `8s`), `fps` (integer), `size` (`WxH`), `quality` (`low|medium|high`; selects the final-render preset, including samples, from `data/constants.json`), `seed` (integer, default 0).

### 5.2 Objects and parts

| Object key | Meaning |
|---|---|
| `parts` | Required. Map of part name to part |
| `position` | Top-level objects only. A word (`center`, `left`, `right`, `front`, `back`) or `[x, y, z]` meters. Places the object **root origin** |
| `on_top_of` | Another object's name. Places this object on it (section 7) and attaches it rigidly (section 8) |
| `side` | With `on_top_of`: `left`, `right`, `front`, `back`, `center` (default `center`) |
| `controls`, `states` | See 5.5 |

An object has either `position` or `on_top_of`. Neither: `position: center`. Both: `E_SCHEMA`.

| Part key | Meaning |
|---|---|
| `shape` | `box`, `sphere`, `cylinder` or `cone`. Exactly one of `shape` / `asset` is required |
| `asset` | Path to a `.glb` or `.blend`, inside the project root |
| `size` | `[x, y, z]` full extents in meters, or one number for a uniform size. Required with `shape`. Ignored with `asset` |
| `color` | A name from `data/colors.json` or a hex string `"#RRGGBB"`. Invalid: `E_COLOR`. Default: `gray` |
| `elevation` | Meters. Height of the part's **bottom face** above the object's local `z = 0`. Default `0` |
| `offset` | `[x, y]` meters. Position of the part's center from the object origin. Default `[0, 0]` |
| `segments` | Optional integer mesh density override (section 7.3) |
| `attach_to` | `"<part>.<anchor>"`: another part of the same object. The part's bottom-center is placed on that anchor (its own `offset` and `elevation` are added) and it is attached rigidly (section 8) |

### 5.3 Story

Each `story` entry is one of:
- `{object, do, time}`: play an action. `do` is `name` or `name(arg, ...)`. Arguments are plain numbers, matched by position to the action's `params`. Wrong count: `E_PARAMS`. Unknown action: `E_UNKNOWN_ACTION`.
- `{object, from?, to, time}`: a state transition (5.5). `from` defaults to the current values.

`time` is `A-Bs` with `0 <= A < B <= video.length`, otherwise `E_TIME_RANGE`. Unknown `object`: `E_UNKNOWN_OBJECT`.

**Which node is animated:** `do` entries animate the object's **root node**. State transitions animate the **part** named by each control.

### 5.4 Actions

An action has `params` (optional list), `repeat` (integer or `$param`, default 1) and `steps`. Each step has `at` (percent), optional `ease`, and one or more channel keywords. The first step must be `0%`, the last `100%`, and percentages must strictly increase. `$name` refers to a param (`E_UNKNOWN_PARAM` if missing).

| Keyword | Kind | Meaning | IR channel |
|---|---|---|---|
| `up` | **relative** | meters along +Z | `location.z` |
| `move` | **relative** | `[dx, dy, dz]` meters | `location.x/y/z` |
| `turn` | **relative** | degrees about Z | `rotation_euler.z` |
| `turn_x`, `turn_y` | **relative** | degrees about X / Y | `rotation_euler.x/y` |
| `scale_by` | **relative** | multiplier of the base value (number or `[x,y,z]`) | `scale.x/y/z` |
| `rotate_to` | **absolute** | `[x, y, z]` degrees | `rotation_euler.x/y/z` |
| `scale_to` | **absolute** | number or `[x, y, z]` | `scale.x/y/z` |
| `color` | **absolute** | a color (applies to all parts of the object) | `material.color.r/g/b` |

Semantics:
- **Relative** step values are offsets from the **base value**: the channel's value at the moment the action (or repeat) starts. The base is the value held after any earlier track on that channel, or the rest value if none.
- For `repeat > 1`, the base of repeat `k+1` is the value at the end of repeat `k`. So `turn: 0` to `turn: 360` repeated twice is one continuous 720° spin.
- **Absolute** step values are the channel value itself. An absolute action with `repeat > 1` must have equal first and last values, otherwise `E_REPEAT_DISCONTINUITY`.
- `ease` on a step is the easing of the segment that **ends** at that step. The first step must not have `ease` (`E_SCHEMA`). Default `linear`.
- Easing names (`data/easings.json`): `linear`, `ease_in`, `ease_out`, `ease_in_out`, `step`. Aliases: `speed_up` = `ease_in`, `slow_down` = `ease_out`. Nothing else is valid.
- Key frames of repeat `k` (`0 <= k < repeat`) at fraction `p` of the repeat: `frame = start + round_half_up((k + p) * (end - start) / repeat)`, where `start` and `end` are the story entry's frames. Use this exact formula so boundaries never drift.
- **Boundary merge:** if the last key of repeat `k` and the first key of repeat `k+1` fall on the same frame (they must have equal values), emit **one** key. It carries the easing of repeat `k+1`'s first segment (the outgoing one). The same rule applies when two consecutive tracks on one channel touch at a frame with equal values.

### 5.5 Controls and states

```yaml
door:
  parts: {panel: {shape: box, size: [1, 0.08, 2.2]}}
  controls: {swing: {part: panel, type: rotate, axis: z, pivot: left_edge}}
  states:   {shut: {swing: 0}, ajar: {swing: 60}}
story:
  - {object: door, from: shut, to: ajar, time: 0-2s}
```

Control keys: `part` (required), `type` (required), `axis` (`x|y|z`), `pivot`.

| Type | Value (always **absolute, measured from the rest pose**) | `axis` | IR channel on the part |
|---|---|---|---|
| `rotate` | degrees about `axis` | required | `rotation_euler.<axis>` (with a pivot, section 8) |
| `bend` | degrees | required (bend axis, part-local) | `deform.bend.angle` |
| `move` | meters along `axis` from the rest position | required | `location.<axis>` (rest + value) |
| `scale` | factor along `axis`, or uniform if `axis` is omitted | optional | `scale.<axis>` or all three |
| `color` | a color | not allowed | `material.color.r/g/b` |

- `pivot` is allowed on `rotate` only. It is an anchor name of the **part's** bounding box (section 7.1). Default `center`. Unknown anchor: `E_UNKNOWN_ANCHOR`.
- A state is a map `control -> value`. Controls not listed keep their current value. Unknown control: `E_UNKNOWN_CONTROL`. Unknown state: `E_UNKNOWN_STATE`. Unknown part in a control: `E_UNKNOWN_PART`.
- A transition creates one track per control whose value changes. Rest value of every control is `0` (`1` for `scale`).

### 5.6 Scene, camera, output

- `scene.floor`: `{color: C}` or omitted (no floor). `scene.background`: a color (default `soft_blue`). `scene.light`: `morning`, `noon`, `sunset` or `studio` (default `studio`; values in `data/light_presets.json`). Unknown name: `E_UNKNOWN_PRESET`.
- `camera.view`: `front`, `back`, `left`, `right`, `top` (default `front`). `camera.shot`: `close`, `medium`, `wide` (default `medium`). `camera.look_at`: an object name or `[x, y, z]`; default is the center of all top-level objects combined. The camera is **static** in v1. Framing formulas: section 7.4.
- `output` is required: a path ending in `.mp4`, or `{path, format}` with `format` `mp4` or `png_sequence`. The path is **relative to the project root** and Stage 1 copies it into the IR exactly as written, after normalizing only the separators to `/` and removing a leading `./` (so `video.mp4` stays `"video.mp4"`; Stage 1 never adds a folder such as `out/`). Absolute paths and `..` are `E_PATH_ESCAPE`. For `png_sequence` the path is a folder name.

## 6. The IR (`scene_ir.json`)

The IR is explicit: no shortcuts, no names that need resolving, no seconds, no percentages, no preset names that Stage 2 would have to look up.

```json
{
  "ir_version": "0.1.0",
  "producer": {"name": "engine-core", "version": "0.1.0"},
  "source": {"entry": "video.yaml", "sha256": "..."},
  "canonical": {"up": "Z", "handedness": "right", "unit": "m", "angle": "rad", "rotation_order": "XYZ", "frame_base": 0},
  "seed": 1,
  "video": {"fps": 24, "width": 1920, "height": 1080, "frame_start": 0, "frame_end": 192},
  "assets": [],
  "objects": [
    {
      "id": "table", "src": {"file": "video.yaml", "line": 13, "column": 3, "yaml_path": "objects.table"},
      "parent": null, "attach": null, "pivot": null,
      "geometry": {"kind": "group"}, "material": null, "deform": {},
      "transform": {"location": [0, 0, 0], "rotation_euler": [0, 0, 0], "rotation_order": "XYZ", "scale": [1, 1, 1]}
    },
    {
      "id": "table.top", "src": {"file": "video.yaml", "line": 16, "column": 7, "yaml_path": "objects.table.parts.top"},
      "parent": "table", "attach": null, "pivot": null,
      "geometry": {"kind": "primitive", "shape": "box", "size": [2, 1, 0.1], "segments": 1},
      "material": {"color": [0.2582, 0.1022, 0.0242, 1.0], "roughness": 0.5, "metallic": 0.0}, "deform": {},
      "transform": {"location": [0, 0, 0.95], "rotation_euler": [0, 0, 0], "rotation_order": "XYZ", "scale": [1, 1, 1]}
    },
    {
      "id": "ball", "src": {"file": "video.yaml", "line": 17, "column": 3, "yaml_path": "objects.ball"},
      "parent": "table", "attach": {"to": "table", "anchor": "top", "mode": "rigid"}, "pivot": null,
      "geometry": {"kind": "group"}, "material": null, "deform": {},
      "transform": {"location": [-0.5, 0, 1.0], "rotation_euler": [0, 0, 0], "rotation_order": "XYZ", "scale": [1, 1, 1]}
    },
    {
      "id": "ball.body", "src": {"file": "video.yaml", "line": 21, "column": 7, "yaml_path": "objects.ball.parts.body"},
      "parent": "ball", "attach": null, "pivot": null,
      "geometry": {"kind": "primitive", "shape": "sphere", "size": [0.3, 0.3, 0.3], "segments": 32},
      "material": {"color": [1.0, 0.0, 0.0, 1.0], "roughness": 0.5, "metallic": 0.0}, "deform": {},
      "transform": {"location": [0, 0, 0.15], "rotation_euler": [0, 0, 0], "rotation_order": "XYZ", "scale": [1, 1, 1]}
    }
  ],
  "tracks": [
    {
      "id": "t1", "src": {"file": "video.yaml", "line": 24, "column": 5, "yaml_path": "story[0]"},
      "target": {"object": "ball", "channel": "location.z"},
      "keys": [
        {"frame": 24,  "value": 1.0, "easing": "ease_out"},
        {"frame": 40,  "value": 1.8, "easing": "ease_in"},
        {"frame": 56,  "value": 1.0, "easing": "ease_out"},
        {"frame": 72,  "value": 1.8, "easing": "ease_in"},
        {"frame": 88,  "value": 1.0, "easing": "ease_out"},
        {"frame": 104, "value": 1.8, "easing": "ease_in"},
        {"frame": 120, "value": 1.0, "easing": "linear"}
      ]
    }
  ],
  "camera": {"location": [0.0, -5.527647, 2.581128], "look_at": [0.0, 0.0, 1.1], "lens_mm": 50, "sensor_width_mm": 36},
  "lights": [{"preset": "morning", "type": "SUN", "color": [1.0, 0.85, 0.7], "energy": 3.0, "rotation_euler": [0.9, 0.0, 0.6]}],
  "environment": {"floor": {"color": [0.2159, 0.2159, 0.2159, 1.0], "size": 50}, "background": [0.3185, 0.521, 0.7913, 1.0]},
  "audio": [],
  "output": {
    "path": "video.mp4", "format": "mp4",
    "frame_start": 0, "frame_end": 192,
    "preview": {"engine": "fast", "width": 960, "height": 540, "samples": 16},
    "final":   {"engine": "quality", "width": 1920, "height": 1080, "samples": 128}
  }
}
```

(This example is the compiled form of the section 5 YAML; camera numbers are the output of the section 7.4 formula, not hand-picked values. The `bounce` track starts at frame 24, repeats three times of 32 frames each, and merges the boundary keys at frames 56 and 88. Light values and named colors come from `data/` files and are provisional.)

IR rules:
- `objects` is a **flat list**. **Every YAML object emits a root node** (`geometry.kind = "group"`, id = the YAML name, e.g. `ball`). Each part emits a node with id `<object>.<part>` (e.g. `ball.body`).
- Parents: a part's `parent` is its object root, unless it has `attach_to` (then the attach target part). An object root's `parent` is `null`, or the object it is attached to (`on_top_of`). A node's `transform` is expressed in its **parent's local frame**.
- `attach` is `null` or `{"to": <id>, "anchor": <anchor name>, "mode": "rigid"}`. When non-null, `parent` must equal `attach.to` (`on_top_of` and `attach_to` produce attachments; a plain part-to-root link is not an attachment).
- **`attach.anchor` is always resolved on the bounding box of the `attach.to` node.** If `to` is an object root (group), that box is the object's combined AABB. If `to` is a part, it is that part's AABB. `on_top_of: P` always emits `{"to": "P", "anchor": "top", "mode": "rigid"}`. `attach_to: "<part>.<anchor>"` emits `{"to": "<object>.<part>", "anchor": "<anchor>", "mode": "rigid"}`. The anchor names are the ones in section 7.1.
- **Float output:** every float is written rounded to 6 decimal places (`-0.0` becomes `0.0`). The examples in this file show fewer digits only for readability.
- **Which node gets what:** object-level `position`/`on_top_of` placement and `do` actions go on the **root**. Control-driven channels go on the **part**.
- `geometry.kind`: `group` (no geometry), `primitive` (`shape`, `size`, `segments`), `asset` (`asset_id`, refers to `assets[]`).
- `material`: `color` (linear RGBA), `roughness`, `metallic` (defaults in `data/constants.json`), or `null` for groups.
- `pivot` is `null` or `[x, y, z]` in the node's **local frame**; see section 8.
- `src` is an object `{file, line, column, yaml_path}` on every object and track. Stage 2 copies it into runtime errors.
- Ids are unique, match `^[a-z][a-z0-9_.]*$`.
- **Track = one channel.** Allowed channels in v1: `location.x|y|z`, `rotation_euler.x|y|z`, `scale.x|y|z`, `deform.bend.angle`, `material.color.r|g|b`. (Camera animation is reserved.)
- `keys[].easing` describes the segment that **starts** at that key (the config's `ease` is the segment that ends at a step, so Stage 1 shifts it to the previous key). The last key's easing is ignored; write `linear`.
- Between key frames the value is interpolated; before the first key and after the last key it is held.
- `engine: fast | quality` are abstract names. Stage 2 maps them to real Blender engines at runtime (section 11).
- `audio` is reserved and always `[]` in v1. Do not remove it.
- `ir_version` follows semver. Adding optional fields = minor. Changing the meaning of units, order, time or rotation = major.
- Stage 1 validates the finished IR against the generated JSON Schema before writing it. Stage 2 checks `ir_version` major only.

## 7. Layout semantics (Stage 1)

All layout uses axis-aligned bounding boxes (AABB) in meters, from analytic primitive data or the asset-info sidecar (section 9). Because v1 has no rest rotation or scale, AABBs need no rotation math.

### 7.1 Anchors and part placement

- **Anchors** of an AABB with `min`, `max`, `c = (min + max) / 2`: `top = (c.x, c.y, max.z)`, `bottom = (c.x, c.y, min.z)`, `left_edge = (min.x, c.y, c.z)`, `right_edge = (max.x, c.y, c.z)`, `front_edge = (c.x, min.y, c.z)`, `back_edge = (c.x, max.y, c.z)`, `center = c`. Any other name: `E_UNKNOWN_ANCHOR`.
- **Part placement** in the object frame: a primitive part's center is `(offset.x, offset.y, elevation + size.z / 2)`. An asset part is placed so that its AABB bottom-center lands at `(offset.x, offset.y, elevation)`, so its IR `location = (offset.x - bbox.cx, offset.y - bbox.cy, elevation - bbox.min.z)`. A part with `attach_to` adds the target anchor's position (in the object frame) to its own `offset`/`elevation`.
- **Object AABB** = union of its part AABBs in the object frame.

### 7.2 Placing objects

- **Top-level object:** root `location = position`. Words: `center = (0, 0, 0)`, `left = (-1.5, 0, 0)`, `right = (1.5, 0, 0)`, `front = (0, -1.5, 0)`, `back = (0, 1.5, 0)` (constants, provisional, in `data/constants.json`). Numeric `[x, y, z]` is allowed.
- **`on_top_of: P`** (P is an object root; compute in P's frame, with P's AABB `PB` and the child's AABB `CB` in its own frame):
  `location = (PB.c.x + side.x * PB.size.x - CB.c.x, PB.c.y + side.y * PB.size.y - CB.c.y, PB.max.z - CB.min.z)`.
  `side` fractions (constants): `left = (-0.25, 0)`, `right = (0.25, 0)`, `front = (0, -0.25)`, `back = (0, 0.25)`, `center = (0, 0)`.
  The child root gets `parent = P` and `attach = {to: P, anchor: "top", mode: "rigid"}`.
- Worked check (must be a test): table top part at elevation 0.9, size `[2, 1, 0.1]` gives `PB.max.z = 1.0`. Ball with `size 0.3` has `CB.min.z = 0`. Ball root `location = (-0.5, 0, 1.0)`; the ball part center is at `z = 0.15`.
- Layout is computed once, at the rest pose. Animation never re-runs layout.

### 7.3 Primitive mesh density (`segments`)

`segments` is one integer N. `box`: N subdivisions along each axis (default 1). `sphere`: N segments around and N / 2 rings (default 32). `cylinder`, `cone`: N radial segments and N height rows (default 32). Stage 1 raises N so that any part with a `bend` control has at least 16 vertex rows along the bend axis (section 8).

### 7.4 Camera framing (static camera)

Constants in `data/constants.json` (provisional): `lens_mm = 50`, `sensor_width_mm = 36`, `elevation_deg = 15`, `shot_factor = {close: 0.6, medium: 1.0, wide: 1.6}`, `default_radius_m = 1.0`.
1. Target AABB = combined world AABB of the `look_at` object and every object attached to it (directly or indirectly). `T` = its center; `R` = half of its diagonal length. For an explicit `[x, y, z]`, `T` is that point and `R = default_radius_m`. With no `look_at`, use all top-level objects.
2. Horizontal FOV `h = 2 * atan(sensor_width / (2 * lens))`. Aspect `a = width / height`. Vertical FOV `v = 2 * atan(tan(h / 2) / a)`. `f = min(h, v)`.
3. Distance `d = shot_factor * R / sin(f / 2)`.
4. Horizontal directions: front `(0, -1, 0)`, back `(0, 1, 0)`, left `(-1, 0, 0)`, right `(1, 0, 0)`. Location = `T + d * (dir * cos(el) + (0, 0, sin(el)))` with `el = elevation_deg`. For `top`: location = `T + (0, 0, d)` and the camera's up vector is `+Y`.
5. Check (must be a test): for the section 5 example the formula gives location `(0, -5.527647, 2.581128)` looking at `(0, 0, 1.1)`. The test computes the expected value with an **independent reference implementation written in the test itself**, and compares with tolerance `1e-3`. Never paste rounded numbers from this document into golden files; golden IR files are generated by Stage 1 (section 14).

### 7.5 Floor

`scene.floor` becomes a plane at `z = 0` of size `data/constants.json.floor_size_m` (default 50) with the given color.

## 8. Attachment, pivots and deformation

- v1 supports **rigid** attachment only. The IR carries it explicitly (section 6). Modes `vertex` and `surface` are reserved: `E_UNSUPPORTED_ATTACH_MODE`.
- If a node is rigidly attached to a part that has a `deform.bend` track, Stage 1 emits warning `W_RIGID_ON_DEFORM` (the child follows the parent's transform, not its bend).

### 8.1 Rotation pivots

A `rotate` control with `pivot: <anchor>` compiles to `pivot = [x, y, z]` on the controlled part: the anchor's position **in the part's local frame**.

Stage 2 builds the pivot like this: create an Empty `<id>.pivot`, set its parent to the part's parent, place it at `part.location + pivot` (parent frame), and parent the part to it with local location `-pivot`. Tracks on `rotation_euler.*` for that id are applied to the **pivot Empty**. This is exact: no sampled arcs.

Restrictions (in v1, guaranteed by "no rest rotation or scale"): a part with a non-null `pivot` may have only `rotation_euler.*` tracks. Any `location.*` or `scale.*` track on it is `E_PIVOT_UNSUPPORTED`. The default pivot is `center`. Stage 1 emits `pivot = null` when the pivot point equals the part origin (always true for primitives, whose origin is their center), and an explicit `pivot` otherwise (for example for assets).

### 8.2 Bend

`deform.bend` fields: `axis` (`X|Y|Z`, part-local), `angle` (radians, initial value `0`), `pivot` (`[x, y, z]` in the part's local frame: the modifier's origin), `limit` (`[0, 1]`, optional fraction of the part along the axis). Stage 2 creates an Empty for the modifier origin (same technique as 8.1, but a different purpose and a different field: `deform.bend.pivot`, not the node's `pivot`).

Bend needs vertex rows along its axis. Stage 1 checks the minimum of **16 rows**:
- Primitives: Stage 1 raises `segments` (section 7.3).
- Assets: if `segments.<axis>` from the sidecar is below 16, Stage 1 adds `"pre_subdivide": {"levels": n, "mode": "SIMPLE"}` to the node, with `n` the smallest integer so that `segments * 2^n >= 16`. Mode **SIMPLE** only (Catmull-Clark would round hard edges). Maximum `n = 4`. If `segments == 0` or `n > 4`: `E_DENSITY_LOW`.

## 9. Asset info sidecars

File: `<asset>.assetinfo.json`, generated once by `engine_blender/tools/inspect_asset.py` inside Blender, read by Stage 1.

```json
{
  "asset_id": "car", "source": "car.glb", "sha256": "...",
  "blender_version": "x.y.z",
  "bbox": {"min": [-1, -2, 0], "max": [1, 2, 1.5]},
  "anchors": {"top": [0, 0, 1.5], "front_edge": [0, -2, 0.7]},
  "segments": {"x": 24, "y": 60, "z": 18},
  "shape_keys": ["smile"], "bones": ["door.L"], "materials": ["paint"]
}
```

- Values are in canonical space (Z up, meters) **after import**. glTF is Y-up; Blender's importer converts it, so measure after import.
- **Import rules (identical in `inspect_asset.py` and Stage 2):** ignore every imported object that is not a mesh or an empty (cameras, lights and armatures are skipped in v1). The bounding box is the combined world-space AABB over **all** imported meshes. Stage 2 parents all imported meshes under **one root Empty** per asset part, and positions that Empty using the IR `location` (section 7.1).
- `segments.<axis>` = number of distinct vertex rows along that axis over all meshes (merge tolerance 1e-4 m).
- Primitives need no sidecar; Stage 1 computes them analytically, and Stage 2 must build them with exactly the same extents (golden test).
- Missing sidecar for an imported asset: `E_ASSETINFO_MISSING` with the command to generate it.
- Sidecar `sha256` must match the asset file, otherwise `E_ASSETINFO_STALE`.

## 10. Stage 1 pipeline, errors and the source map

Order (each step is a pure function; do not merge steps):
1. `parse`: load YAML 1.2 / JSON with line and column for every node.
2. `validate_config`: JSON Schema. Collect **all** errors, not just the first.
3. `resolve_imports`: load imports, detect cycles, apply sandbox (section 13).
4. `resolve_names`: objects, parts, controls, states, actions, anchors, presets, colors. Suggest near matches ("did you mean ...?").
5. `expand`: action parameters, repeats, state transitions into per-channel key lists (running base values, section 5.4).
6. `layout`: section 7.
7. `timeline`: seconds to frames, easing shift (config `ease` on the arriving segment becomes `easing` on the previous key), boundary merge (section 5.4), **conflict check**.
8. `emit`: build the IR, validate it, write it with sorted keys and stable formatting (so diffs and golden tests are stable).

**Conflict rule (v1):** two tracks on the same `(object, channel)` whose frame ranges overlap raise `E_CONFLICT`. Touching at exactly one frame is allowed only if the values are equal (then the keys merge); otherwise `E_CONFLICT`.

**Error format** (human text, and JSON with `--json`):
```json
{"code": "E_UNKNOWN_PART", "message": "ball has no part 'wing'",
 "src": {"file": "video.yaml", "line": 14, "column": 7, "yaml_path": "story[2].object"},
 "hint": "did you mean 'body'?"}
```

Unknown top-level keys and wrong types are `E_SCHEMA`. Unknown names get their specific code below, not `E_SCHEMA`.

**Stage 1 codes (v1):** `E_SCHEMA`, `E_RESERVED_KEY`, `E_NOT_IMPLEMENTED`, `E_DUPLICATE_ID`, `E_UNKNOWN_OBJECT`, `E_UNKNOWN_PART`, `E_UNKNOWN_CONTROL`, `E_UNKNOWN_STATE`, `E_UNKNOWN_ACTION`, `E_UNKNOWN_PARAM`, `E_PARAMS`, `E_UNKNOWN_ANCHOR`, `E_UNKNOWN_PRESET`, `E_COLOR`, `E_TIME_RANGE`, `E_CONFLICT`, `E_REPEAT_DISCONTINUITY`, `E_PATH_ESCAPE`, `E_ASSET_MISSING`, `E_ASSETINFO_MISSING`, `E_ASSETINFO_STALE`, `E_DENSITY_LOW`, `E_UNSUPPORTED_ATTACH_MODE`, `E_PIVOT_UNSUPPORTED`, `E_UNSUPPORTED_BY_TARGET`, `E_IMPORT_CYCLE`, `E_LIMIT`. Warnings start with `W_` (`W_RIGID_ON_DEFORM`).

**Stage 2 codes (v1), printed as `ENGINE_ERROR`:** `X_IR_VERSION`, `X_UNKNOWN_KIND`, `X_UNKNOWN_CHANNEL`, `X_ASSET_IMPORT_FAILED`, `X_ENCODER_UNAVAILABLE`, `X_KEYFRAME_MISMATCH`, `X_BUILD_FAILED`.

Do not add codes without adding a test. CLI exit codes: `0` ok, `1` config errors, `2` internal error, `3` executor error.

## 11. Stage 2 — Blender executor

Command:
```
blender --factory-startup -b -P packages/engine_blender/src/engine_blender/worker.py -- --ir scene_ir.json --mode preview|final --out DIR [--frames A-B]
```

Rules:
- Standard library + `bpy` only (section 2). `worker.py` adds its own `src` directory to `sys.path`.
- Start from `--factory-startup` and **delete the default cube, camera and light** before building.
- Use the data API (`bpy.data`) wherever possible. Avoid `bpy.ops` that depend on selection, active object or UI context.
- Build order: scene settings, assets, objects (list order, parents first), pivot Empties, materials, deform setup (pre-subdivision, then bend), camera, lights, environment, tracks, render.
- One builder function per IR kind in a registry. **Unknown kind or channel raises an error (`X_UNKNOWN_KIND`, `X_UNKNOWN_CHANNEL`); never skip.**
- Group nodes are Empties. Pivot nodes are Empties (section 8.1). Tracks that target a pivoted node are applied to its pivot Empty.
- Scene units: metric, `scale_length = 1.0`. Set `render.fps = fps` and `fps_base = 1`.
- Frame mapping: `blender_frame = ir_frame + 1`. Set `frame_start/frame_end` from the output block or `--frames`.
- Insert keyframes with `keyframe_insert(data_path, index=, frame=)`, then set interpolation and easing on the created F-curve keyframes. After insertion verify the key count equals the IR (`X_KEYFRAME_MISMATCH`).
- Bend: Simple Deform modifier, method BEND, axis from the IR, origin = an Empty at `deform.bend.pivot`. Animate the modifier angle.
- Colors: set the IR linear values directly on the material's Base Color. Do no conversion.
- Engines: `fast` and `quality` map to real engines **at runtime** by reading the valid values of `scene.render.engine` for the running Blender version. Do not hardcode engine identifiers (they changed between versions). Preview prefers Workbench or EEVEE, final prefers Cycles.
- **MP4 output uses Blender's built-in FFMPEG encoder.** Do not depend on an external `ffmpeg` binary. Set the format with a feature guard, never a version-number check:
  ```python
  img = scene.render.image_settings
  if hasattr(img, "media_type"):      # Blender 5.x filters file_format by media type
      img.media_type = 'VIDEO'
  img.file_format = 'FFMPEG'
  scene.render.ffmpeg.format = 'MPEG4'
  scene.render.ffmpeg.codec = 'H264'
  ```
  For PNG frames do the reverse: `if hasattr(img, "media_type"): img.media_type = 'IMAGE'`, then `img.file_format = 'PNG'`. If the encoder is unavailable: `X_ENCODER_UNAVAILABLE`.
- **Output location:** `--out DIR` is the base directory (default: the project root). The file is `<DIR>/<output.path>`. Stage 2 refuses any resolved path outside `DIR`.
- Slices (`--frames`) and `png_sequence` write one PNG per frame, rendered frame by frame (`frame_set`, then a still render to an explicit path), named `<path>/frame_<IR frame, 6 digits>.png`. File names use the **IR frame number (0-based)**, not Blender's. A full render with `format: mp4` writes the MP4 directly.
- Any other API that differs between Blender versions (engine identifiers, `media_type`) uses feature checks the same way. The supported Blender version range is an open question (section 17); the executor must not assume one.
- Seeds: apply `seed` to Python `random` and to any Blender seed property used.
- Errors: print one line `ENGINE_ERROR {json}` with the same shape as section 10 (including the IR `src` object) and exit non-zero. Stage 1 prints it with the original YAML line.
- Stage 2 does **not** validate the config, resolve names or compute layout. If something is wrong in the IR, report it.

## 12. Capabilities

`capabilities/blender.json` lists supported channels, deform types, geometry kinds and engines. Stage 1 reads it before emitting the IR. A channel not supported by the chosen target raises `E_UNSUPPORTED_BY_TARGET`. This file is what lets other targets be added later without changing the config language.

## 13. Security (assume configs may be written by an AI or a stranger)

- Parse YAML only with a safe loader. No tags, no code, no object construction.
- **Project root sandbox:** all paths resolve inside the project root. Reject absolute paths, `..` segments that leave the root, URLs, and symlinks that leave the root (`E_PATH_ESCAPE`).
- Imports resolve **relative to the importing file**, then are normalized and checked against the root.
- The IR contains an `assets` table with id, root-relative path and sha256. Stage 2 uses only those entries and never builds paths itself.
- Limits (raise `E_LIMIT`): max file size 2 MB, max import depth 8, max objects 2000, max keys per track 5000, max total frames 100000.
- No `eval`, no `exec`, no shell strings. Subprocesses use argument lists.
- No raw Blender property paths in v1.

## 14. Determinism, tests and CI

- Same config + same assets + same engine version -> **byte-identical IR**. Sort keys, fixed float formatting, no timestamps in the IR.
- Rendered pixels may differ across GPUs and denoisers. Do not promise pixel-identical video. Compare with a tolerance.
- Frame slices only work for state-free animation. Physics or cache-based effects are out of scope for v1.

Test layers:
1. **Stage 1 unit tests (no Blender):** parser line numbers, schema errors, each error code, layout formulas, time conversion (include rounding cases such as `1/3 s` at 30 fps), easing, conflict detection, sandbox escapes (`../`, absolute, symlink).
2. **Golden IR tests:** every file in `examples/*.yaml` compiles to the committed `*.ir.json`. Golden files are **generated by Stage 1** (`pytest --update-golden`) and then reviewed by a human; never hand-edit numbers in them. Compare with exact equality except floats, which use tolerance `1e-6`.
3. **Executor tests (headless Blender):** build the IR, then assert on the resulting scene: object count, transforms at chosen frames, keyframe counts, bbox of primitives equals the analytic bbox.
4. **Render smoke tests:** preview render of two frames; check image size and non-empty content.
5. **Negative tests:** one per error code.

## 15. Milestones (do them in order; stop at each "done" and report)

| # | Build | Done when |
|---|---|---|
| M0 | Repo with the `packages/<pkg>/src/<pkg>/` layout and editable installs, `engine_ir` models + IR JSON Schema, `OPEN_QUESTIONS.md`, branding (section 18: `branding.json`, `BRAND`, `scripts/apply_branding.py`, rename test), CI checks (no `bpy` in Stage 1) | The section 6 example IR validates; an invalid IR fails; rename test passes |
| M1 | Executor (stdlib + `bpy` only): groups, primitives, `location` tracks, static camera, one light, floor, background, preview render | The section 6 example IR renders a preview; ball root, table top and ball part have the transforms in the IR |
| M2 | Stage 1 parser, schema, errors with line and column, `expand` for actions, repeats and boundary merging | The section 5 YAML compiles to `examples/ball_bounce.ir.json`, which a human has checked against section 6 (structure and keys exactly, camera floats within `1e-3`) |
| M3 | Layout (`on_top_of`, sides, anchors, `elevation`, `offset`), camera framing | Worked checks in 7.2 and 7.4 pass; ball sits exactly on the table top |
| M4 | Controls and states: `rotate` (with pivot Empties), `scale`, `move`, `color`; color conversion | Door example animates correctly in executor tests; sRGB to linear test passes |
| M5 | `bend`, density checks, `pre_subdivide`, bend Empty | Stem bend example passes; low-density asset gives `E_DENSITY_LOW` |
| M6 | Asset info tool, multi-mesh import rules, `import`, sandbox | Escape tests pass; sidecar workflow works |
| M7 | `check`, `preview`, `render` CLI, frame slicing, final render, built-in MP4 encoding | Full example renders in both modes without an external ffmpeg |

## 16. Common mistakes checklist (verify before every commit)

- [ ] Stage 1 contains no `import bpy` (add a CI grep that fails the build).
- [ ] Stage 2 imports only the standard library and `bpy` (no Pydantic, no `engine_ir`).
- [ ] No Blender names in the IR (`SIMPLE_DEFORM`, `modifiers['...']`).
- [ ] Every YAML object emits a root `group` node; object-level actions target the root, control channels target the part.
- [ ] Degrees only in config, radians only in IR, converted in exactly one function.
- [ ] Colors converted from sRGB to linear in exactly one helper; Stage 2 never converts.
- [ ] Frames are integers; seconds never reach Stage 2; the `+1` Blender frame offset exists in one place.
- [ ] Config `ease` (arriving segment) is shifted to the previous key's `easing` (starting segment).
- [ ] Repeat boundary keys are merged with the outgoing easing; the repeat-frame formula is used exactly.
- [ ] Relative action values are offsets from the running base value; absolute ones are not.
- [ ] Rotation keyframes are not wrapped or normalized; Euler order is always explicit.
- [ ] Pivoted parts use a pivot Empty; location or scale tracks on them raise `E_PIVOT_UNSUPPORTED`.
- [ ] Default scene objects removed in the executor; the executor does not depend on selection or the active object.
- [ ] Imported glTF measured **after** Blender's import conversion; non-mesh objects ignored.
- [ ] The primitive built by the executor has the same extents as Stage 1 assumed.
- [ ] YAML loaded as 1.2 (`no` stays a string). Colors and times are strings.
- [ ] Unknown keys, channels, kinds, names and presets raise their specific error codes.
- [ ] Engine identifiers are resolved at runtime, not hardcoded. MP4 uses Blender's built-in encoder.
- [ ] IR output is deterministic (sorted keys, stable floats).
- [ ] Every new behavior has a test and every new error code has a negative test.

## 17. Open questions (agent must not decide these)

Create `OPEN_QUESTIONS.md` with these and leave them open: project name; license of Stage 1 and `engine_ir`; plugin manifest format; audio; additional targets and their adapters; surface/armature attachment; light transitions over time; camera animation; text objects; repeated parts; hosted rendering; the supported Blender version range. Also the **provisional constants** the owner will review: position words, `side` fractions, camera framing constants, named colors (`data/colors.json`), light presets (`data/light_presets.json`), quality presets, default roughness/metallic, floor size.

## 18. Project name and branding (must be easy to change)

The project name is **undecided**. In this file and in the code, `ENGINE` is only a placeholder. The name must be changeable by editing **one file** and running **one script**.

### 18.1 Two kinds of names

1. **Internal names never change.** Keep these generic forever: `engine_ir`, `engine_core`, `engine_blender`, `scene_ir.json`, error codes, IR field names. Do not put the project name in any internal identifier, module path, class name or JSON key.
2. **Branding names come from one file.** Anything a user sees or types can change: CLI command, distribution (PyPI) name, environment variable prefix, messages, docs titles, the IR `producer` display name, default output folder name.

### 18.2 Single source of truth

Create `packages/engine_ir/src/engine_ir/branding.json`:

```json
{
  "name": "ENGINE",
  "slug": "engine",
  "cli_command": "engine",
  "dist_prefix": "engine",
  "env_prefix": "ENGINE",
  "tagline": "Config-driven animation",
  "domain": null,
  "repo_url": null
}
```

- `name`: display name in docs and messages. `slug`: lowercase, used for file and folder names. `cli_command`: the command users type. `dist_prefix`: prefix for distribution names (for example `<prefix>-core`). `env_prefix`: environment variables become `<PREFIX>_PROJECT_ROOT`, and so on.
- Add `engine_ir/branding.py` that loads this file with `importlib.resources` and exposes a frozen `BRAND` object. **All code reads names from `BRAND`.** Nothing else defines a name.

### 18.3 Rules for code and docs

- Never hard-code the project name, CLI command, environment prefix or domain in code, tests, error messages or CLI help. Use `BRAND.name`, `BRAND.cli_command`, `BRAND.env_prefix(...)`.
- Environment variables are read through one helper, `branding.env("PROJECT_ROOT")`, which adds the prefix.
- Markdown docs use placeholders `{{NAME}}`, `{{SLUG}}`, `{{CLI}}`, `{{DOMAIN}}` in source templates under `docs/templates/`. A script renders them into `README.md` and `docs/`. Do not edit rendered files by hand.
- Golden IR test files must not contain the project name. The IR's `producer.name` stays `engine-core` (an internal name), and the display name is not stored in the IR.

### 18.4 Rename script

Create `scripts/apply_branding.py`:
- Reads `branding.json`.
- Updates the places that cannot read it at runtime: `pyproject.toml` distribution names and the CLI entry point (`[project.scripts]`), the docs templates, and the CI workflow names.
- Is idempotent (running twice changes nothing the second time).
- Supports `--check`, which exits non-zero if any generated file is out of date with `branding.json`. CI runs this.
- Never renames folders, Python packages or imports (they are internal names).

### 18.5 Tests and CI

- **Hard-coded name check:** a CI step fails if the literal strings `ENGINE` (outside `branding.json`, templates, `ARCHITECTURE.md` and `OPEN_QUESTIONS.md`) or any future chosen name appear in `packages/**/*.py`.
- **Rename test:** copy the repo to a temp folder, change `name`, `slug` and `cli_command` in `branding.json`, run `apply_branding.py`, then run the test suite. It must pass, and `<new_cli> --help` must show the new name.
- **Check test:** `apply_branding.py --check` passes on a clean tree.

### 18.6 When the name is decided

The only steps should be: edit `branding.json`, run `python scripts/apply_branding.py`, run the tests, commit. Registering the domain, GitHub organization, PyPI and npm names, and the trademark filing are done by the owner, not by the agent.
