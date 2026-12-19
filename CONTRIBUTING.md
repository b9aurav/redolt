# Contributing

Thank you for your interest in contributing to this project!

## License of Contributions & DCO Sign-Off

This repository uses a per-package license structure:

- `packages/engine_ir/`, `packages/engine_core/`, `packages/engine_geometry/`, `packages/engine_three/`, `examples/`, and `docs/` are licensed under **MIT**.
- `packages/engine_blender/` is licensed under **GPL-3.0-or-later**.

Unless you explicitly state otherwise, any contribution intentionally submitted for inclusion in a package is accepted under **that package's license** (without any additional terms or conditions).

### Commit Sign-Off (DCO)

We use the Developer Certificate of Origin (DCO) instead of a CLA. Please sign off every commit using `git commit -s`, which appends:

```text
Signed-off-by: Your Name <your.email@example.com>
```

By adding this line, you certify that you wrote the contribution or otherwise have the right to submit it under the package's open-source license.

## Keeping the License Boundary Clean

- Do **not** add `import bpy` (or any GPL-only dependency) inside any MIT-licensed package (`engine_ir`, `engine_core`, `engine_geometry`, `engine_three`).
- Keep all Blender `bpy` integration strictly inside `packages/engine_blender/`.
- The CLI invokes `packages/engine_blender/` in a separate subprocess using the compiled scene file.
- **Vendored / copied code:** If `packages/engine_blender/` ever vendors or copies code from an MIT-licensed package instead of importing it, you must retain the original MIT copyright and permission notice with that code.

## SPDX File Headers

All source files (both existing and new) should carry a 2-line SPDX header at the top so licensing remains clear per file. You can check compliance with `reuse lint` (https://reuse.software/) if installed locally.

**MIT Python files (`engine_ir`, `engine_core`, `engine_geometry`):**
```python
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 b9aurav
```

**GPL Python files (`engine_blender`):**
```python
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 b9aurav
```

**MIT JS/TS files (`engine_three`):**
```js
// SPDX-License-Identifier: MIT
// Copyright (c) 2026 b9aurav
```
