# ARCHITECTURE.md: Config-to-Animation Engine (working title: `ENGINE`)

Status: design v0.9. Written for AI coding agents. Read it fully before writing code.

**How to read this file.** Sections 0 to 18 (IR `0.1.0`, M0-M7), Sections 20 to 28 (P0-P5, G0-G3), Section 29 (H0-H6), Section 30 (v0.9), Section 31 (interactive Three.js web preview, T0-T2), and Section 32 (five-layer Geometry IR & Redolt Studio) are implemented. Do not implement any future `[planned]` sections until explicitly started.
v0.11 (section 32) adds the five-layer Geometry IR (`extrude`, `lathe`, `mesh`, `csg`, `sdf`, normalized `asset`) with 1:1 `manifold-3d` / Blender parity, custom model anchor control pivots, allowed-value Stage 1 diagnostics, and Redolt Studio (client-side Pyodide + WASM + Three.js + Open Agentic Web).
v0.10 (section 31) implements the interactive Three.js web preview target (`engine_three`, `capabilities/threejs.json`, `engine export-web`, `EMSH` v1 binary mesh export, extrinsic-to-intrinsic Euler mapping, `QUAD` easing parity, world-space camera up-vectors, T1 playback/cuts/pivots/assets, and T2 `--watch` SSE live reload).
v0.9 adds opt-in `fit: box` camera framing, part/anchor `dof.focus_on` targets, and the `studio_soft` area light preset behind feature `light_area` (section 30).
v0.8.1 resolves v0.8 review items: backward-compatible `shape_keys` sidecar format (section 9), `decal` as a dedicated IR geometry kind with H0 facing support (29.3), explicit `orient`/`rotate_deg` modifier order (28.6, 29.4), `pockets` + `cap_bevel` inset rules (29.4), `loft`/`tube` validation rules (29.5), Stage 1 validation boundary and error codes for H3 (29.6, 29.10), and `sdf` culling/default grid notes (29.7). v0.8 adds the next phases H0 to H6 after the model-file work: look defaults, orientation, recesses, edges, curves, asset controls and optional organic forms (section 29), based on the smartphone demo and three target looks. v0.7 adds model files and a standard-library geometry kernel for parametric meshes (section 28), after review comments on bevel scope, YAML quoting, topology rules, `size` on models, the cache key and limits. v0.6 adds animation clips on rigged assets, heavy-asset warnings, richer benchmark metrics and a hero-asset production guide (sections 9, 21, 24, 27). v0.5 adds, from a review of agent look-dev workflows, a greybox render mode, a layout lock, diagnostic views with a contact sheet, seeded roughness variation, an agent workflow guide and critic-loop benchmark metrics (sections 21, 22, 27). v0.4 resolves review items on track joining, sub-frame steps, color fan-out, pivots, attachment ordering, error-code triggers, startup check order, the bevel default and the camera up vector, and a last pass fixed bend pivots, the absent `features` key, the `E_PIVOT_UNSUPPORTED` wording and non-empty `parts`. v0.3 adds the status report, the versioning and Blender support policy, quality targets and the plan for the next versions (sections 19 to 27). v0.2 fixed the v0.1 contradictions: object/part hierarchy, `elevation` instead of `height`, rotate pivots in the IR, the error-code list, package layout, color space, repeat merging, presets, asset import rules, MP4 encoding and the `src` format.

## 0. Rules for the implementing agent

1. **Do not invent features, keywords, fields or defaults.** If something is not in this file, stop and ask, or add it to `OPEN_QUESTIONS.md` and continue with something else.
2. **Fail loudly.** Unknown keyword, unknown channel, missing asset, unsupported mode: raise a structured error (section 10). Never skip silently, never guess.
3. **One source of truth per rule.** Constants (side offsets, light presets, color names, easing names, camera factors) live in one data file each under `engine_core/data/`. Do not duplicate them in code.
4. **Stage 1 never imports `bpy`. Stage 2 never contains validation or layout logic.** This is a legal and architectural boundary (section 2).
5. **Every behavior in this file needs a test** (section 14). No test, no merge.
6. Prefer boring code: small functions, plain dataclasses/Pydantic models (Stage 1 only), no metaprogramming.
7. **If this file contradicts itself, or a rule cannot be implemented as written, stop and report both locations (or the problem).** Do not pick an interpretation silently.
8. **Sections marked [planned] are design only.** Implement them only when the owner starts the matching phase (section 15.1). The IR must carry a `features` list (section 20.1) so that an executor that lacks a feature fails loudly.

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
| License | MIT | GPL-3.0-or-later |

Boundary rules:
- The stages communicate **only** through files and CLI subprocess calls. Neither imports the other's code.
- Stage 2 runs inside Blender's bundled Python, which has no third-party packages. It may import the standard-library-only `engine_geometry` package (section 28.2). It reads the IR with `json` and does only light checks (`ir_version` major, known kinds and channels). The Pydantic models and JSON Schema in `engine_ir` are used by Stage 1 and by tests, **not** by Stage 2 at runtime. A test must check that Stage 2's registry of kinds and channels covers every kind and channel in the IR JSON Schema.
- Do not put Blender property paths or Blender modifier names in the IR. The IR uses this engine's vocabulary (`bend`, `location.z`). Stage 2 translates.
- Licensing questions are decided by a lawyer, not by the agent. Do not add license headers other than the ones listed here.

## 3. Repository layout

Every package uses the same layout: `packages/<pkg>/src/<pkg>/`, with its own `pyproject.toml`. Install Stage 1 and `engine_ir` with editable installs (`pip install -e packages/engine_ir packages/engine_core`). `engine_blender` is not installed into Blender; `worker.py` adds its own `src` folder, and `engine_geometry`'s once section 28 exists, to `sys.path` at start.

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
    engine_geometry/             # pure-stdlib mesh kernel (revolve, extrude, loft, tube, sdf), MIT, no bpy
    engine_three/                # Stage 2 interactive Three.js WebGL2 preview player, MIT, no bpy
    engine_core/                 # Stage 1 (no bpy), MIT
      pyproject.toml
      src/engine_core/
        cli.py                   # check | compile | preview | render | export-web | assets | frame-strip | init | migrate-ir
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
  apps/
    studio/                      # Redolt Studio (Pyodide + manifold-3d + Three.js + Open Agentic Web), MIT
    studio-caller/               # Reference cross-origin Open Agentic Web caller app, MIT
  benchmarks/model_agent_bench/  # Single-prompt parametric modeling harness, MIT
  scripts/apply_branding.py      # section 18
  docs/templates/                # docs with {{NAME}} placeholders (section 18)
  capabilities/                  # target capability matrices (blender.json, threejs.json), MIT
  examples/                      # *.yaml with expected *.ir.json (golden files), MIT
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
| Rotation | **Extrinsic** Euler with explicit `rotation_order` (default `XYZ`, meaning fixed-axis order $R_z R_y R_x$, matching Blender). Intrinsic-Euler targets (such as Three.js) reverse the 3-character order string without modifying `(rx, ry, rz)` (section 31). **No quaternions in keyframes** (they cannot express a 720° spin). Keep angle values continuous; never wrap to [-pi, pi] |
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
| `parts` | Required and **non-empty** (unless `use` is given, section 28) (at least one part; `minProperties: 1` in the config JSON Schema, otherwise `E_SCHEMA`). Map of part name to part. This guarantees that actions such as `color`, which fan out to every part, always have a target |
| `position` | Top-level objects only. A word (`center`, `left`, `right`, `front`, `back`) or `[x, y, z]` meters. Places the object **root origin** |
| `on_top_of` | Another object's name. Places this object on it (section 7) and attaches it rigidly (section 8) |
| `side` | With `on_top_of`: `left`, `right`, `front`, `back`, `center` (default `center`) |
| `controls`, `states` | See 5.5 |
| `use`, `params` | [planned, section 28] instantiate a model file |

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

**Which node is animated:** `do` entries animate the object's **root node**. State transitions animate the **part** named by each control. The one exception is the `color` action keyword, which fans out to every part (section 5.4).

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
| `color` | **absolute** | a color. **Fans out:** Stage 1 emits `material.color.r/g/b` tracks on **every part node** (`<object>.<part>`) of the object; the root has no material | `material.color.r/g/b` (on each part) |

Semantics:
- **Relative** step values are offsets from the **base value**: the channel's value at the moment the action (or repeat) starts. The base is the value held after any earlier track on that channel, or the rest value if none.
- For `repeat > 1`, the base of repeat `k+1` is the value at the end of repeat `k`. So `turn: 0` to `turn: 360` repeated twice is one continuous 720° spin.
- **Absolute** step values are the channel value itself. An absolute action with `repeat > 1` must have equal first and last values, otherwise `E_REPEAT_DISCONTINUITY`.
- `ease` on a step is the easing of the segment that **ends** at that step. The first step must not have `ease` (`E_SCHEMA`). Default `linear`.
- Easing names (`data/easings.json`): `linear`, `ease_in`, `ease_out`, `ease_in_out`, `step`. Aliases: `speed_up` = `ease_in`, `slow_down` = `ease_out`. Nothing else is valid.
- Key frames of repeat `k` (`0 <= k < repeat`) at fraction `p` of the repeat: `frame = start + round_half_up((k + p) * (end - start) / repeat)`, where `start` and `end` are the story entry's frames. Use this exact formula so boundaries never drift.
- **Sub-frame steps are an error.** After rounding, the frames of the steps inside one repeat must be strictly increasing (the shared repeat boundary is merged, see below). If two steps land on the same frame, raise `E_TIME_RANGE` with a hint naming the action, the repeat length in frames and the step count. Never collapse keys silently, because that would drop motion without telling the author. The same applies when `frame(A)` equals `frame(B)` for a story `time` of `A-B`.
- **Conflicts are checked per node and channel.** After fan-out, an action's `color` track and a `color` control on the same part that overlap in time raise `E_CONFLICT`, exactly like any other pair of tracks.
- **Boundary merge:** if the last key of repeat `k` and the first key of repeat `k+1` fall on the same frame (they must have equal values), emit **one** key. It carries the easing of repeat `k+1`'s first segment (the outgoing one). Joining two consecutive tracks on one `(node, channel)` follows the interval rules in section 10 (overlapping, touching, disjoint).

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

- `pivot` is allowed on `rotate` and on `bend`. It is an anchor name of the **part's** bounding box (section 7.1). Default `center`. Unknown anchor: `E_UNKNOWN_ANCHOR`. For `rotate`, any anchor is allowed and it becomes the node's `pivot` (section 8.1). For `bend`, only `center` and `bottom` are allowed (`bottom` from P0), and `bottom` requires `axis` `x` or `y` (a stem that runs along the part's local Z); any other combination is `E_PIVOT_UNSUPPORTED`. A bend pivot becomes `deform.bend.pivot` and the limit, **not** the node's `pivot` (section 8.2).
- A state is a map `control -> value`. Controls not listed keep their current value. Unknown control: `E_UNKNOWN_CONTROL`. Unknown state: `E_UNKNOWN_STATE`. Unknown part in a control: `E_UNKNOWN_PART`.
- A transition creates one track per control whose value changes. Rest value of every control is `0` (`1` for `scale`).

### 5.6 Scene, camera, output

- `scene.floor`: `{color: C}` or omitted (no floor). `scene.background`: a color (default `soft_blue`). `scene.light`: `morning`, `noon`, `sunset`, `studio` or `studio_soft` (default `studio`; values in `data/light_presets.json`). Unknown name: `E_UNKNOWN_PRESET`.
- `camera.view`: `front`, `back`, `left`, `right`, `top`, `three_quarter` (default `front`). `camera.shot`: `close`, `medium`, `wide` (default `medium`). `camera.fit`: `sphere` (default) or `box`, plus optional `camera.fill` (`0.2` to `0.95`) overriding shot fill for `fit: box` (section 7.4). `camera.look_at`: an object name or `[x, y, z]` (`fit: box` rejects `[x, y, z]` with `E_SCHEMA`); default is the center of all top-level objects combined. The camera is **static** in v1 (animated in P2 via presets). Framing formulas: section 7.4.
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
- **Recipe parts (section 28):** the part origin is placed at `(offset.x, offset.y, elevation)` and the geometry is used as authored, so its AABB (the IR `bounds`) is generally not centered on the origin. `elevation` is the height of the part's local `z = 0` plane.

### 7.2 Placing objects

- **Top-level object:** root `location = position`. Words: `center = (0, 0, 0)`, `left = (-1.5, 0, 0)`, `right = (1.5, 0, 0)`, `front = (0, -1.5, 0)`, `back = (0, 1.5, 0)` (constants, provisional, in `data/constants.json`). Numeric `[x, y, z]` is allowed.
- **`on_top_of: P`** (P is an object root; compute in P's frame, with P's AABB `PB` and the child's AABB `CB` in its own frame):
  `location = (PB.c.x + side.x * PB.size.x - CB.c.x, PB.c.y + side.y * PB.size.y - CB.c.y, PB.max.z - CB.min.z)`.
  `side` fractions (constants): `left = (-0.25, 0)`, `right = (0.25, 0)`, `front = (0, -0.25)`, `back = (0, 0.25)`, `center = (0, 0)`.
  The child root gets `parent = P` and `attach = {to: P, anchor: "top", mode: "rigid"}`.
- Worked check (must be a test): table top part at elevation 0.9, size `[2, 1, 0.1]` gives `PB.max.z = 1.0`. Ball with `size 0.3` has `CB.min.z = 0`. Ball root `location = (-0.5, 0, 1.0)`; the ball part center is at `z = 0.15`.
- Layout is computed once, at the rest pose. Animation never re-runs layout.
- **Ordering and cycles:** Stage 2 builds nodes in list order, parents first (section 11). Stage 1 therefore sorts `objects[]` topologically: object roots by `on_top_of`, and the parts of each object by `attach_to`, with an object's parts following its root. Independent items keep declaration order. A circular chain (`on_top_of` or `attach_to`, including a reference to itself) raises `E_ATTACH_CYCLE`.

### 7.3 Primitive mesh density (`segments`)

`segments` is one integer N. `box`: N subdivisions along each axis (default 1). `sphere`: N segments around and N / 2 rings (default 32). `cylinder`, `cone`: N radial segments and N height rows (default 32). Stage 1 raises N so that any part with a `bend` control has at least 16 vertex rows along the bend axis (section 8).

### 7.4 Camera framing (static camera)

Constants in `data/constants.json` (provisional): `lens_mm = 50`, `sensor_width_mm = 36`, `elevation_deg = 15`, `shot_factor = {close: 0.6, medium: 1.0, wide: 1.6}`, `shot_fill = {close: 0.85, medium: 0.65, wide: 0.40}`, `default_radius_m = 1.0`.
1. Target AABB = combined world AABB of the `look_at` object and every object attached to it (directly or indirectly). `T` = its center; `R` = half of its diagonal length. For an explicit `[x, y, z]`, `T` is that point and `R = default_radius_m` (`fit: box` rejects `[x, y, z]` with `E_SCHEMA`). With no `look_at`, use all top-level objects.
2. Horizontal FOV `h = 2 * atan(sensor_width / (2 * lens))`. Aspect `a = width / height`. Vertical FOV `v = 2 * atan(tan(h / 2) / a)`. `f = min(h, v)`.
3. **`fit: sphere` (default):** distance `d = shot_factor * R / sin(f / 2)`.
   **`fit: box` (v0.9, Stage 1 only):** `fill` comes from `shot_fill[shot]` or explicit `camera.fill` (`0.2..0.95`, else `E_SCHEMA`). Using unit horizontal `dir` (with `top` using `dir = (0, 0, 1)`, `up_world = +Y`, else `up_world = +Z`), forward `f_vec = -(dir * cos(el) + (0, 0, sin(el)))` (or `(0, 0, -1)` for `top`), `r = normalize(f_vec x up_world)`, `u = r x f_vec`, and corner offsets `o_i = c_i - T` projected onto `(r, u, f_vec)` as `(x_i, y_i, z_i)`:
   `d = max_i( |x_i| / (fill * tan(h / 2)) - z_i, |y_i| / (fill * tan(v / 2)) - z_i, -z_i + 0.001 )`, with `location = T - d * f_vec`.
4. Horizontal directions: front `(0, -1, 0)`, back `(0, 1, 0)`, left `(-1, 0, 0)`, right `(1, 0, 0)`, three_quarter `(0.707107, -0.707107, 0)` (front-right). For `fit: sphere`, location = `T + d * (dir * cos(el) + (0, 0, sin(el)))` with `el = elevation_deg`, or `T + (0, 0, d)` for `top` (camera up `+Y`).
5. `engine check --json` reports per camera: `fit` mode, `d`, and achieved fill per axis (`x`, `y`).
6. Check (must be a test): for the section 5 example the formula gives location `(0, -5.527647, 2.581128)` looking at `(0, 0, 1.1)`. The test computes the expected value with an **independent reference implementation written in the test itself**, and compares with tolerance `1e-3`. Never paste rounded numbers from this document into golden files; golden IR files are generated by Stage 1 (section 14).

### 7.5 Floor

`scene.floor` becomes a plane at `z = 0` of size `data/constants.json.floor_size_m` (default 50) with the given color.

## 8. Attachment, pivots and deformation

- v1 supports **rigid** attachment only. The IR carries it explicitly (section 6). Modes `vertex` and `surface` are reserved: `E_UNSUPPORTED_ATTACH_MODE`.
- If a node is rigidly attached to a part that has a `deform.bend` track, Stage 1 emits warning `W_RIGID_ON_DEFORM` (the child follows the parent's transform, not its bend).

### 8.1 Rotation pivots

A `rotate` control with `pivot: <anchor>` compiles to `pivot = [x, y, z]` on the controlled part: the anchor's position **in the part's local frame**.

Stage 2 builds the pivot like this: create an Empty `<id>.pivot`, set its parent to the part's parent, place it at `part.location + pivot` (parent frame), and parent the part to it with local location `-pivot`. Tracks on `rotation_euler.*` for that id are applied to the **pivot Empty**. This is exact: no sampled arcs.

Restrictions (in v1, guaranteed by "no rest rotation or scale"): a part with a non-null `pivot` may have only `rotation_euler.*` tracks. Any `location.*` or `scale.*` track on it is `E_PIVOT_UNSUPPORTED`. A part has **at most one pivot**: all `rotate` controls on one part must resolve to the same pivot point (different axes with the same pivot are fine), otherwise `E_PIVOT_UNSUPPORTED`. The default pivot is `center`. Stage 1 emits `pivot = null` only when the resolved pivot point equals the part origin. For primitives, whose origin is their center, that is true **only for `pivot: center`**; `left_edge`, `bottom` and every other anchor give an explicit `pivot`. Assets compare the same way against their own origin.

### 8.2 Bend

`deform.bend` fields: `axis` (`X|Y|Z`, part-local), `angle` (radians, initial value `0`), `pivot` (`[x, y, z]` in the part's local frame: the modifier's origin), `limit` (`[0, 1]`, optional fraction of the part along the axis). Stage 2 creates an Empty for the modifier origin (same technique as 8.1, but a different purpose and a different field: `deform.bend.pivot`, not the node's `pivot`).

Bend needs vertex rows along its axis. Stage 1 checks the minimum of **16 rows**:
- Primitives: Stage 1 raises `segments` (section 7.3).
- Assets: if `segments.<axis>` from the sidecar is below 16, Stage 1 adds `"pre_subdivide": {"levels": n, "mode": "SIMPLE"}` to the node, with `n` the smallest integer so that `segments * 2^n >= 16`. Mode **SIMPLE** only (Catmull-Clark would round hard edges). Maximum `n = 4`. If `segments == 0` or `n > 4`: `E_DENSITY_LOW`.
- **Modifier order on a node (decided in v0.3):** pre-subdivision (SIMPLE, along the bend axis) -> Simple Deform (BEND) -> Bevel (section 22, item 5). A golden test with bend and bevel on a box must show no pinched edge triangles.
- **Anchored bend (planned, P0):** a bend control may use `pivot: bottom` (section 5.5). Stage 1 sets `deform.bend.pivot` to the part's `bottom` anchor and `limit = [0, 1]`, so a tall stem bends from its base instead of its midpoint. Stage 1 emits `limit` only for validated axis and anchor pairs (`x` or `y` with `bottom`); Stage 2 just applies the `limit` it finds in the IR and holds no axis logic. The review of v0.4 states that Blender's Simple Deform applies limits along local Z when the bend axis is X or Y, and along local X when it is Z. This file has not verified that. P0 must include a Blender test, for axis `x` and for axis `y`, that builds a stem with `pivot: bottom` and checks that the base vertices do not move when the angle changes. If the test fails, stop and report; do not adapt the rule silently.

## 9. Asset info sidecars

File: `<asset>.assetinfo.json`, generated once by `engine_blender/tools/inspect_asset.py` inside Blender, read by Stage 1.

```json
{
  "asset_id": "car", "source": "car.glb", "sha256": "...",
  "blender_version": "x.y.z",
  "bbox": {"min": [-1, -2, 0], "max": [1, 2, 1.5]},
  "anchors": {"top": [0, 0, 1.5], "front_edge": [0, -2, 0.7]},
  "segments": {"x": 24, "y": 60, "z": 18},
  "triangles": 54210,
  "clips": [{"name": "walk", "frames": 48, "fps": 24, "root_motion": false}],
  "shape_keys": [{"name": "smile", "min": 0.0, "max": 1.0}], "bones": ["door.L"], "materials": ["paint"]
}
```

- Values are in canonical space (Z up, meters) **after import**. glTF is Y-up; Blender's importer converts it, so measure after import.
- **Import rules (identical in `inspect_asset.py` and Stage 2):** ignore every imported object that is not a mesh or an empty (cameras, lights and armatures are skipped in v1). The bounding box is the combined world-space AABB over **all** imported meshes. Stage 2 parents all imported meshes under **one root Empty** per asset part, and positions that Empty using the IR `location` (section 7.1).
- `segments.<axis>` = number of distinct vertex rows along that axis over all meshes (merge tolerance 1e-4 m).
- `triangles` = triangle count of all imported meshes after triangulation. `clips` = the animations found in the file, each with `name`, `frames`, `fps` and `root_motion` (true when the root's travel over the clip exceeds a small provisional threshold). **Both are optional**: sidecars written before v0.6 omit them and stay valid (no triangle warning, no playable clips).
- `shape_keys` accepts either objects `{"name", "min", "max"}` or legacy strings `"<name>"` (treated by Stage 1 as `min: 0.0, max: 1.0`), so sidecars written before v0.8 stay valid.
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

**Track joining (v1), by frame interval.** For two tracks A and B on the same `(node, channel)`, with A first:
- **Overlapping** (`start_B < end_A`): `E_CONFLICT`.
- **Touching** (`end_A == start_B`): if the values are equal, merge into one key that carries B's outgoing easing; if they differ, `E_CONFLICT`. Two different values on one frame would overwrite each other in Blender and trip `X_KEYFRAME_MISMATCH`.
- **Disjoint** (`end_A < start_B`): merge into one F-curve. The key at `end_A` gets easing `step`, so the value is held across the idle gap and changes at `start_B`.

**Error format** (human text, and JSON with `--json`):
```json
{"code": "E_UNKNOWN_PART", "message": "ball has no part 'wing'",
 "src": {"file": "video.yaml", "line": 14, "column": 7, "yaml_path": "story[2].object"},
 "hint": "did you mean 'body'?"}
```

Unknown top-level keys and wrong types are `E_SCHEMA`. Unknown names get their specific code below, not `E_SCHEMA`.

**Stage 1 codes (v1):** `E_SCHEMA`, `E_RESERVED_KEY`, `E_NOT_IMPLEMENTED`, `E_DUPLICATE_ID`, `E_UNKNOWN_OBJECT`, `E_UNKNOWN_PART`, `E_UNKNOWN_CONTROL`, `E_UNKNOWN_STATE`, `E_UNKNOWN_ACTION`, `E_UNKNOWN_PARAM`, `E_PARAMS`, `E_UNKNOWN_ANCHOR`, `E_UNKNOWN_PRESET`, `E_COLOR`, `E_TIME_RANGE`, `E_CONFLICT`, `E_REPEAT_DISCONTINUITY`, `E_PATH_ESCAPE`, `E_ASSET_MISSING`, `E_ASSETINFO_MISSING`, `E_ASSETINFO_STALE`, `E_DENSITY_LOW`, `E_UNSUPPORTED_ATTACH_MODE`, `E_PIVOT_UNSUPPORTED`, `E_UNSUPPORTED_BY_TARGET`, `E_IMPORT_CYCLE`, `E_ATTACH_CYCLE`, `E_LAYOUT_CHANGED`, `E_LIMIT`. Warnings start with `W_` (`W_RIGID_ON_DEFORM`, `W_HEAVY_ASSET`).

**Stage 2 codes (v1), printed as `ENGINE_ERROR`:** `X_IR_VERSION`, `X_IR_FEATURE`, `X_BLENDER_VERSION`, `X_UNKNOWN_KIND`, `X_UNKNOWN_CHANNEL`, `X_ASSET_IMPORT_FAILED`, `X_ENCODER_UNAVAILABLE`, `X_KEYFRAME_MISMATCH`, `X_BUILD_FAILED`.

**Where each Stage 1 code is raised** (every code needs one positive trigger test):

| Code | Raised when | See |
|---|---|---|
| `E_SCHEMA` | wrong type, unknown top-level key, bad name pattern, `position` together with `on_top_of`, `ease` on a first step, a **duplicate mapping key in YAML** (load with `ruamel.yaml` duplicate keys disallowed and map its error to `E_SCHEMA`) | 5 |
| `E_RESERVED_KEY` | `text`, `audio`, `advanced` or `effects` used at top level | 5 |
| `E_NOT_IMPLEMENTED` | a documented key that this build does not implement yet | 5 |
| `E_DUPLICATE_ID` | the same object, action or state name defined twice across files (the entry file and an import, or two imports) | 10 step 3 |
| `E_UNKNOWN_OBJECT` | `story`, `on_top_of` or `look_at` names an unknown object | 5.2, 5.3, 5.6 |
| `E_UNKNOWN_PART` | a control `part` or `attach_to` names an unknown part | 5.2, 5.5 |
| `E_UNKNOWN_CONTROL`, `E_UNKNOWN_STATE` | a state or story entry names an unknown control or state | 5.5 |
| `E_UNKNOWN_ACTION`, `E_UNKNOWN_PARAM`, `E_PARAMS` | unknown action, unknown `$param`, wrong argument count | 5.3, 5.4 |
| `E_UNKNOWN_ANCHOR` | an unknown anchor name in `attach_to` or `pivot` | 5.2, 5.5, 7.1 |
| `E_UNKNOWN_PRESET` | an unknown light, camera or material preset | 5.6, 22 |
| `E_COLOR` | an invalid color name or hex string | 5.2 |
| `E_TIME_RANGE` | `A-B` outside the video, `A >= B`, or two steps rounding to one frame | 5.3, 5.4 |
| `E_CONFLICT` | overlapping tracks, or touching tracks with different values | 10 |
| `E_REPEAT_DISCONTINUITY` | an absolute action with `repeat > 1` whose first and last values differ | 5.4 |
| `E_PATH_ESCAPE` | an absolute path, `..`, URL or symlink leaving the project root | 5.6, 13 |
| `E_ASSET_MISSING`, `E_ASSETINFO_MISSING`, `E_ASSETINFO_STALE` | asset file missing, sidecar missing, sidecar hash mismatch | 9 |
| `E_DENSITY_LOW` | bend needs more vertex rows than 4 subdivision levels can give | 8.2 |
| `E_UNSUPPORTED_ATTACH_MODE` | an attach mode other than `rigid` | 8 |
| `E_PIVOT_UNSUPPORTED` | a location or scale track on a pivoted part, two different pivots on one part, or a bend `pivot` other than `center` (or `bottom` on an axis other than `x` or `y`) | 5.5, 8.1, 8.2 |
| `E_UNSUPPORTED_BY_TARGET` | the scene uses a feature the chosen target lacks | 12, 20.1 |
| `E_IMPORT_CYCLE` | `import` files include each other | 10 step 3 |
| `E_ATTACH_CYCLE` | circular `on_top_of` or `attach_to` | 7.2 |
| `E_LAYOUT_CHANGED` | `engine check --lock` finds a node that was added, removed or changed since the lock was written | 27.1 |
| `E_LIMIT` | a limit in section 13 is exceeded | 13 |

Do not add codes without adding a test. CLI exit codes: `0` ok, `1` config errors, `2` internal error, `3` executor error.

## 11. Stage 2: Blender executor

Command:
```
blender --factory-startup -b -P packages/engine_blender/src/engine_blender/worker.py -- --ir scene_ir.json --mode preview|final --out DIR [--frames A-B] [--greybox]
```

Rules:
- Standard library + `bpy` only (section 2). `worker.py` adds its own `src` directory, and the `src` directory of `engine_geometry` once section 28 exists, to `sys.path`.
- **Startup checks, in this order, before anything is deleted or imported:** (1) `bpy.app.version >= (5, 0, 0)`, otherwise `X_BLENDER_VERSION` with the found and required versions; (2) read the IR with `json` (unreadable or invalid JSON is `X_BUILD_FAILED`); (3) `ir_version` major matches, otherwise `X_IR_VERSION`; (4) read `features` as `ir.get("features", [])` (an absent key means no optional features, so IR and golden files written before `features` existed, including all M0 to M7 files, pass without regeneration), and every entry must be in Stage 2's supported set, otherwise `X_IR_FEATURE` naming the first unsupported feature. Only then delete the default scene objects and import assets. There are no Blender 4.x code paths (section 20.2).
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
  img.media_type = 'VIDEO'            # Blender 5.x filters file_format by media type
  img.file_format = 'FFMPEG'
  scene.render.ffmpeg.format = 'MPEG4'
  scene.render.ffmpeg.codec = 'H264'
  ```
  For PNG frames do the reverse: `img.media_type = 'IMAGE'`, then `img.file_format = 'PNG'`. If the encoder is unavailable: `X_ENCODER_UNAVAILABLE`.
- **Output location:** `--out DIR` is the base directory (default: the project root). The file is `<DIR>/<output.path>`. Stage 2 refuses any resolved path outside `DIR`.
- Slices (`--frames`) and `png_sequence` write one PNG per frame, rendered frame by frame (`frame_set`, then a still render to an explicit path), named `<path>/frame_<IR frame, 6 digits>.png`. File names use the **IR frame number (0-based)**, not Blender's. A full render with `format: mp4` writes the MP4 directly.
- The supported range is Blender 5.0 and newer (section 20.2). Calls whose behavior differs **between 5.x releases** live in `engine_blender/compat.py` and use feature checks, never version-number comparisons. Engine identifiers are still resolved at runtime from the enum.
- Seeds: apply `seed` to Python `random` and to any Blender seed property used.
- Errors: print one line `ENGINE_ERROR {json}` with the same shape as section 10 (including the IR `src` object) and exit non-zero. Stage 1 prints it with the original YAML line.
- Stage 2 does **not** validate the config, resolve names or compute layout. If something is wrong in the IR, report it.
- `--greybox` is allowed only with `--mode preview` (section 27.2).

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

**Status:** M0 to M7 are reported complete (section 19). The next work is in section 15.1.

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

### 15.1 Next phases [planned]

The former "Milestone 8" (Three.js adapter and public release) is now phase P5. Each phase ends when its exit criteria pass in CI.

| Phase | Build | Exit criteria |
|---|---|---|
| P0 Foundation | Reconcile docs with code (section 19) and add the track-joining, sub-frame and attach-ordering tests; CI with golden IR tests and golden-image tests; Blender 5.2 and 5.3 matrix and the 5.0 version check; IR `features` list and `migrate-ir` skeleton (section 20); single-frame render `--frame N` for `preview` and `render`; `--greybox` preview mode (27.2); heavy-asset warning and the sidecar `triangles` field (24.2); modifier order and the bend + bevel golden test; anchored bend `pivot: bottom`; one reference frame per quality target committed (section 21) | CI is green on 5.2 and 5.3; the five benchmark scenes compile to committed golden IR and render a golden frame |
| P1 Look-dev | Explicit PBR material fields and presets resolved in Stage 1; color management; sky and HDRI; glare; bevel and smooth shading (section 22); seeded roughness variation; layout lock, diagnostic views and contact sheet (27.1, 27.3) | The four quality targets render in EEVEE and Cycles and pass the acceptance rule in section 21 |
| P2 Cinematography (IR 0.2) | Camera as an IR node, camera tracks, `look_at` target, presets, depth of field, multi-camera cuts (section 23) | Existing benchmark scenes get animated cameras; a 0.1 IR migrates to 0.2 and renders identically |
| P3 Asset ergonomics | `.glb` height normalization with rest-scale rules, dynamic attachment, automatic sidecar generation, animation clips on rigged assets (section 24) | A third-party `.glb` at any authoring scale frames correctly and animates without pivot drift; a rigged `.glb` plays two clips in sequence |
| P4 Content | Text and titles, audio, optional effects (section 25) | A scene with a 3D title and a soundtrack renders to MP4 |
| P5 Release | Three.js preview adapter with a capabilities file, agent benchmark, `llms.txt` and tool definitions, license and name locked, `ir_version` 1.0.0 (sections 26, 27) | Benchmark results are reproducible and published; a fresh clone renders an MP4 within the documented time |

### 15.2 Geometry phases [planned]

The model-file phases G0 to G3 (section 28.14) are reported complete. The next phases H0 to H6 are in section 29.12.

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
- [ ] Stage 2 refuses Blender older than 5.0; no 4.x code paths exist; 5.x-specific calls live in `compat.py`.
- [ ] Stage 1 emits the smallest `ir_version` and a `features` list that matches what the scene uses; Stage 2 rejects unknown features (`X_IR_FEATURE`).
- [ ] Modifier order is subdivision -> bend -> bevel everywhere.
- [ ] Presets and constants are resolved in Stage 1; the IR carries explicit values only.
- [ ] No two keys share a frame in one F-curve; sub-frame steps raise `E_TIME_RANGE` and are never collapsed.
- [ ] `objects[]` is sorted parents-first; circular attachment raises `E_ATTACH_CYCLE`.
- [ ] Stage 2 startup order: Blender version, JSON, `ir_version`, `features`, then scene cleanup.
- [ ] The layout lock covers structure only (no materials, lights, camera, tracks unless `--lock-tracks`); greybox never changes the IR; diagnostic views reuse the same seed and constants.
- [ ] Randomness (roughness noise) is seeded from explicit IR fields, never from time or process state.
- [ ] Sidecar fields added after the first version (`triangles`, `clips`) are optional; old sidecars stay valid.
- [ ] Stage 1 computes all clip timing (frames, repeats, cuts); Stage 2 only places strips.
- [ ] `engine_geometry` imports only the standard library (add a CI grep for `bpy` and third-party imports).
- [ ] Every expression with an operator, space, comma or function call is quoted in YAML; the kernel never sees an expression.
- [ ] Every kernel result is closed, manifold and outward-facing; caps from section 28.7 are checked before building.
- [ ] Recipe parts get no node-level `bevel` or `smooth`; the geometry cache key excludes the Blender version.
- [ ] Every new behavior has a test and every new error code has a negative test.

## 17. Open questions (agent must not decide these)

Create `OPEN_QUESTIONS.md` with these and leave them open: project name; license of Stage 1 and `engine_ir`; plugin manifest format; audio; additional targets and their adapters; surface/armature attachment; light transitions over time; camera animation; text objects; repeated parts; hosted rendering. Also open (v0.3): the default view transform for scenes that do not set one (existing golden images use the current look); golden-image thresholds; how text layout gets its bounding box (section 25); the Three.js parity subset; license and name timing. Closed in v0.7: kernel license MIT, fixed fillet sampling, booleans deferred, model resolution order (section 28.15). Open in v0.7: the exact Blender call for custom split normals, the cross-platform float tolerance, the starter library contents. Closed in v0.3: the supported Blender range (section 20.2), the four quality targets (section 21) and the phase order (camera before text). Also the **provisional constants** the owner will review: position words, `side` fractions, camera framing constants, named colors (`data/colors.json`), light presets (`data/light_presets.json`), quality presets, default roughness/metallic, floor size, the greybox gray and light setup, roughness-variation defaults, the `three_quarter` direction, the layout lock scope, the heavy-asset triangle thresholds, the root-motion threshold.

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

## 19. Implementation status (reported, December 2026)

Source: the owner's status report. This file does not re-verify it. An agent that touches these areas must check the code and tests first and, if they differ from the text here, report the difference instead of editing code to match this file.

| Area | Reported state |
|---|---|
| Milestones | M0 to M7 reported complete, and P0 to P5 and G0 to G3 reported complete by the owner (December 2026); the next phases are H0 to H6 (section 29) |
| CLI | `engine check`, `engine preview` (EEVEE), `engine render` (Cycles) with `--out` and `--frames` |
| Geometry and layout | Primitives and multi-part objects via `elevation`; explicit coordinates, stage words, `on_top_of` + `side` |
| Assets | `.glb` import with `.assetinfo.json` sidecars (bbox, anchors, SHA-256 staleness check) and the path sandbox |
| Timeline | Actions with `$params`, repeats, easings; state transitions; **tracks on the same (object, channel) that do not overlap are merged into one F-curve, with `step` holds across idle gaps**; `E_CONFLICT` for overlaps and `E_LIMIT` for size |
| Controls | `rotate` with pivots `center`, `bottom`, `left_edge`; `bend` through Simple Deform |
| Benchmarks | `stage_test`, `rocket_launch`, `glb_test`, `pbr_showcase`, `zen_courtyard` |

Known differences from sections 5 to 10 to reconcile in P0:
- Track joining: **resolved in v0.4** by interval (overlapping, touching, disjoint; section 10). P0 must verify that the code matches it and add one test per case.
- Rotation pivots beyond `center` and `left_edge` (for example `bottom`) must be listed in section 7.1 only if the code supports them; verify.

Known limitations (each is assigned to a phase): all materials share fixed values (`metallic 0.0`, `roughness 0.5`) and edges are sharp (P1); the camera is static (P2); `.glb` authoring scale is not normalized and bend cannot anchor at the base (P0, P3); only the Blender executor exists (P5).

## 20. Versioning and Blender support [planned policy, applies from P0]

### 20.1 IR versioning and `features`

- `ir_version` is semver. While the major version is 0: new optional fields and features bump the **minor** version; fixes that do not change the schema bump the patch. Changing the meaning of anything in section 4 is **not allowed** before 1.0.0.
- The IR gets an optional top-level `"features": []`, a list of names such as `camera_nodes`, `camera_cuts`, `dof`, `material_pbr`, `material_noise`, `sky_nishita`, `sky_hdri`, `post_glare`, `color_management`, `shading_bevel`, `rest_scale`, `clips`, `mesh_recipe`, `camera_clip`, `material_pbr2`, `decal`, `shape_keys`, `boolean`, `light_area`, `text`, `audio`. Stage 1 lists exactly the features the scene uses and writes the **lowest** `ir_version` that covers them, so a scene that uses no new feature still compiles to a `0.1.0` IR. **Stage 1 omits the `features` key when the list is empty**, and Stage 2 treats an absent key as `[]`; this keeps existing golden IR files byte-identical.
- Stage 2 has a list of supported features. If the IR names a feature it does not support, it fails with `X_IR_FEATURE` (never ignore it). It also fails with `X_IR_VERSION` when the major version differs.
- `engine migrate-ir <file>` upgrades an old IR. Migration functions live in `engine_ir` (no `bpy`). The first one converts a `0.1` static `camera` block into a `0.2` camera node, its target and one cut at frame 0.
- `capabilities/<target>.json` lists the supported features per target; Stage 1 checks `features` against it (`E_UNSUPPORTED_BY_TARGET`).

### 20.2 Blender support (owner decision)

- **Minimum: Blender 5.0.** CI runs the executor tests on **5.2 LTS and 5.3**. A nightly job on the newest alpha may fail without blocking merges. The worker checks `bpy.app.version >= (5, 0, 0)` at startup (`X_BLENDER_VERSION`).
- No 4.x code paths and no dual backends. Reason: Blender 5.0 changed the exact subsystems this roadmap touches: `scene.node_tree` was replaced by `scene.compositing_node_group`, the Composite node by a Group Output with interface sockets, compositor options moved onto input sockets, legacy Actions by slotted Actions (use channelbags), and the EEVEE engine identifier changed again. The executor is written against 5.x only.
- Differences **between 5.x releases** (for example 5.2 and 5.3) are handled in `engine_blender/compat.py`, the only module allowed to branch on feature checks. Each branch needs a test on both versions.

## 21. Quality targets and verification [planned, P0 and P1]

The look-dev bar is four concrete targets: tactile studio, industrial design and architectural realism, not organic character VFX. The values below are targets for the provisional presets in `data/material_presets.json`.

| # | Target | Benchmark scene | Must show |
|---|---|---|---|
| 1 | Dark-stage product hero | `pbr_showcase` | Brushed metal and matte polymer on a dark plinth, micro-beveled edge highlights from soft rim lights, grounded contact shadows, shallow depth of field (about f/2.8) |
| 2 | Architectural and water diorama | `zen_courtyard` | Reflective water (roughness 0.03), rough matte stone (roughness 0.88), warm emissive lanterns with a subtle glare, Nishita golden-hour sky, AgX |
| 3 | Precision mechanical assembly | `rocket_launch` (or a watch movement) | Metallic parts (metallic 0.92, roughness 0.25), glass enclosures (transmission 1.0, ior 1.45), crisp self-shadowing across moving joints |
| 4 | 3D diagram and title composition | a new `titles` scene (P4) | Matte paper, anodized metal, extruded 3D type, soft sky and area bounce light, no clipped highlights |

- Store **one reference frame per target** in `docs/quality_targets/` (supplied by the owner).
- **Acceptance rule:** for each target, the EEVEE preview and the Cycles final of the same frame match in framing, exposure, shadow direction and material silhouette. Framing is identical by construction (same camera data). Exposure is compared by mean luminance with a provisional tolerance. Shadow direction and silhouette are a written review checklist until the owner approves an automatic metric.
- **Test layers added in P0:** golden-image tests (CPU rendering, fixed seed, low samples, a single frame via `--frame N`, perceptual threshold provisional); the Blender version matrix (20.2); the benchmark scenes compile to committed golden IR. Golden images are small PNGs generated by a documented command and reviewed by a human.
- **Single-frame render (P0):** `engine preview --frame N` and `engine render --frame N` write one PNG named by the 0-based IR frame (section 11 naming). They are shortcuts: the CLI passes `--frames N-N` (inclusive range) to Stage 2, so single-frame golden tests and multi-frame slices share one execution path.
- **Agent benchmark (P5):** a fixed set of 5 scenes. For each, an LLM generates (a) raw `bpy` and (b) this engine's YAML from the same description. Record first-run pass rate, total tokens, repair turns and render time. Also record the model name and effort setting, the cost in dollars and the wall-clock time of every run, and repeat each run at least 3 times and report medians (a single run per model is an anecdote). For the same scenes also run the blind critic loop of section 27.4 and record rounds to acceptance and cost per accepted scene. The harness lives in `benchmarks/agent_vs_bpy/`, records model names, prompts and seeds, and is reproducible. No claim goes into the README or `llms.txt` before it is measured.

## 22. Look-dev [planned, P1, IR 0.2]

All values the executor needs are explicit in the IR. Preset names are resolved by Stage 1.

1. **Material.** `material` gains optional fields: `emission: {color: [r,g,b], strength}`, `transmission` (0..1), `ior`. Existing `color`, `roughness`, `metallic` stay. Feature: `material_pbr`.
   **Roughness variation (feature `material_noise`):** optional `roughness_variation: {amount, scale, seed}`. The effective roughness is `clamp(roughness + amount * (n - 0.5), 0, 1)`, where `n` in [0, 1] is a noise value. `scale` is the noise frequency per meter. `seed` is an integer. All three are explicit in the IR; Stage 1 derives a default `seed` from the global seed and the node id with a fixed algorithm (first 4 bytes of `sha256("<seed>:<node id>")`), so output is deterministic. Stage 2 builds Noise Texture (object coordinates, the seed as the W input) -> Map Range -> Roughness. The default `amount` is 0 (off), so existing scenes do not change. Preview and final must both render it (parity check, section 21).
2. **Presets** (config key `material: <preset>` on a part, resolved from `data/material_presets.json`): `water`, `brushed_metal`, `glass`, `matte_stone`, `glow`. Provisional values from section 21: water roughness 0.03 and transmission with ior 1.33; brushed_metal metallic 0.92 and roughness 0.25; glass transmission 1.0 and ior 1.45; matte_stone roughness 0.88 with `roughness_variation` amount 0.2; glow emission strength set by the owner. A part may override any single field after naming a preset. Unknown preset: `E_UNKNOWN_PRESET`.
3. **Color management.** `output.color_management: {"view_transform": "AgX", "look": "None", "exposure": 0.0}`. Feature: `color_management`. The default for scenes that do not set it is an open question (section 17), because it changes every existing image.
4. **Environment.** `environment.sky` is one of `{"type": "color", "color"}` (current behavior), `{"type": "nishita", "sun_elevation_rad", "sun_rotation_rad", "air", "dust"}` (feature `sky_nishita`) or `{"type": "hdri", "asset_id", "rotation_rad", "strength"}` (feature `sky_hdri`; the asset is listed in `assets`, `.hdr` or `.exr`, inside the sandbox).
5. **Shading and bevel.** A node may carry `shading: {"smooth": bool, "bevel": {"width_m", "segments", "angle_limit_rad", "clamp_overlap": true} | null}` (feature `shading_bevel`). Defaults for new scenes: smooth on sphere, cylinder and cone; bevel on box with `width_m = min(0.008, 0.1 * min(size))` and `clamp_overlap: true`, so small mechanical parts keep their shape. Part keys `smooth` and `bevel` override; `bevel: none` turns it off. Parts built from a model recipe take neither `bevel` nor `smooth` (section 28.6). Modifier order is fixed by section 8.2 (subdivision, bend, bevel).
6. **Post.** `post.glare: {"type", "threshold", "strength", "size"}` (feature `post_glare`). The executor builds it with the 5.x compositor API (`compositing_node_group`, Group Output, sockets). The IR type names are abstract (`fog_glow`, `bloom`); Stage 2 maps them to what exists.
7. **Parity.** Preview (EEVEE) and final (Cycles) must stay close for the four targets; any setting that exists in only one engine is listed in `capabilities/blender.json` with a note.
8. **Area lights and `studio_soft` (v0.9, feature `light_area`).** `lights[]` entries may specify `type: "AREA"` with optional `location: [x, y, z]`, `size_m > 0` (width/diameter in meters), optional `size_y_m > 0`, and `shape: "SQUARE" | "RECTANGLE" | "DISK" | "ELLIPSE"`. Preset `studio_soft` (in `data/light_presets.json`) provides a large soft key light, an opposite ~30% energy fill light, and a back/rim light so back and side silhouettes remain readable; `studio` stays unchanged.

## 23. Cinematography [planned, P2, IR 0.2]

Camera becomes a **node**, so the existing track machinery applies and nothing is special-cased.

- **IR:** `objects` may contain `{"id": "main", "geometry": {"kind": "camera", "lens_mm", "sensor_width_mm", "dof": {"focus_on": <id>, "fstop"} | null}, "track_to": "<id>.target" | null, ...}`. If `track_to` is set, Stage 1 also emits a `group` node `<id>.target`; Stage 2 constrains the camera to it. Features: `camera_nodes`, `dof`.
- **Channels:** `location.x|y|z` on the camera and on its target, and `camera.lens_mm` on the camera. Animating `look_at` means animating the target's location.
- **Up vector and poles:** world up is +Z. A camera with `track_to` uses a Track To constraint (track axis -Z, up axis Y) and must stay within **85 degrees** of elevation above or below its target, otherwise the view flips. Stage 1 samples the path of every animated or preset camera and raises `E_CAMERA_POLE` (a new code, added to section 10 when P2 starts) if it passes 85 degrees. `orbit` and `crane_up` clamp to 85 degrees. The static `top` view is emitted with `track_to: null` and an explicit `rotation_euler` that looks straight down with up = +Y, and it cannot carry tracks that leave the top view.
- **Cuts:** `cuts: [{"frame", "camera"}]`, mapped by Stage 2 to timeline markers bound to cameras. Feature: `camera_cuts`. Frames are integer IR frames and strictly increasing; the first cut is at the first frame.
- **Config:** `cameras:` is a map of named cameras. The existing `camera:` key stays as shorthand for a single camera named `main`. `story` entries may target a camera: `{camera: main, do: dolly_in(2), time: 0-3s}`. Cut events: `{cut: main, at: 4s}`.
- **Presets** compile to ordinary tracks in Stage 1 using the framing formulas of section 7.4: `dolly_in(amount)`, `orbit(degrees)`, `crane_up(meters)`, `rack_zoom(lens_to)`. Stage 2 never knows a preset name.
- **Depth of field:** `dof: {focus_on: <object> | <object>.<part> | <object>.<part>.<anchor>, fstop: <number>}` on a camera. Unknown object/part/anchor: `E_UNKNOWN_OBJECT`, `E_UNKNOWN_PART`, `E_UNKNOWN_ANCHOR`. Object-level targets focus on `<object>`; part-level targets focus on `<object>.<part>`; anchor-level targets emit a rigid helper `group` node `<object>.<part>.focus.<anchor>` parented to `<object>.<part>` at the anchor offset and set `dof.focus_on` to that node.
- **Migration:** a `0.1` IR with a static `camera` block becomes camera `main`, its target and a cut at frame 0, and must render identically.

## 24. Asset ergonomics [planned, P0 quick win and P3]

- **Anchored bend (P0):** section 8.2.
- **Height normalization (P3, IR 0.2):** an `asset` part may set `normalize: {height: <meters>}`. Stage 1 computes a uniform factor `s = height / (bbox.max.z - bbox.min.z)` from the sidecar and emits it as the part's rest `transform.scale` (feature `rest_scale`). Rules, in this order: (1) Stage 1 applies `s` **before** computing the part's AABB, anchors, pivots, `elevation` placement and every child anchor; (2) pivots and anchors in the IR are in the scaled frame; (3) `scale`, `scale_by` and `scale_to` values stay **channel values**, and Stage 1 multiplies them by the rest scale, so Stage 2 needs no new rule. The "no rest scale" convention in section 4 is relaxed only for uniform rest scale on asset parts created this way.
- **Dynamic attachment (P3):** an object may attach to a part of another object that is animated. The IR already expresses this with `parent` and `attach` (section 6); the new work is the config syntax `attach_to: <object>.<part>.<anchor>` at object level, a test that the child follows rotations and moves of the parent, and the existing warning for bending parents.
- **Automatic sidecars (P3):** `engine assets add <file>` runs `inspect_asset.py` in Blender and writes the sidecar next to the asset.

### 24.1 Animation clips [planned, P3, IR 0.2, feature `clips`]

- **Source.** Clips come from the asset: `.glb` animations imported by Blender. `inspect_asset.py` lists them in the sidecar (`clips`, section 9).
- **Config.** A story entry `{object, part?, play: <clip>, time: A-B, loop: false, speed: 1.0}`. `part` is needed only when the object has several asset parts. A part without an asset is `E_SCHEMA`; an unknown clip name is `E_UNKNOWN_CLIP`.
- **Timing (Stage 1 does all the math).** One pass lasts `L = round_half_up(frames / fps * video.fps / speed)` frames. Without `loop` the clip plays once from `frame(A)`. If `L` is longer than `frame(B) - frame(A)`, it is cut at `B` (warning `W_CLIP_CUT`); if shorter, the last pose is held until `B`. With `loop: true` it repeats until `B` and the last repeat is cut at `B`.
- **IR.** A top-level `clips` list: `{"id", "src", "target": "<asset node id>", "clip": "<name>", "start_frame", "duration_frames", "repeat", "end_frame"}`. Stage 2 does no timing math: it places one strip of `duration_frames` at `start_frame`, repeated `repeat` times, and stops evaluating at `end_frame`.
- **Poses.** Before the first clip on a node the asset is in its rest pose; after a clip ends, its last pose is held until the next clip on that node. Stage 2 chooses the mechanism (for example NLA strips with hold-forward extrapolation).
- **Conflicts.** Two clips on one node whose frame ranges overlap raise `E_CONFLICT`. Crossfades are reserved.
- **Root motion.** If a clip has `root_motion: true`, Stage 1 emits `W_ROOT_MOTION`, because combining it with a `move` action on the same object moves the character twice. Layout and camera framing use the **rest-pose** bounding box and ignore clip motion.
- **Stage 2.** Imports the asset's actions through the Blender 5 slotted-action API. A clip name missing from the imported file is `X_CLIP_NOT_FOUND`. A Blender test must check that a known pose at a known frame matches the clip.
- The codes `E_UNKNOWN_CLIP` and `X_CLIP_NOT_FOUND` and the warnings `W_CLIP_CUT` and `W_ROOT_MOTION` are added to section 10 when P3 starts, each with a test.

### 24.2 Heavy asset warnings [planned, P0]

- Stage 1 warns with `W_HEAVY_ASSET` when one asset exceeds `triangle_warn_asset` triangles, or when the sum over all asset parts exceeds `triangle_warn_scene`. Provisional constants in `data/constants.json`: 150000 and 1000000. A `pre_subdivide` multiplies an asset's count by `4 ** levels` before the check. Primitives are not counted. Recipe parts are counted from their exact triangle count (section 28.9). A missing `triangles` field gives no warning.
- It is a warning only, never an error. `engine check --json` includes the totals.
- Purpose: render time grows with triangle count, and generated hero assets can be much heavier than hand-modeled ones.

## 25. Content [planned, P4]

- **Text (IR 0.2, feature `text`):** `geometry: {"kind": "text", "text", "font_asset": <id> | null, "size_m", "extrude_m", "align"}`. Layout needs the text's bounding box, which depends on font metrics. Open decision (section 17): either (a) text is placed only by explicit anchors and never by its own bbox, or (b) a Stage 2 `measure` mode writes a `*.textinfo.json` that Stage 1 reads, like asset sidecars.
- **Audio (IR 0.2, feature `audio`):** fill the reserved `audio` list: `{"asset_id", "start_frame", "volume"}`. Stage 2 mixes it into the MP4 with Blender's sequencer and built-in encoder. No external `ffmpeg`.
- **Effects (later):** particles, smoke and fluids need baking and break frame slicing (section 14). Out of scope until a design is added to this file.
- **Characters (optional module, not core):** playing clips on a rigged asset is core (section 24.1). Generating humans or animals is a separate optional package so the core stays small.

## 26. Other targets [planned, P5]

- **Three.js preview adapter:** a TypeScript package that reads `scene_ir.json` and renders in the browser with no GPU server. Coordinate conversion from the canonical frame (Z up, right-handed) to Three.js (Y up, right-handed): `(x, y, z) -> (x, z, -y)` (implemented via a `worldRoot` group with `rotation.x = -Math.PI / 2`; see section 31 for the full T0-T2 specification).
- Each target has `capabilities/<target>.json`. Features the adapter lacks (for example `bend`, which has no Simple Deform equivalent) produce `E_UNSUPPORTED_BY_TARGET` or an explicit warning mode, never silent differences. The first parity subset is: primitives, assets, transforms, keyframes, pivots, static or animated camera, basic lights and materials.
- Unity and Unreal adapters only after the Three.js adapter shows the IR is neutral.

## 27. Developer experience and release [planned, P0 and P5]

- **P0:** `--frame N` (a shortcut for `--frames N-N`); `--json` error output everywhere (so an agent can repair its own file); `engine check` finishes without opening Blender.
- **P5:** `engine init` (starter project); a frame-strip command (several frames of one view in one image); render resume (skip frames that already exist) and an optional denoise setting in `output.final`; `llms.txt` containing the schema, the vocabulary and examples; tool definitions for MCP-style agents; license, name and trademark decided (section 18); examples gallery that uses the benchmark scenes.

### 27.1 Layout lock [planned, P1]

- `engine check --write-lock layout.lock.json` writes a lock from the compiled IR. `engine check --lock layout.lock.json` compiles and compares. Neither opens Blender.
- The lock covers **static structure only**. For every node in `objects[]`: `id`, `parent`, `attach`, `pivot`, `geometry` (kind, shape, size, segments, asset id) and `transform`. It excludes materials, lights, camera, environment, post, output and tracks, so look-dev edits never trip it. `--lock-tracks` adds tracks (ids, channels, keys).
- Format: `{"lock_version": 1, "ir_version": "...", "nodes": {"<id>": {...}}, "digest": "<sha256 of the nodes JSON with sorted keys>"}`. Node values are the IR values (already rounded to 6 decimals).
- On any difference: `E_LAYOUT_CHANGED`, listing added, removed and changed nodes with the changed fields, exit code 1; `--json` gives the same data.
- Purpose: an agent that iterates on lighting and materials cannot move approved geometry without noticing. Tests: changing a part's `size` fails and names the node; changing a color passes.

### 27.2 Greybox preview [planned, P0]

- `engine preview --greybox` (also with `--frame N`) compiles normally and passes `--greybox` to Stage 2. **The IR is not changed.**
- In greybox mode Stage 2 replaces every material with one neutral gray (roughness 0.8, metallic 0), ignores the IR lights, sky, post-processing and color management, and uses one fixed neutral light setup defined in `engine_blender/greybox.py`. Geometry, modifiers (pre-subdivision, bend, bevel), transforms, tracks and camera stay exactly as in the IR.
- Greybox is preview-only; `render --greybox` is an error.
- Purpose: check proportions, placement and sightlines before any look-dev. Test: a golden image, and a check that silhouettes match the normal preview of the same frame.

### 27.3 Diagnostic views and contact sheet [planned, P1]

- `engine preview --views front,back,left,right,top,three_quarter --frame N`. These six are the default set; any subset of the `camera.view` presets (section 5.6) is allowed.
- For each view the CLI compiles a variant of the **same config** with only `camera.view` replaced (same `shot`, `look_at`, seed and constants) and renders that frame. Output: `<out>/views/<view>/frame_<6-digit IR frame>.png`. (With `studio_soft`, multi-view renders expose back/side silhouettes without harsh one-sided shadows.)
- `--contact-sheet` joins the images into one PNG in the requested order, with the view name under each. The CLI does this (Stage 1 side) with Pillow as an optional dependency (`engine_core[sheet]`); Stage 2 never composites images.
- After P2, the variants use temporary camera nodes; the command and output paths stay the same.
- Purpose: a fixed, repeatable set of angles that an external critic can compare round after round. Tests: the same config and seed give identical view images on one machine; the sheet contains every requested view in order.

### 27.4 Agent workflow guide, for `llms.txt` [planned, P5]

This is advice for agents, not engine rules.
1. **Brief first.** Fix the subject, scale, time of day, light sources, camera and the number of critic rounds before writing YAML.
2. **Greybox.** Primitives and placement only. Check with `--greybox`, then write the layout lock.
3. **Detail pass.** Add parts and small details. Run `engine check --lock` after every edit.
4. **Look-dev in this order:** lighting and sky, then materials (presets, then overrides, then roughness variation), then emissive parts and atmosphere, then post-processing and color management.
5. **Critic rounds.** Render `--views` with a contact sheet. Give **only the images** (no YAML, no edit history) to a separate, stateless critic. Fix at most the top one or two physical flaws per round. Stop at the round limit from the brief or when the critic finds nothing it can point to.

### 27.5 Hero asset production guide, `docs/hero_assets.md` [planned, P5]

How to make the `.glb` assets this engine consumes. This work happens **outside** the engine. It is advice, not engine rules.
1. **Builder agent** builds the model in headless Blender from a concept sheet and renders it from the **same camera angle** as the concept, without judging its own work.
2. A **separate reviewer** scores each component out of 10 and lists the top issues (the post that inspired this used a list of 8). The builder fixes them; repeat until approved.
3. **Freeze the geometry.** Texturing then adds layers on top: base fills, wear, grime, rust, decals.
4. **Retopology** to a triangle budget that fits section 24.2, then rigging and animation clips.
5. Export `.glb`, run `engine assets add`, and use the asset by name.

Check the license of every tool and clip library used (for example Mixamo or a motion-capture tool) before bundling any of the output in the examples gallery.

## 28. Model files and the geometry kernel [planned, phases G0 to G3]

Model files let authors describe hard-surface and mechanical shapes with a few typed parameters. The engine does the geometry math. A model is a separate YAML file that a scene imports and instantiates.

### 28.1 Goals and limits

- **Goal:** closed, manifold, predictable meshes from short parameter lists, so an agent writes numbers and never vertices. It complements `.glb` import for hero assets.
- **In v1:** `rounded_box`, `cylinder`, `cone`, `revolve`, `extrude` (with holes), then `mirror` and `array` (section 28.6).
- **Not in v1:** boolean operations (not in the kernel; a future boolean would be a separate Stage 2 operation behind its own feature flag), sweeps and lofts, general 3D edge bevels (see 28.6), UV unwrapping (use object-space or triplanar procedural materials), detection of 3D intersections between different parts, organic and nature generators (terrain, trees). Those may become more operation or generator kinds inside this framework later.

### 28.2 Packages and where code runs

- New package `packages/engine_geometry/src/engine_geometry/`: **standard library only, no `bpy`, MIT license** (owner's choice, section 28.15). Modules: one per operation, `triangulate.py`, `bounds.py`, `estimate.py`, `verify.py`.
- **Stage 1** uses it for exact bounds, exact triangle counts and `engine check --verify-geometry`. **Stage 2** uses it to build meshes. Stage 2 stays standard-library-only: `worker.py` adds the package's `src` folder to `sys.path`, as it does for its own.
- The expression evaluator (28.4) lives in `engine_core`. Stage 2 receives explicit numbers only.

### 28.3 Model file format

File name `<name>.model.yaml`. Top-level keys: `model` (name, `^[a-z][a-z0-9_]*$`), `model_version` (semver), `params`, `anchors`, `parts`, and optional `crease_deg` (a number from 0 to 180, default 30; a part may override it with its own `crease_deg`, for example a smooth curved body with a crisp faceted cap). `controls` and `states` inside a model are reserved (`E_RESERVED_KEY`); they stay in the scene.

```yaml
model: bottle
model_version: 1.0.0
params:
  height: {type: number, default: 0.24, min: 0.05, max: 1.0}
  radius: {type: number, default: 0.035, min: 0.01, max: 0.2}
  neck:   {type: number, default: 0.35, min: 0.2, max: 0.9}    # neck radius as a fraction of the body radius
  glass:  {type: color, default: "#9fd3c7"}
anchors:
  mouth: [0, 0, $height]
parts:
  body:
    op: revolve
    profile:                       # [radius, z] pairs from bottom to top; first and last point on the axis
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
  cap:
    op: cylinder
    radius: "$neck * $radius * 1.1"
    height: 0.02
    segments: 32
    elevation: $height
    material: {color: "#2b2b2b", roughness: 0.4}
```

- **Param types:** `number`, `integer`, `bool`, `color`, `enum` (with `values`). Every param needs a `default`. `min` and `max` apply to numbers and integers. Unknown or invalid params: `E_MODEL_PARAM`.
- **Part placement.** The part origin is placed at `(offset.x, offset.y, elevation)` in the model's frame, with `elevation` and `offset` as in section 5.2. `rounded_box`, `cylinder` and `cone` are centered in x and y with their bottom at the part's `z = 0`. A `revolve` turns around the part's Z axis and uses the profile `z` values as written; **every profile `z` must be `>= 0`** (`E_PROFILE`), so shapes grow upward from the origin plane and `elevation` stays meaningful. An `extrude` uses its profile `x` and `y` **as written** (it is not re-centered, so an off-center profile stays off-center before a `mirror` or radial `array`) and runs from `z = 0` to `z = depth`. For a recipe part, `elevation` is the height of the part's local `z = 0` plane, which is its bottom face unless a revolve profile starts above 0.
- **Materials** use the section 22 fields (a preset name, or a mapping with `color`, `roughness`, `metallic`, `emission`, `transmission`, `ior`).
- **Anchors** are named points in the model's frame (`^[a-z][a-z0-9_]*$`). They are valid wherever an anchor name is accepted (`attach_to`, `pivot`, 7.1); an unknown name is `E_UNKNOWN_ANCHOR`. The standard bounding-box anchors of section 7.1 always exist.
- **No nested imports in v1:** a model file may not import other models (`E_NOT_IMPLEMENTED`).

### 28.4 Expressions

- A numeric field may be a number, a bare `$param`, or an expression string using numbers, `$params`, `+ - * / **`, parentheses, unary minus, the constant `pi` and the functions `abs`, `min`, `max`, `sqrt`, `sin`, `cos`, `radians`, `clamp(x, lo, hi)` and `lerp(a, b, t)`.
- Limits: 256 characters, nesting depth 16. A division by zero, a non-finite result, an unknown name or function, or a limit breach is `E_EXPR`.
- Evaluation is a hand-written parser. **Never `eval`.**
- **Non-numeric fields.** A bare `$param` also substitutes into `color`, `bool` and `enum` fields (for example `color: $glass`), provided the param's type matches the field; a mismatch is `E_MODEL_PARAM`. Expressions produce numbers only, so these fields accept a literal or a bare `$param`. An `integer` field (`segments`, `count`, `fillet_segments`) rejects an expression result that is not a whole number (`E_EXPR`).
- **Quoting rule (YAML):** quote every expression that contains an operator, a space, a comma, `#`, `:` or a function call, for example `"$neck * $radius"`. Unquoted forms are allowed only for plain numbers and a bare `$param`. Plain scalars that start with `*`, `&`, `[` or `{` are not strings in YAML, and `- $x` is a list item, so the rule exists to prevent parse errors. This rule also goes into the `llms.txt` guide (27.4).

### 28.5 Using a model in a scene

```yaml
import: [models/bottle.model.yaml]
objects:
  hero: {use: bottle, params: {height: 0.3}, on_top_of: table}
```

- `use` and `params` are object keys. A `use` object expands into the model's parts (`hero.body`, `hero.cap`). Controls and states in the scene may name them.
- Allowed together with `use`: `position`, `on_top_of`, `side`, `controls`, `states`, and extra `parts` (their names must not collide with model part names: `E_DUPLICATE_ID`).
- **Not allowed on a `use` object: `size` and `scale`.** Dimensions come from `params` only (`E_SCHEMA`).
- **Resolution of a model name:** `builtin:<name>` resolves only from the built-in library (`engine_core/builtin_models/`). Any other name resolves from imported files first, then from `project_root/models/<name>.model.yaml`. The first match wins. All paths stay inside the project root (`E_PATH_ESCAPE`). Not found: `E_MODEL_NOT_FOUND`.

### 28.6 Operations (v1)

Each part has one base `op`, then optional baked transforms (`orient`, then `rotate_deg`, added in H1), then optional `mirror`, then optional `array`. This order is fixed: `op -> orient -> rotate_deg -> mirror -> array`. Every kernel op result is **one or more closed manifold shells with outward normals**: an `array`, or a `mirror` without `merge`, makes several disjoint shells, and each one must be closed.

| op | Arguments | Notes |
|---|---|---|
| `rounded_box` | `size [x,y,z]`, `radius`, `fillet_segments` | `radius` rounds all edges and corners; `0 <= radius <= min(size) / 2`; `radius 0` gives a sharp box |
| `cylinder` | `radius`, `height`, `segments`, optional `cap_bevel {width, segments}` | `cap_bevel` adds a beveled ring at both end caps; `width <= min(radius, height) / 2` |
| `cone` | `radius`, optional `top_radius` (default 0), `height`, `segments`, optional `cap_bevel` | `cap_bevel` applies to flat caps only |
| `revolve` | `profile [[r, z], ...]`, `segments`, optional `fillet`, `fillet_segments` | full 360 degrees only; first and last point must lie on the axis (`r = 0`); every `z >= 0` |
| `extrude` | `profile [[x, y], ...]`, optional `holes [[...], ...]`, `depth`, optional `fillet`, `fillet_segments` | outer polygon with optional holes; no booleans needed; `x` and `y` are used as written |

**Bevel scope (decided).** v1 has no general 3D edge bevel. Rounding comes from `radius` on `rounded_box`, `fillet` on 2D profiles, and `cap_bevel` on cylinders and cones. `cap_bevel` on `extrude` is deferred, because offsetting a concave outline is not reliable (convex outlines get it in phase H1, section 29.4). Blender's own Bevel modifier (section 22) is **not** applied to recipe parts: a part built from a model rejects node-level `bevel` and `smooth` keys (`E_SCHEMA`).

**Topology rules**
- **Fillets** replace a corner with an arc of exactly `fillet_segments` segments (default 6, range 1 to 16). The radius is limited to half the shorter adjacent segment; a larger request is `E_PROFILE` with the allowed maximum in the hint. Corners on the revolve axis are never filleted.
- **`revolve`:** every profile point needs `r >= 0` and `z >= 0` (negative is `E_PROFILE`). A point with `r == 0` becomes a **single pole vertex** with a triangle fan, never degenerate quads. Reject consecutive duplicate points, fewer than 3 points, and self-intersecting profile segments (`E_PROFILE`).
- **`extrude`:** Stage 1 normalizes winding (outer counterclockwise, holes clockwise). Each hole must lie strictly inside the outer polygon, and holes must not overlap or touch each other (`E_PROFILE`). Caps are triangulated deterministically: bridge each hole to the outer ring (holes processed by maximum x descending, ties by index), then ear clipping.
- **`mirror`** `{axis: x|y|z, merge: true}`: mirrors across the plane through the part's origin. Triangle winding is **flipped on the mirrored copy** so normals stay outward. With `merge: true`, vertices within `1e-6` of the plane are snapped onto it and welded, so the result stays manifold.
- **`array`** `{count, offset [dx,dy,dz], rotate_deg [rx,ry,rz]}`: copy `i` is moved by `i * offset` and rotated by `i * rotate_deg` about the part's origin (order XYZ). A gear's teeth use `offset [0,0,0]` and `rotate_deg [0,0,360/count]`.
- **Normals:** the kernel outputs a normal per face corner. Faces meeting at an angle below `crease_deg` (default 30; a model-level key that a part may override with its own `crease_deg`) share smooth normals; harder edges stay sharp.

### 28.7 Limits (provisional, `data/constants.json` -> `model_limits`)

`segments` 3 to 128; `fillet_segments` 1 to 16; `array.count` at most 256; profile points at most 256; holes at most 64, each with at most 256 points; parts per model at most 64; model file at most 256 KB; unique triangles per recipe at most 500000. A breach is `E_LIMIT`, and it is checked before any mesh is built, so a request like `array: {count: 10000}` cannot stall `--verify-geometry`.

### 28.8 IR: `mesh_recipe`

Each model part becomes an IR node. Its geometry is explicit numbers; no expressions and no model names are needed to build it.

```json
{"kind": "mesh_recipe", "model": "bottle", "model_version": "1.0.0", "part": "body",
 "op": "revolve", "args": {"profile": [[0, 0], [0.035, 0]], "segments": 48, "fillet": 0.004, "fillet_segments": 6, "crease_deg": 30},
 "modifiers": {"mirror": null, "array": null},
 "kernel_version": "0.1.0", "recipe_hash": "sha256:...",
 "bounds": {"min": [-0.035, -0.035, 0.0], "max": [0.035, 0.035, 0.3]},
 "triangles": 5184}
```

- Feature name: `mesh_recipe` (section 20.1). An executor that lacks it fails with `X_IR_FEATURE`.
- **Custom anchors** (28.3) live on the object's **root `group` node** as an optional field `"anchors": {"mouth": [0, 0, 0.3]}`, in the object frame. Part nodes do not repeat them. An `attach.anchor` or a `pivot` may name one: the lookup tries the target's bounding-box anchors (7.1) first, then the object's custom anchors. The `profile` in the snippet above is abbreviated for display.
- `recipe_hash` = SHA-256 of the canonical JSON of `{op, args, modifiers, kernel_version}` (sorted keys, floats rounded to 6 decimals).
- Stage 2 calls the kernel, then `mesh.from_pydata(vertices, [], faces)`, then sets the kernel's normals as custom split normals through Blender's API (the exact call is confirmed by a test on 5.2 and 5.3). Nodes with equal `recipe_hash` share one mesh datablock. A kernel failure is `X_MESH_FAILED`.

### 28.9 Bounds and triangle budgets

- Bounds are **exact** for every v1 operation, except that an array with rotation gets the conservative box of the rotated copies. Stage 1 gets them from the 2D profile work and closed-form formulas, without building a mesh.
- Triangle counts are **exact closed forms** (segments are fixed, so the counts are deterministic). A test must show that each formula equals the count of the built mesh. Quads count as 2 triangles.
- Recipe triangles feed the `W_HEAVY_ASSET` check (24.2) and the `E_LIMIT` check above.

### 28.10 Determinism and cache

- The same recipe and kernel version give the same mesh on one machine. Coordinates are rounded to 7 decimals before hashing and storing. Cross-platform CI compares counts exactly and positions within `1e-6`.
- **Cache key: `(recipe_hash, kernel_version)`.** The kernel's output (vertices, faces, normals) does not depend on the Blender version, so `blender_version` is **not** part of the key.
- Cache files live in `.engine_cache/meshes/<hash>.json.gz`, written and read with the standard library, and carry a content digest. A missing or corrupt entry is rebuilt. The cache is only an optimization; results never depend on it.

### 28.11 Errors (added to section 10 when G0 starts, each with a trigger test)

Stage 1: `E_MODEL_NOT_FOUND`, `E_MODEL_PARAM`, `E_EXPR`, `E_UNKNOWN_OP`, `E_PROFILE`, `E_GEOMETRY` (raised by `--verify-geometry`: open edge, degenerate face, inverted shell); limits use `E_LIMIT`. Stage 2: `X_MESH_FAILED`.

### 28.12 Tests and acceptance

1. Model validation: params, ranges, expressions (including every quoting mistake in 28.4), unknown ops, limits.
2. Kernel topology on every operation: closed, manifold, positive signed volume (checked per connected shell, because an array makes several), no degenerate faces, pole welding, hole windings, mirror welding.
3. Exact triangle counts and bounds equal the built mesh.
4. Deterministic mesh hash; cache hit and corrupt-entry rebuild.
5. Blender tests: the built mesh matches the kernel output, custom normals are applied, equal recipes share one mesh.
6. Close-up reference renders of three starter models, EEVEE and Cycles: a **bottle** (revolve), a **device body** (rounded box and extrude with holes) and a **gear** (extrude and array), checked against quality targets 1 and 3.
7. An agent test: a language model writes model files from descriptions; record the pass rate and the repair turns (section 21).

### 28.13 Starter library

`builtin:bottle`, `builtin:device_body`, `builtin:gear`, `builtin:pedestal`, each with documented params. The `llms.txt` guide (27.4) gets a models chapter: the quoting rule, the allowed functions, the limits and two worked examples.

### 28.14 Phases

These start after P5. **Gate (owner decision):** start G0 only if the showcase scenes and the first users show a gap that primitives and imported assets cannot fill.

| Phase | Build | Exit criteria |
|---|---|---|
| G0 | `engine_geometry` skeleton, expression evaluator, model schema and resolution, `mesh_recipe` IR kind, `rounded_box`, `cylinder`, `cone`, exact bounds and counts, executor build with normals | A model using those operations compiles, renders in both modes, and its counts and bounds equal the verify step |
| G1 | `revolve`, `extrude` with holes, fillets, `--verify-geometry` | Bottle and device body pass the topology tests |
| G2 | `mirror`, `array`, custom anchors, the built-in library, the cache | Gear and the starter models pass; hash tests are stable |
| G3 | Budgets and warnings, the `llms.txt` models chapter, close-up reference renders, the agent test | Reference renders approved; the agent pass rate is recorded |

### 28.15 Decisions recorded (owner)

Kernel license: **MIT** (independent of the still-open license question for `engine_core` and `engine_ir`). Curve sampling: **fixed** segments per fillet (default 6, range 1 to 16), no adaptive sampling. Booleans: **deferred**, not in the kernel. Model resolution: relative imports, then `project_root/models/`, with `builtin:` for the built-in library. Cache key: recipe hash and kernel version only.

## 29. Next phases H0 to H6: curved forms, recesses, materials and asset controls [planned]

Source: the smartphone demo (section 28 in use), and three target looks supplied by the owner: a low-poly owl with a potted plant, a stylized hard-surface robot, and a realistic parametric human. G0 to G3 (section 28) are reported complete.

### 29.1 Goals and limits

- **Goal:** make the kernel and materials good enough for **hard-surface products and stylized characters** from YAML, and make **imported realistic assets** controllable from YAML. Do not build realistic people or animals in the kernel.
- **Rules that stay:** the kernel stays standard-library only; the IR carries explicit numbers; every operation is deterministic, bounded and testable; Stage 2 adds no validation logic; new IR features go behind `features` flags.
- **Gate (owner decision):** start each phase only after the previous one's exit criteria pass, and re-check the order against the gap table (29.2) before H3 and H4.

### 29.2 Gap analysis of the three targets

| Target | Needs | Supported today | Missing | Phase |
|---|---|---|---|---|
| Owl and plant | faceted low-poly look | `crease_deg: 0`, low `segments` | | |
| | front-facing eyes and beak, tilted leaves | | `orient`, `rotate_deg` | H1 |
| | tapered leaves and pot shapes | | extrude taper, then `loft` | H1, H2 |
| | curved branches | | `tube` | H2 |
| | soft organic body (optional) | revolve with few segments | `sdf` | H4 |
| | clay surface | | bump and roughness noise | H0 |
| Robot | sideways joints, visor, headphones | | `orient` | H1 |
| | panel recesses and the visor well | | blind `pockets` | H1 |
| | edge highlights on armor and feet | | `cap_bevel` | H1 |
| | wear, scratches, decals | | bump noise, `decal` | H0 |
| | articulated limbs and hands | boxes, arrays, rotate controls | | |
| Phone, version 2 | ports that face the right way, real recesses | dark boxes | `orient`, `pockets` | H1 |
| | screen UI, labels | | `decal` | H0 |
| | brushed metal, glass | basic PBR | anisotropy, clearcoat | H0 |
| | good default lighting | | look defaults | H0 |
| Realistic human | body, face, skin | `.glb` import | shape-key controls, skin materials | H3 |

### 29.3 H0: look quality and infrastructure (IR 0.2 features)

1. **Look defaults.** The `studio` light preset gets a key, a fill and a rim light plus a soft environment. Updating `studio` intentionally shifts existing `light: studio` golden images; H0 regenerates and commits those golden frames after human review. Acceptance: the phone demo with default parameters passes the mean-luminance check of section 21 on quality target 1.
2. **Camera clip planes.** The camera gains optional `clip_start_m` and `clip_end_m` (feature `camera_clip`). Stage 1 sets `clip_start = max(0.0005, 0.01 * d)` and `clip_end = max(100, 20 * d)`, where `d` is the framing distance of 7.4 (provisional constants). An absent field keeps today's behavior. Reason: Blender's default near clip is 0.1 m, which is as large as a phone.
3. **Sub-pixel warning.** Stage 1 warns `W_SUBPIXEL_FEATURE` when a part's every dimension is smaller than one pixel at the framing distance (pixel footprint = `2 * d * tan(h / 2) / width_px`). It is informational.
4. **More material fields** (feature `material_pbr2`): `anisotropy`, `anisotropy_rotation`, `clearcoat`, `clearcoat_roughness`, `sheen`, `subsurface`, and `bump: {strength, scale, seed}` (seeded procedural noise, as `roughness_variation` in section 22). Presets added (provisional values): `brushed_titanium`, `anodized_aluminum`, `rubber`, `clay`, `painted_metal`.
5. **Decals** (feature `decal`): image assets (`.png`, `.jpg`) join the `assets` table (path in the sandbox, SHA-256, maximum 4096 by 4096). Stage 1 reads PNG/JPEG dimensions from file headers using the standard library only (no Pillow requirement); missing files raise `E_ASSET_MISSING` and oversized images raise `E_LIMIT`. A model part may be `op: decal` with `image`, `size [w, h]`, optional `facing: +z|-z|+x|-x|+y|-y` (default `+z`; superseded or combined cleanly with `orient` in H1), optional `emission_strength`, `roughness`. Unlike kernel ops, `op: decal` compiles to its own IR geometry kind `{"kind": "decal", "asset_id", "size", "facing", "emission_strength", "roughness"}` (not `mesh_recipe`) and is exempt from `--verify-geometry` manifold checks. Stage 2 builds a plane with an image texture and alpha, placed at the part's local `z = 0`, oriented along `facing`, and lifted `0.00005` m along `facing` to avoid z-fighting; failure is `X_DECAL_FAILED`. Decals are for screen UI, labels and panel lines; no UV unwrapping is needed.

### 29.4 H1: orientation, recesses and edges

1. **`orient`** (exact, no floating-point error): `orient: +x|-x|+y|-y|+z|-z` points the part's local +z axis along that direction. Optional `roll_deg: 0|90|180|270` rotates about the part's local z **first**. The mappings are axis permutations with sign changes, all proper rotations (determinant +1):
   `+z`: (x, y, z) -> (x, y, z); `-z`: (x, -y, -z); `+x`: (z, y, -x); `-x`: (-z, y, x); `+y`: (x, z, -y); `-y`: (x, -z, y).
   Winding is preserved. The kernel applies it to the vertices, so **the IR still has no rest rotation** and bounds stay exact. The placement point `(offset.x, offset.y, elevation)` stays the part's origin; "bottom at `z = 0`" now means the local `z = 0` plane. An invalid value is `E_ORIENT`.
2. **`rotate_deg [rx, ry, rz]`** (baked, any angle, order XYZ about the part origin, applied after `orient`). The kernel rotates the vertices; the IR stays free of rest rotation. Bounds are conservative.
3. **Blind `pockets`** on `extrude`: `pockets: [{profile, depth, fillet, fillet_segments, side}]` (`side: top|bottom`, default `top`). A pocket is a recess with side walls and a floor, built directly (no boolean). Each pocket profile must lie strictly inside the outer outline (or strictly inside the **inset** outer polygon when `cap_bevel` is used), must not overlap holes or other pockets on the same side, and must satisfy `depth < extrude_depth - 0.0001` m (`E_POCKET`). Opposite-side pockets (`top` and `bottom`) may overlap in XY only if `depth_top + depth_bottom < extrude_depth - 0.0001` m (`E_POCKET`). With `orient` this covers recessed ports, vents and panel wells on any face.
4. **`cap_bevel` on `extrude`**, **convex outlines only** (every interior angle at most 180 degrees, checked after fillets; otherwise `E_PROFILE`): `cap_bevel: {width, segments}` rounds the outer edge of both caps by offsetting each edge inward. `width` must be at most half the depth and at most half the inradius, and any holes or pockets must lie strictly inside the inset cap polygon (`E_PROFILE` / `E_POCKET`). Pockets and holes are not beveled. This lifts the deferral in 28.6 for convex shapes.
5. **Taper:** `extrude` accepts `scale_end: s | [sx, sy]`, scaling the far cap about the profile centroid. Not allowed together with `holes` or `pockets` in H1 (`E_PROFILE`).

### 29.5 H2: curves

1. **`tube`**: a round tube along a path, for branches, cables, handles and pipes. Arguments: `path` (list of 3D points, 2 to 64), `radius` (`> 0`) or `radii` (all `> 0`, `len(radii) == len(path)`), `segments` (3 to 64), `path_segments` (1 to 32; Catmull-Rom samples per path span, fixed), `cap: flat|round` (round uses 4 fixed rings). Frames use rotation-minimizing transport computed with a fixed algorithm, so the result is deterministic. Rejected with `E_PATH`: fewer than 2 points, repeated consecutive points, non-positive radius, `len(radii) != len(path)`, or a radius larger than the local bend radius evaluated on the discrete sampled polyline.
2. **`loft`**: sections `[{z, profile}, ...]` (2 to 32 sections). Section `z` values must be strictly increasing with `z[0] >= 0`. All profiles must have the **same number of points and the same winding**; matching points are joined. Per-section `fillet` is not supported in H2 (`E_SCHEMA`). Optional `twist_deg`. Caps use the triangulation of 28.6. Any section mismatch or invalid `z` order is `E_PROFILE`. Use it for leaves, wings, shells and tapered bodies.

### 29.6 H3: asset controls (imported realistic assets)

- The sidecar lists `shape_keys: [{name, min, max}]` (section 9, optional field).
- Scene key `shape: {smile: 0.6}` sets static values on an asset part; a control of type `shape` (value is the absolute key value) and a new IR channel `shape_key.<name>` allow animation. Feature: `shape_keys`. **Stage 1 validates** key names (`E_UNKNOWN_SHAPE_KEY`) and `min`/`max` ranges (`E_SHAPE_KEY_RANGE`) against the sidecar. Stage 2 applies the IR values directly and raises `X_SHAPE_KEY_NOT_FOUND` only if the imported `.glb` lacks a key listed in the IR.
- `material_override` on an asset part maps a sidecar material slot name to a preset or explicit material fields (a way to recolor imported assets). Stage 1 validates slot names against the sidecar's `materials` list (`E_UNKNOWN_MATERIAL_SLOT`); Stage 2 raises `X_MATERIAL_SLOT_NOT_FOUND` if the imported file disagrees.
- Skin, cloth and hair look-dev uses the H0 material fields (`subsurface`, `sheen`). The engine does **not** generate humans or animals; the workflow is described in 27.5.
- Later, if needed: playback of baked caches (Alembic or USD) for cloth and hair simulated elsewhere.

### 29.7 H4: stylized organic forms with `sdf` (optional)

`sdf`: a list of shapes (`sphere`, `ellipsoid`, `capsule`, `rounded_box`, each with position and baked rotation) combined with smooth union radius `blend`, optionally smooth subtraction shapes, meshed on a fixed grid with a deterministic algorithm (marching tetrahedra). Limits: grid at most 96 per axis, shapes at most 64, 500000 triangles. A low grid with `crease_deg: 0` gives the faceted look of the owl. It cannot make features smaller than a grid cell (use pockets for those). Build only if the owl-type forms cannot be made well enough with `revolve`, `loft` and `tube`.
Default grid resolution is 32 per axis (cap 96); implementations must cull grid cells against per-shape AABBs (expanded by `blend`) so pure-Python builds stay within the H6 timing budget.

### 29.8 H5: boolean difference (gated)

Only if pockets and `orient` prove insufficient. A Stage 2 operation `cut: {from: <part>, with: [<parts>]}` using Blender's exact solver, behind the feature flag `boolean`. Cutter parts are not rendered. It is **not** in the pure kernel. Its cache key includes the Blender version; verification checks bounds, a volume decrease and manifoldness with tolerance, not vertex hashes. Failure is `X_BOOLEAN_FAILED`.

### 29.9 H6: showcase and hardening

Three reference builds, each in YAML only: the phone version 2, the robot, the owl with the plant. Then the agent test of 28.12 extended to these models, a timing budget for the pure-Python kernel (provisional: each model builds in under 5 seconds on a laptop, with the cache warm for repeats), and the `llms.txt` chapters for the new operations.

### 29.10 IR, limits and error codes

- **Features** added to 20.1: `camera_clip`, `material_pbr2`, `decal`, `shape_keys`, `boolean`. New model operations (`tube`, `loft`, `sdf`) need a kernel version bump and a `mesh_recipe` kernel-version check.
- **Limits** (provisional, `model_limits`): tube path points 64; loft sections 32; sdf grid 96 and 64 shapes; pockets per extrude 64; decals per model 16; image 4096 by 4096.
- **Codes**, each added to section 10 with a trigger test when its phase starts.
  - Stage 1: `E_ORIENT`, `E_POCKET`, `E_PATH`, `E_SDF`, `E_UNKNOWN_SHAPE_KEY`, `E_SHAPE_KEY_RANGE`, `E_UNKNOWN_MATERIAL_SLOT`; warnings `W_SUBPIXEL_FEATURE`.
  - Stage 2: `X_BOOLEAN_FAILED`, `X_DECAL_FAILED`, `X_SHAPE_KEY_NOT_FOUND`, `X_MATERIAL_SLOT_NOT_FOUND`.

### 29.11 Tests and acceptance per phase

- **H0:** luminance check on the demo; a camera-clip test on a 0.15 m object at 0.3 m; material field tests in EEVEE and Cycles; a decal render with transparency.
- **H1:** `orient` maps all six directions and four rolls exactly (vertex-level); pockets keep shells closed and manifold; `cap_bevel` rejects a concave outline; a golden test with `cap_bevel` and `fillet` on a rounded rectangle.
- **H2:** tube and loft produce closed manifold shells; deterministic hashes; error tests for each rejection.
- **H3:** shape-key values reach Blender; animation of a key; override of a material slot.
- **H4:** grid limits; determinism; a faceted-owl reference render.
- **H5:** boolean verification by volume and manifold check on both supported Blender versions.
- **H6:** reference renders reviewed by the owner against the target images; timing budget; agent pass rate.

### 29.12 Phases

| Phase | Build | Exit criteria |
|---|---|---|
| H0 | Look defaults, camera clip planes, sub-pixel warning, material fields, decals | The phone demo looks right with defaults; decal and new material tests pass in both render modes |
| H1 | `orient`, `rotate_deg`, pockets, convex `cap_bevel`, extrude taper | Phone version 2 has oriented ports, real recesses and beveled edges; all six orientations pass exactly |
| H2 | `tube`, `loft` | The plant's branches and leaves build from YAML; shells are closed and deterministic |
| H3 | Shape keys, material overrides on assets | A sidecar-listed key is set and animated from the scene file |
| H4 | `sdf` (optional) | The owl body builds within the timing budget |
| H5 | Boolean difference (gated) | Only built if the owner confirms pockets and `orient` are not enough |
| H6 | Reference builds, agent test, timing, `llms.txt` | Owner approves the three reference renders |

### 29.13 Risks and decisions for the owner

- **Risks:** pure-Python kernel speed on dense meshes (the cache and the limits are the defenses); too many operations (add only what a reference build needs); sdf and booleans are the most speculative; some looks come from lighting and texture, not geometry.
- **Decisions needed before H0:** the default view transform and the new `studio` light values; whether the timing budget is acceptable; whether `sdf` stays optional.

Example of the new syntax (illustrative; not implemented until its phase):

```yaml
parts:
  visor:
    op: extrude
    profile: [[-0.018, -0.008], [0.018, -0.008], [0.018, 0.008], [-0.018, 0.008]]
    depth: 0.004
    fillet: 0.006
    cap_bevel: {width: 0.0008, segments: 3}
    orient: -y                      # the part's z axis points toward -y (the front of the robot)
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

## 30. Next phase (v0.9): box framing, anchor DoF, and `studio_soft` [implemented]

Addresses three showcase quality gaps without changing any existing defaults or golden files:
1. **Box camera framing (`camera.fit: sphere | box`, default `sphere`; optional `camera.fill` in `[0.2, 0.95]`):** Projects all 8 corners of the `look_at` target box onto the camera `(right, up, forward)` basis (using `constants.json` -> `camera.shot_fill`) so wide/flat plinth scenes fill the frame cleanly (section 7.4). Stage 1 only; no IR change; `engine check --json` reports `fit`, `d`, and achieved fill per axis.
2. **Part and anchor DoF focus (`dof.focus_on`):** Extends focus targets to `<object>.<part>` (IR `focus_on = <object>.<part>`) and `<object>.<part>.<anchor>` (rigid `group` node `<object>.<part>.focus.<anchor>` attached to `<object>.<part>`, following animated parents). Stage 2 unchanged except focusing on that node (section 23).
3. **`studio_soft` area light preset (feature `light_area`):** Adds optional `location`, `size_m`, `size_y_m`, `shape` on `LightIR` behind `light_area` (with `capabilities/blender.json` entry) and Stage 2 `AREA` light support. `studio_soft` uses a large soft key, ~30% opposite fill, and rim/back light; existing `studio` preset and goldens stay unchanged (section 22).
4. **Documentation (`llms.txt` / `docs/templates/llms_models.md`):** Documents `fit: box`, `fill`, part/anchor `focus_on`, `studio_soft`, and close-up guidance (`fit: box` + eye `focus_on`).

## 31. Interactive web preview target (`engine_three` / `export-web`) [implemented, phases T0 to T2]

### 31.1 Scope, non-goals, and bundle budget

- **Interactive preview, not a second Cycles renderer:** `engine_three` (`packages/engine_three/`) is a real-time WebGL interactive preview player for inspecting layout, geometry, framing, camera cuts, and animation in any browser without a Blender or GPU server. It never promises Cycles-identical path-traced caustics, raytraced soft shadows, subsurface scattering, procedural shader nodes (`material_noise`, `bump`), or compositor glare; instead it renders PBR approximations (`MeshStandardMaterial` / `MeshPhysicalMaterial`, shadow maps, and tone-mapping matching `color_management`, e.g., `THREE.AgXToneMapping` when `view_transform == "AgX"`).
- **Hard boundary & brand neutrality (sections 2, 18.1):** `engine_three` is a pure Stage 2 consumer that reads only compiled `scene_ir.json`, exported `.emsh` binary meshes, and sandboxed `.glb` assets; it never parses YAML or runs Stage 1 layout/validation logic. All internal identifiers (`engine_three`, `capabilities/threejs.json`, `EMSH` binary magic) remain brand-neutral.
- **Bundle size budget:** Keep the **`< 30 KB` gzipped** size budget scoped strictly to the `engine_three` player runtime code (IR loader, `EMSH` decoder, transform/easing evaluator, camera/cut controller, playback UI). Track total gzipped bundle size including tree-shaken `three` (and optional addons such as `OrbitControls` / `GLTFLoader`) separately in CI rather than squeezing `three` into the 30 KB player budget.

### 31.2 Target capabilities (`capabilities/threejs.json`)

- Stage 1 validates scenes targeted at the web preview against `capabilities/threejs.json` (section 12). Any unsupported geometry kind, shape, channel, deform type, or IR feature raises `E_UNSUPPORTED_BY_TARGET` by default (never silent skips).
- Explicit preview-approximation mode (`engine export-web --approx`): degrades unsupported look/post-only features (`dof`, `material_noise`, `material_pbr2`, `post_glare`, `sky_nishita`) into loud `W_PREVIEW_APPROXIMATION` warnings while continuing to reject structural/geometry mismatches (`bend`, `boolean`, `text`, `decal`, `.blend`) with `E_UNSUPPORTED_BY_TARGET`.
- Initial T0/T1 capability subset:
  - `geometry_kinds`: `group`, `primitive`, `mesh_recipe`, `asset` (`.glb`/`.gltf`), `camera`.
  - `primitive_shapes`: `box`, `sphere`, `cylinder`, `cone`.
  - `channels`: `location.x|y|z`, `rotation_euler.x|y|z`, `scale.x|y|z`, `material.color.r|g|b`, `camera.lens_mm`, plus `shape_key.*` on `.glb` morph targets.
  - `deform_types`: `[]` (`bend` is unsupported and fails loudly with `E_UNSUPPORTED_BY_TARGET`).
  - `attach_modes`: `["rigid"]`.
  - `features`: `material_pbr`, `camera_nodes`, `camera_cuts`, `camera_clip`, `light_area`, `mesh_recipe`, `color_management`, `rest_scale`, `shading_bevel` (smooth flag honored; bevel chamfer omitted in WebGL preview), `shape_keys`. Features not yet supported (such as `boolean`, `sky_nishita`, `post_glare`, `material_noise`, `material_pbr2`) are omitted from `capabilities/threejs.json` until implemented.

### 31.3 Coordinate frame, `worldRoot`, and extrinsic Euler mapping

- **Canonical Z-up to Three.js Y-up (`worldRoot`):** Mount the entire canonical scene graph under a single root group `worldRoot = new THREE.Group()` with `worldRoot.rotation.set(-Math.PI / 2, 0, 0, "XYZ")`. This rigid rotation maps canonical `(x, y, z)` to Three.js world `(x, z, -y)` (`+X -> +X`, `+Y -> -Z`, `-Y -> +Z`, `+Z -> +Y`).
- **No per-node coordinate swizzle:** All IR object nodes, `<id>.pivot` wrapper groups (matching section 8.1 / `build_pivot_empties`), meshes, and lights live inside `worldRoot` in canonical Z-up coordinates (`location`, `scale`, and `(rx, ry, rz)` angle values are used verbatim). Note: if `.glb` assets are loaded in T1 via `GLTFLoader` (which produces Y-up geometry), wrap the loaded glTF root in an inner group with `rotation.x = +Math.PI / 2` so it matches Blender's Z-up asset orientation inside `worldRoot`.
- **Extrinsic-to-intrinsic Euler conversion:** Canonical `rotation_order` (section 4) is **extrinsic**: order `ABC` applies $R_C(\theta_C) R_B(\theta_B) R_A(\theta_A)$. `THREE.Euler(rx, ry, rz, order)` is **intrinsic**, so order `CBA` produces the identical matrix $R_C(\theta_C) R_B(\theta_B) R_A(\theta_A)$. Reversing the 3-character order string maps all 6 `RotationOrder` values without changing `(rx, ry, rz)`:
  - `"XYZ"` -> `"ZYX"`
  - `"XZY"` -> `"YZX"`
  - `"YXZ"` -> `"ZXY"`
  - `"YZX"` -> `"XZY"`
  - `"ZXY"` -> `"YXZ"`
  - `"ZYX"` -> `"XYZ"`

### 31.4 Camera `lookAt()` world-space up-vector and FoV

- **`camera.lookAt()` runs in Three.js world space (Y-up), not `worldRoot`'s local Z-up space:** Because `THREE.Object3D.lookAt()` interprets `camera.up` in world space and aims local `-Z` at the world-space target position:
  - **`track_to` cameras (and non-`top` static cameras):** Must keep `camera.up.set(0, 1, 0)` (world `+Y`, which equals canonical `+Z`), **not** `(0, 0, 1)`. Resolve `targetWorldPos` via `targetObj.getWorldPosition(v)` (or `worldRoot.localToWorld(targetCanonical.clone())`) before calling `camera.lookAt(targetWorldPos)`.
  - **Static `top` camera (`view: top`):** In canonical Z-up space, `top` looks along `(0, 0, -1)` with canonical up `(0, 1, 0)`. Under `worldRoot.rotation.x = -Math.PI / 2`, canonical `(0, 1, 0)` maps to Three.js world `(0, 0, -1)`. Therefore a static `top` camera must set `camera.up.set(0, 0, -1)` before `camera.lookAt(targetWorldPos)` (keeping `(0, 1, 0)` would be collinear with the `-Y` view vector and cause gimbal degeneracy).
- **Vertical FoV conversion:** Three.js `PerspectiveCamera.fov` takes vertical FoV in degrees, while IR provides `lens_mm` and `sensor_width_mm` (horizontal sensor fit matching `layout.py`):
  `v_fov_deg = 2 * atan(sensor_width_mm / (2 * lens_mm * aspect)) * (180 / pi)`, where `aspect = width / height`.

### 31.5 Exact keyframe easing parity (`QUAD` / `LINEAR` / `CONSTANT`)

- `engine_blender` (`tracks.py` -> `EASING_TO_BLENDER`) maps the 5 canonical IR easings to Blender's built-in interpolation and easing modes (**not** cubic Bézier handles):
  - `"linear"` -> `("LINEAR", "AUTO")`
  - `"step"` -> `("CONSTANT", "AUTO")`
  - `"ease_in"` -> `("QUAD", "EASE_IN")`
  - `"ease_out"` -> `("QUAD", "EASE_OUT")`
  - `"ease_in_out"` -> `("QUAD", "EASE_IN_OUT")`
- For a key segment `[f_0, f_1]` with `keys[i].easing` governing the segment starting at `keys[i]` (section 6) and normalized time $t = (f - f_0) / (f_1 - f_0) \in [0, 1]$, `engine_three` evaluates $v(f) = v_0 + (v_1 - v_0) \cdot p(t)$ with:
  - `linear`: $p(t) = t$
  - `step`: $p(t) = 0$ for $t < 1$ (holds $v_0$ until $f_1$, snapping to $v_1$ at $f = f_1$)
  - `ease_in`: $p(t) = t^2$
  - `ease_out`: $p(t) = t(2 - t) = 1 - (1 - t)^2$
  - `ease_in_out`: $p(t) = 2t^2$ for $t < 0.5$, else $1 - 2(1 - t)^2$
- Before the first keyframe (`f <= f_first`) and after the last keyframe (`f >= f_last`), track values hold constant at the boundary key value.

### 31.6 Versioned binary mesh export (`EMSH` v1) and corner-normal splitting

- **Why binary export with vertex splitting is required:** `engine_geometry` produces `MeshData(vertices, faces, corner_normals)` with `len(corner_normals) == 3 * len(faces)`. Faceted models with `crease_deg: 0` (such as `potted_plant` and `lowpoly_owl`) assign distinct normals per face corner at shared vertex indices. Standard single-normal indexed buffers would smooth away those creases.
- **Deterministic triangulation and vertex splitting in Stage 1:** Before writing `.emsh`, the `engine export-web` exporter builds/loads cached `MeshData` from `engine_geometry`, ensures deterministic triangle ordering (preserving canonical `faces`; any polygonal inputs triangulated deterministically), and splits vertices wherever `(vertex_index, corner_normal)` diverges (matching `clean_vec3(..., decimals=7)` precision). Smooth regions keep shared vertex indices; hard creases split cleanly so faceted normals stay razor-sharp.
- **Binary format `EMSH` v1 (little-endian, 4-byte aligned, brand-neutral magic per section 18.1):**
  - Header (16 bytes): `magic[4] = "EMSH"` (`0x45 0x4D 0x53 0x48`), `uint32 version = 1`, `uint32 vertex_count` ($V$), `uint32 index_count` ($3T$).
  - Body: `positions` (`float32[3 * V]`, canonical Z-up meters), `normals` (`float32[3 * V]`, canonical Z-up unit normals), `indices` (`uint32[3 * T]`, CCW outward triangle indices).
- **Deduplication:** `.emsh` files are named and cached by `recipe_hash` (e.g., `meshes/<recipe_hash>.emsh`), so repeated `mesh_recipe` instances share one binary buffer.

### 31.7 Phased rollout (T0 -> T1 -> T2)

- **T0: `engine export-web`, capabilities, binary mesh export, & parity tests**
  - Add `capabilities/threejs.json` and `engine export-web <config.yaml> [--out DIR]` in `engine_core` emitting a static web bundle (`index.html`, `scene_ir.json`, `meshes/<recipe_hash>.emsh`, and `engine_three` player assets).
  - Implement `engine_three` static scene assembly: `worldRoot`, extrinsic-to-intrinsic Euler conversion, `EMSH` v1 decoder, primitive builders (`box`, `sphere`, `cylinder`, `cone`), PBR materials, `SUN`/`AREA` lights, floor/background, `AgXToneMapping`, and camera `lookAt` up-vectors + FoV.
  - **Required T0 parity tests (verified against Blender / `engine_blender`):**
    1. Multi-axis rotated object transform parity across all 6 canonical `RotationOrder` values (`XYZ`, `XZY`, `YXZ`, `YZX`, `ZXY`, `ZYX`).
    2. Camera `lookAt()` & up-vector parity for both a `track_to` camera and a static `top` camera (plus `fov` check).
    3. Easing parity sampling Blender F-curves at intermediate points (`25%`, `50%`, `75%`) across all 5 easings (`linear`, `step`, `ease_in`, `ease_out`, `ease_in_out`).
    4. `EMSH` v1 round-trip & `crease_deg: 0` vertex-splitting check verifying hard-edge corner normals are preserved.
- **T1: Timeline playback, cuts, pivots, & interactive controls**
  - Frame-accurate scrub bar, play/pause/loop over `[frame_start, frame_end]` at `video.fps`, `pivot` group evaluation, `cuts[]` active camera switching, camera track (`location`, `rotation_euler`, `camera.lens_mm`) evaluation, and shot-camera vs `OrbitControls` inspection toggle.
  - Optional `.glb` asset loading (`GLTFLoader` with `+Math.PI / 2` X compensation inside `worldRoot`) and `shape_key.*` morph-target tracks.
- **T2: Live reload (`engine export-web --watch`)**
  - Watch entry YAML, imported `.model.yaml` files, and assets; recompile Stage 1 on save, push delta updates (`scene_ir.json` + changed `.emsh` meshes) over WebSocket/SSE, preserve current scrub frame and user orbit camera across reloads, and show structured Stage 1 error overlays on invalid edits.

## 32. Five-layer procedural geometry & Redolt Studio (v0.11) [implemented]

### 32.1 Five-layer Geometry IR (`geometry_ir.py`) and 1:1 WASM / Blender parity

- `packages/engine_ir/src/engine_ir/geometry_ir.py` and `packages/engine_three/src/types.ts` define a unified five-layer declarative solid pipeline evaluated deterministically in both desktop Blender 5.3+ (`manifold3d`) and browser WebAssembly (`apps/studio/src/worker/geometry.worker.ts` using `manifold-3d` WASM):
  1. `extrude` (`ExtrudeGeometryIR`), `lathe` (`LatheGeometryIR`), and `tube` paths.
  2. Raw `mesh` escape hatch (`MeshGeometryIR`: explicit `vertices`, `faces`, `smooth_angle` within vertex caps).
  3. Recursive watertight `csg` trees (`CsgGeometryIR`: `union`, `subtract`, `intersect`).
  4. Structured `sdf` trees (`SdfGeometryIR`: `sphere`, `box`, `cylinder`, `capsule`, `smooth_union`, `smooth_subtract`, `smooth_intersect`) evaluated over voxel-capped `levelSet` grids (`MAX_SDF_VOXELS = 262,144`, `MAX_TREE_DEPTH = 16`).
  5. Normalized glTF `asset` nodes (`local://`, `preset://`) with deterministic `fit_height` and `pivot` (`bottom_center`, `center`, `origin`).
- Imported `.model.yaml` anchors (`anchors:`) resolve parameter expressions (`"$saucer_h"`) per object instance into control pivots (`controls.<name>.pivot`) so coordinated multi-part assemblies rotate smoothly around shared mechanical axes.
- Stage 1 schema/preset diagnostics emit exact allowed enum lists (`scene.light`, `camera.shot`, `camera.view`, easing curves, materials) and never leak isolated draft checks into the live Studio UI.

### 32.2 Redolt Studio (`apps/studio/`) and Open Agentic Web runtime

- Redolt Studio packages Stage 1 compilation (`pyodide-core-0.29.5` + local pure-Python wheels in `compiler.worker.ts`), manifold evaluation (`geometry.worker.ts`), real-time `engine_three` WebGL2 rendering, and interactive YAML authoring in a pure static site (`https://b9aurav.github.io/redolt/`) requiring zero backend servers and zero COOP/COEP headers.
- Multi-agent authoring (`apps/studio/agent/redolt_studio.hocon` -> `public/redolt_studio.network.json`) integrates via the unmodified Apache-2.0 Open Agentic Web runtime (`public/runtime/`). All writes (`website_patch_yaml`, `website_apply_bundle`, `website_load_example_scene`, plus compatibility actions and cross-origin bridge `update_scene_yaml`) run isolated pre-confirmation validation and pause the 180s active run timer while awaiting explicit visitor approval. See `apps/studio/ARCHITECTURE.md` and `apps/studio/README.md` for detailed module documentation.
