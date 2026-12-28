"""Deterministic post-compile spatial, overlap, and camera framing analysis."""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any

from engine_geometry import MeshCache, build_mesh, compute_bounds

_SUBFACE_SUFFIXES = frozenset(
    {
        "top",
        "bottom",
        "left",
        "right",
        "front",
        "back",
        "left_edge",
        "right_edge",
        "front_edge",
        "back_edge",
        "center",
    }
)

_OVERLAP_MIN_PENETRATION_M = 0.002
_OVERLAP_MIN_VOLUME_RATIO = 0.03
_OUT_OF_FRAME_MAX_CLIP_RATIO = 0.25


@dataclass(frozen=True)
class AABB3:
    min_pt: tuple[float, float, float]
    max_pt: tuple[float, float, float]

    @property
    def size(self) -> tuple[float, float, float]:
        return (
            self.max_pt[0] - self.min_pt[0],
            self.max_pt[1] - self.min_pt[1],
            self.max_pt[2] - self.min_pt[2],
        )

    @property
    def volume(self) -> float:
        sx, sy, sz = self.size
        return max(0.0, sx) * max(0.0, sy) * max(0.0, sz)

    @property
    def center(self) -> tuple[float, float, float]:
        return (
            0.5 * (self.min_pt[0] + self.max_pt[0]),
            0.5 * (self.min_pt[1] + self.max_pt[1]),
            0.5 * (self.min_pt[2] + self.max_pt[2]),
        )

    def merged(self, other: "AABB3") -> "AABB3":
        return AABB3(
            (
                min(self.min_pt[0], other.min_pt[0]),
                min(self.min_pt[1], other.min_pt[1]),
                min(self.min_pt[2], other.min_pt[2]),
            ),
            (
                max(self.max_pt[0], other.max_pt[0]),
                max(self.max_pt[1], other.max_pt[1]),
                max(self.max_pt[2], other.max_pt[2]),
            ),
        )

    def contains_strict(self, pt: tuple[float, float, float]) -> bool:
        return (
            self.min_pt[0] < pt[0] < self.max_pt[0]
            and self.min_pt[1] < pt[1] < self.max_pt[1]
            and self.min_pt[2] < pt[2] < self.max_pt[2]
        )


def _r4(val: float) -> float:
    r = round(float(val), 4)
    return 0.0 if r == 0.0 else r


def _vec3_r4(v: tuple[float, float, float]) -> list[float]:
    return [_r4(v[0]), _r4(v[1]), _r4(v[2])]


def _dot3(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _sub3(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _cross3(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _norm3(v: tuple[float, float, float]) -> tuple[float, float, float]:
    length = math.sqrt(_dot3(v, v))
    if length <= 1e-12:
        return (0.0, 0.0, 0.0)
    return (v[0] / length, v[1] / length, v[2] / length)


def _rot_axis(axis: str, angle: float) -> tuple[tuple[float, float, float], ...]:
    c, s = math.cos(angle), math.sin(angle)
    if axis == "X":
        return ((1.0, 0.0, 0.0), (0.0, c, -s), (0.0, s, c))
    if axis == "Y":
        return ((c, 0.0, s), (0.0, 1.0, 0.0), (-s, 0.0, c))
    return ((c, -s, 0.0), (s, c, 0.0), (0.0, 0.0, 1.0))


def _mat_mul3(
    a: tuple[tuple[float, float, float], ...],
    b: tuple[tuple[float, float, float], ...],
) -> tuple[tuple[float, float, float], ...]:
    return tuple(
        tuple(a[i][0] * b[0][j] + a[i][1] * b[1][j] + a[i][2] * b[2][j] for j in range(3))
        for i in range(3)
    )


def _mat_vec3(
    m: tuple[tuple[float, float, float], ...],
    v: tuple[float, float, float],
) -> tuple[float, float, float]:
    return (
        m[0][0] * v[0] + m[0][1] * v[1] + m[0][2] * v[2],
        m[1][0] * v[0] + m[1][1] * v[1] + m[1][2] * v[2],
        m[2][0] * v[0] + m[2][1] * v[1] + m[2][2] * v[2],
    )


def _euler_matrix(
    euler: tuple[float, float, float],
    order: str = "XYZ",
) -> tuple[tuple[float, float, float], ...]:
    rx, ry, rz = euler
    mats = {"X": _rot_axis("X", rx), "Y": _rot_axis("Y", ry), "Z": _rot_axis("Z", rz)}
    res = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    for ch in order:
        if ch in mats:
            res = _mat_mul3(mats[ch], res)
    return res


def normalize_socket_path(attach_ref: str) -> str:
    """Normalizes a sub-face attachment reference (e.g. `.bottom`, `.top`) to its parent socket path."""
    cleaned = attach_ref.strip()
    if "." not in cleaned:
        return cleaned
    head, tail = cleaned.rsplit(".", 1)
    if tail in _SUBFACE_SUFFIXES or cleaned.count(".") >= 2:
        return head
    return cleaned


def _lookup_src(
    source_map: dict[str, Any] | None,
    candidates: list[str],
    fallback: dict[str, Any] | None = None,
) -> tuple[int, int, str]:
    if source_map:
        for key in candidates:
            loc = source_map.get(key)
            if loc is not None:
                line = getattr(loc, "line", None)
                col = getattr(loc, "column", None)
                ypath = getattr(loc, "yaml_path", key)
                if isinstance(loc, dict):
                    line = loc.get("line", line)
                    col = loc.get("column", col)
                    ypath = loc.get("yaml_path", ypath)
                if isinstance(line, int) and isinstance(col, int):
                    return line, col, str(ypath)
    if fallback:
        return (
            int(fallback.get("line", 1)),
            int(fallback.get("column", 1)),
            str(fallback.get("yaml_path", candidates[0] if candidates else "<scene>")),
        )
    return 1, 1, (candidates[0] if candidates else "<scene>")


def _lookup_src_file(
    source_map: dict[str, Any] | None,
    candidates: list[str],
    fallback: dict[str, Any] | None = None,
) -> str | None:
    if source_map:
        for key in candidates:
            loc = source_map.get(key)
            if loc is not None:
                f = getattr(loc, "file", None)
                if isinstance(loc, dict):
                    f = loc.get("file", f)
                if f:
                    return str(f)
    if fallback and fallback.get("file"):
        return str(fallback["file"])
    return None


def _make_warning(
    code: str,
    message: str,
    line: int,
    column: int,
    path: str,
    hint: str | None = None,
    file: str | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "code": code,
        "severity": "warning",
        "line": int(line),
        "column": int(column),
        "path": str(path),
        "message": message,
        "hint": hint,
    }
    if file:
        out["file"] = str(file)
    return out


def _extract_object_anchors(
    raw_data: dict[str, Any] | None,
    ir_objects: list[dict[str, Any]],
) -> tuple[
    dict[str, str | None],
    dict[str, tuple[str, str, str]],
    dict[str, dict[str, Any]],
]:
    """Returns object anchor display labels, grouped normalized socket keys, and root IR src."""
    anchor_labels: dict[str, str | None] = {}
    socket_keys: dict[str, tuple[str, str, str]] = {}
    root_srcs: dict[str, dict[str, Any]] = {}

    for node in ir_objects:
        nid = str(node.get("id", ""))
        if "." not in nid and not nid.endswith(".target"):
            geom = node.get("geometry") or {}
            if geom.get("kind") != "camera":
                root_srcs[nid] = node.get("src") or {}

    raw_objs = (raw_data or {}).get("objects")
    if isinstance(raw_objs, dict):
        for obj_name, spec in raw_objs.items():
            if not isinstance(spec, dict):
                continue
            name = str(obj_name)
            if isinstance(spec.get("attach_to"), str) and spec["attach_to"].strip():
                raw_ref = spec["attach_to"].strip()
                sock = normalize_socket_path(raw_ref)
                anchor_labels[name] = raw_ref
                socket_keys[name] = (f"attach:{sock}", sock, "attach_to")
            elif isinstance(spec.get("on_top_of"), str) and spec["on_top_of"].strip():
                parent_name = spec["on_top_of"].strip()
                side_name = str(spec.get("side") or "center").strip()
                anchor_labels[name] = f"{parent_name}.{side_name}"
                socket_keys[name] = (
                    f"top:{parent_name}:{side_name}",
                    f"{parent_name} (side={side_name})",
                    "on_top_of",
                )
            elif name in root_srcs:
                anchor_labels[name] = None

    for node in ir_objects:
        nid = str(node.get("id", ""))
        if nid not in root_srcs or nid in anchor_labels:
            continue
        attach = node.get("attach")
        if isinstance(attach, dict) and attach.get("to"):
            to_id = str(attach["to"])
            anch = str(attach.get("anchor") or "center")
            anchor_labels[nid] = f"{to_id}.{anch}"
        else:
            anchor_labels[nid] = None

    return anchor_labels, socket_keys, root_srcs


def _check_shared_anchors(
    socket_keys: dict[str, tuple[str, str, str]],
    root_srcs: dict[str, dict[str, Any]],
    source_map: dict[str, Any] | None,
    obj_boxes: dict[str, AABB3] | None = None,
) -> list[dict[str, Any]]:
    groups: dict[str, tuple[str, list[tuple[str, str]]]] = {}
    for obj_name, (norm_key, display_socket, field_name) in socket_keys.items():
        if norm_key not in groups:
            groups[norm_key] = (display_socket, [])
        groups[norm_key][1].append((obj_name, field_name))

    warnings: list[dict[str, Any]] = []
    for _norm_key, (display_socket, members) in groups.items():
        if len(members) < 2:
            continue
        obj_names = [m[0] for m in members]
        offending_name, field_name = members[1]
        src_keys = [
            f"objects.{offending_name}.{field_name}",
            f"objects.{offending_name}",
        ]
        src_fb = root_srcs.get(offending_name)
        line, col, ypath = _lookup_src(source_map, src_keys, fallback=src_fb)
        src_file = _lookup_src_file(source_map, src_keys, fallback=src_fb)
        hint = f"Move duplicate sibling(s) to a distinct socket or explicit offset instead of '{display_socket}'."
        if obj_boxes:
            sup_id = display_socket.split(".", 1)[0].split(" ", 1)[0]
            if sup_id in obj_boxes:
                hint += f" Supporting '{sup_id}' size_m={_vec3_r4(obj_boxes[sup_id].size)}."
        warnings.append(
            _make_warning(
                "W_SHARED_ANCHOR",
                (
                    f"Objects {', '.join(obj_names)} attach to the same socket "
                    f"'{display_socket}', causing them to occupy the same mount."
                ),
                line,
                col,
                ypath,
                hint=hint,
                file=src_file,
            )
        )
    return warnings


def _compose_world_transforms(
    ir_objects: list[dict[str, Any]],
) -> dict[str, tuple[tuple[tuple[float, float, float], ...], tuple[float, float, float]]]:
    nodes = {str(n["id"]): n for n in ir_objects if "id" in n}
    world_xf: dict[
        str,
        tuple[tuple[tuple[float, float, float], ...], tuple[float, float, float]],
    ] = {}

    def get_xf(nid: str):
        if nid in world_xf:
            return world_xf[nid]
        node = nodes[nid]
        tf = node.get("transform") or {}
        loc = tf.get("location") or (0.0, 0.0, 0.0)
        rot = tf.get("rotation_euler") or (0.0, 0.0, 0.0)
        scale = tf.get("scale") or (1.0, 1.0, 1.0)
        order = str(tf.get("rotation_order") or "XYZ")
        rm = _euler_matrix((float(rot[0]), float(rot[1]), float(rot[2])), order)
        sx, sy, sz = float(scale[0]), float(scale[1]), float(scale[2])
        lm = (
            (rm[0][0] * sx, rm[0][1] * sy, rm[0][2] * sz),
            (rm[1][0] * sx, rm[1][1] * sy, rm[1][2] * sz),
            (rm[2][0] * sx, rm[2][1] * sy, rm[2][2] * sz),
        )
        lx, ly, lz = float(loc[0]), float(loc[1]), float(loc[2])
        parent_id = node.get("parent")
        if isinstance(parent_id, str) and parent_id in nodes:
            pm, pt = get_xf(parent_id)
            wm = _mat_mul3(pm, lm)
            dp = _mat_vec3(pm, (lx, ly, lz))
            wt = (pt[0] + dp[0], pt[1] + dp[1], pt[2] + dp[2])
        else:
            wm, wt = lm, (lx, ly, lz)
        world_xf[nid] = (wm, wt)
        return wm, wt

    for nid in nodes:
        get_xf(nid)
    return world_xf


def _node_local_vertices(
    geom: dict[str, Any],
    mesh_cache: MeshCache | None,
    local_mesh_aabb_cache: dict[str, AABB3],
    vertices_by_hash: dict[str, list[tuple[float, float, float]]] | None = None,
    need_vertices: bool = True,
) -> tuple[list[tuple[float, float, float]], AABB3 | None]:
    kind = geom.get("kind")
    if kind == "primitive":
        size = geom.get("size") or (1.0, 1.0, 1.0)
        hx, hy, hz = float(size[0]) * 0.5, float(size[1]) * 0.5, float(size[2]) * 0.5
        corners = [
            (dx, dy, dz)
            for dx in (-hx, hx)
            for dy in (-hy, hy)
            for dz in (-hz, hz)
        ]
        return corners, AABB3((-hx, -hy, -hz), (hx, hy, hz))

    if kind == "mesh_recipe":
        recipe_hash = str(geom.get("recipe_hash") or "")
        cached_box = local_mesh_aabb_cache.get(recipe_hash) if recipe_hash else None
        cached_verts = vertices_by_hash.get(recipe_hash) if (vertices_by_hash and recipe_hash) else None

        if cached_verts is not None:
            if cached_box is None and cached_verts:
                xs = [float(v[0]) for v in cached_verts]
                ys = [float(v[1]) for v in cached_verts]
                zs = [float(v[2]) for v in cached_verts]
                cached_box = AABB3((min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs)))
                local_mesh_aabb_cache[recipe_hash] = cached_box
            return cached_verts, cached_box

        if not need_vertices:
            if cached_box is not None:
                return [], cached_box
            b = compute_bounds(geom["op"], geom["args"], geom.get("modifiers"))
            box = AABB3(
                (float(b.min[0]), float(b.min[1]), float(b.min[2])),
                (float(b.max[0]), float(b.max[1]), float(b.max[2])),
            )
            if recipe_hash:
                local_mesh_aabb_cache[recipe_hash] = box
            return [], box

        kernel_version = str(geom.get("kernel_version") or "0.1.0")

        def _builder(g: dict[str, Any] = geom):
            return build_mesh(g["op"], g["args"], g.get("modifiers"))

        if mesh_cache is not None and recipe_hash:
            mesh_data, _ = mesh_cache.get_or_build(recipe_hash, kernel_version, _builder)
        else:
            mesh_data = _builder()

        verts = mesh_data.vertices
        if not verts:
            return [], None
        if vertices_by_hash is not None and recipe_hash:
            vertices_by_hash[recipe_hash] = verts
        if cached_box is None:
            xs = [float(v[0]) for v in verts]
            ys = [float(v[1]) for v in verts]
            zs = [float(v[2]) for v in verts]
            cached_box = AABB3((min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs)))
            if recipe_hash:
                local_mesh_aabb_cache[recipe_hash] = cached_box
        return verts, cached_box

    if kind in ("extrude", "lathe", "mesh", "csg", "sdf"):
        if kind == "mesh" and isinstance(geom.get("vertices"), list) and geom["vertices"]:
            verts = [
                (float(v[0]), float(v[1]), float(v[2]))
                for v in geom["vertices"]
            ]
            box = AABB3(
                (min(v[0] for v in verts), min(v[1] for v in verts), min(v[2] for v in verts)),
                (max(v[0] for v in verts), max(v[1] for v in verts), max(v[2] for v in verts)),
            )
            return verts if need_vertices else [], box
        raw_bounds = geom.get("bounds")
        if isinstance(raw_bounds, dict) and "min" in raw_bounds and "max" in raw_bounds:
            lo, hi = raw_bounds["min"], raw_bounds["max"]
        elif isinstance(raw_bounds, (list, tuple)) and len(raw_bounds) == 2:
            lo, hi = raw_bounds[0], raw_bounds[1]
        else:
            lo, hi = (-0.5, -0.5, -0.5), (0.5, 0.5, 0.5)
        box = AABB3(
            (float(lo[0]), float(lo[1]), float(lo[2])),
            (float(hi[0]), float(hi[1]), float(hi[2])),
        )
        corners = [
            (dx, dy, dz)
            for dx in (box.min_pt[0], box.max_pt[0])
            for dy in (box.min_pt[1], box.max_pt[1])
            for dz in (box.min_pt[2], box.max_pt[2])
        ]
        return corners, box

    if kind == "decal":
        size = geom.get("size") or (0.1, 0.1)
        hx, hy = float(size[0]) * 0.5, float(size[1]) * 0.5
        corners = [(-hx, -hy, 0.0), (hx, hy, 0.0)]
        return corners, AABB3((-hx, -hy, 0.0), (hx, hy, 0.0))

    return [], None


def _is_diagonal_linear(m: tuple[tuple[float, float, float], ...]) -> bool:
    return (
        abs(m[0][1]) <= 1e-7
        and abs(m[0][2]) <= 1e-7
        and abs(m[1][0]) <= 1e-7
        and abs(m[1][2]) <= 1e-7
        and abs(m[2][0]) <= 1e-7
        and abs(m[2][1]) <= 1e-7
    )


def _compute_object_aabbs(
    ir_objects: list[dict[str, Any]],
    world_xf: dict[str, tuple[tuple[tuple[float, float, float], ...], tuple[float, float, float]]],
    mesh_cache: MeshCache | None,
    local_mesh_aabb_cache: dict[str, AABB3],
    vertices_by_hash: dict[str, list[tuple[float, float, float]]] | None = None,
) -> tuple[dict[str, AABB3], dict[str, set[str]], list[str]]:
    obj_boxes: dict[str, AABB3] = {}
    obj_parents: dict[str, set[str]] = {}
    obj_order: list[str] = []

    for node in ir_objects:
        nid = str(node.get("id", ""))
        if not nid or nid.endswith(".target") or ".focus." in nid:
            continue
        geom = node.get("geometry") or {}
        if geom.get("kind") == "camera":
            continue
        top = nid.split(".", 1)[0]
        if top not in obj_parents:
            obj_parents[top] = set()
            obj_order.append(top)

        parent_id = node.get("parent")
        if isinstance(parent_id, str) and parent_id:
            ptop = parent_id.split(".", 1)[0]
            if ptop != top:
                obj_parents[top].add(ptop)
        attach = node.get("attach")
        if isinstance(attach, dict) and attach.get("to"):
            atop = str(attach["to"]).split(".", 1)[0]
            if atop != top:
                obj_parents[top].add(atop)

        wm, wt = world_xf[nid]
        diagonal = _is_diagonal_linear(wm)
        verts, local_box = _node_local_vertices(
            geom,
            mesh_cache,
            local_mesh_aabb_cache,
            vertices_by_hash=vertices_by_hash,
            need_vertices=not diagonal,
        )
        if local_box is None:
            continue

        if diagonal:
            x0 = wm[0][0] * local_box.min_pt[0] + wt[0]
            x1 = wm[0][0] * local_box.max_pt[0] + wt[0]
            y0 = wm[1][1] * local_box.min_pt[1] + wt[1]
            y1 = wm[1][1] * local_box.max_pt[1] + wt[1]
            z0 = wm[2][2] * local_box.min_pt[2] + wt[2]
            z1 = wm[2][2] * local_box.max_pt[2] + wt[2]
            box = AABB3(
                (min(x0, x1), min(y0, y1), min(z0, z1)),
                (max(x0, x1), max(y0, y1), max(z0, z1)),
            )
        else:
            xs: list[float] = []
            ys: list[float] = []
            zs: list[float] = []
            for vx, vy, vz in verts:
                tx = wm[0][0] * vx + wm[0][1] * vy + wm[0][2] * vz + wt[0]
                ty = wm[1][0] * vx + wm[1][1] * vy + wm[1][2] * vz + wt[1]
                tz = wm[2][0] * vx + wm[2][1] * vy + wm[2][2] * vz + wt[2]
                xs.append(tx)
                ys.append(ty)
                zs.append(tz)
            box = AABB3((min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs)))

        obj_boxes[top] = box if top not in obj_boxes else obj_boxes[top].merged(box)

    return obj_boxes, obj_parents, obj_order


def _is_overlap_allowed(
    raw_data: dict[str, Any] | None,
    a: str,
    b: str,
) -> bool:
    raw_objs = (raw_data or {}).get("objects")
    if not isinstance(raw_objs, dict):
        return False
    for owner, other in ((a, b), (b, a)):
        spec = raw_objs.get(owner)
        if not isinstance(spec, dict):
            continue
        opt = spec.get("allow_overlap")
        if opt is True:
            return True
        if isinstance(opt, list) and other in opt:
            return True
    return False


def _pick_support_parent(
    a: str,
    b: str,
    obj_parents: dict[str, set[str]],
    obj_boxes: dict[str, AABB3],
) -> str | None:
    common = [p for p in sorted(obj_parents.get(a, set()) & obj_parents.get(b, set())) if p in obj_boxes]
    candidates = common or [
        p for p in sorted(obj_parents.get(a, set()) | obj_parents.get(b, set())) if p in obj_boxes
    ]
    if not candidates:
        return None
    non_plinth = [p for p in candidates if "plinth" not in p.lower() and "stage" not in p.lower()]
    return non_plinth[0] if non_plinth else candidates[0]


def _check_object_overlaps(
    obj_order: list[str],
    obj_boxes: dict[str, AABB3],
    obj_parents: dict[str, set[str]],
    root_srcs: dict[str, dict[str, Any]],
    source_map: dict[str, Any] | None,
    raw_data: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    warnings: list[dict[str, Any]] = []
    present = [name for name in obj_order if name in obj_boxes]

    for i in range(len(present)):
        a = present[i]
        ba = obj_boxes[a]
        va = ba.volume
        for j in range(i + 1, len(present)):
            b = present[j]
            if b in obj_parents.get(a, ()) or a in obj_parents.get(b, ()):
                continue
            if _is_overlap_allowed(raw_data, a, b):
                continue
            bb = obj_boxes[b]
            ox = min(ba.max_pt[0], bb.max_pt[0]) - max(ba.min_pt[0], bb.min_pt[0])
            oy = min(ba.max_pt[1], bb.max_pt[1]) - max(ba.min_pt[1], bb.min_pt[1])
            oz = min(ba.max_pt[2], bb.max_pt[2]) - max(ba.min_pt[2], bb.min_pt[2])
            if (
                ox <= _OVERLAP_MIN_PENETRATION_M
                or oy <= _OVERLAP_MIN_PENETRATION_M
                or oz <= _OVERLAP_MIN_PENETRATION_M
            ):
                continue

            min_vol = min(va, bb.volume)
            if min_vol <= 1e-12:
                continue
            overlap_vol = ox * oy * oz
            ratio = overlap_vol / min_vol
            if ratio <= _OVERLAP_MIN_VOLUME_RATIO:
                continue

            axes = [("X", _r4(ox)), ("Y", _r4(oy)), ("Z", _r4(oz))]
            axes.sort(key=lambda item: item[1], reverse=True)
            pen_min = _r4(min(ox, oy, oz))
            src_keys = [f"objects.{b}", f"objects.{a}"]
            src_fb = root_srcs.get(b) or root_srcs.get(a)
            line, col, ypath = _lookup_src(source_map, src_keys, fallback=src_fb)
            src_file = _lookup_src_file(source_map, src_keys, fallback=src_fb)
            hint = f"Separate '{a}' and '{b}' by at least {pen_min}m or attach to non-colliding surfaces."
            sup_parent = _pick_support_parent(a, b, obj_parents, obj_boxes)
            if sup_parent is not None:
                hint += f" Supporting '{sup_parent}' size_m={_vec3_r4(obj_boxes[sup_parent].size)} (widen deck_width/deck_depth if siblings overhang)."
            warnings.append(
                _make_warning(
                    "W_OBJECT_OVERLAP",
                    (
                        f"Objects '{a}' and '{b}' overlap by {_r4(ratio * 100.0)}% of smaller volume "
                        f"({axes[0][0]}={axes[0][1]}m, {axes[1][0]}={axes[1][1]}m, "
                        f"{axes[2][0]}={axes[2][1]}m; min penetration {pen_min}m)."
                    ),
                    line,
                    col,
                    ypath,
                    hint=hint,
                    file=src_file,
                )
            )
    return warnings


def _clip_segment_to_near(
    p0: tuple[float, float, float],
    p1: tuple[float, float, float],
    near: float,
) -> tuple[tuple[float, float, float], tuple[float, float, float]] | None:
    z0, z1 = p0[2], p1[2]
    if z0 < near and z1 < near:
        return None
    if z0 >= near and z1 >= near:
        return p0, p1
    t = (near - z0) / (z1 - z0)
    mid = (p0[0] + t * (p1[0] - p0[0]), p0[1] + t * (p1[1] - p0[1]), near)
    return (p0, mid) if z0 >= near else (mid, p1)


def _evaluate_cameras(
    ir_dict: dict[str, Any],
    raw_data: dict[str, Any] | None,
    world_xf: dict[str, tuple[tuple[tuple[float, float, float], ...], tuple[float, float, float]]],
    obj_boxes: dict[str, AABB3],
    obj_parents: dict[str, set[str]],
    source_map: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    ir_objects = ir_dict.get("objects") or []
    nodes = {str(n["id"]): n for n in ir_objects if "id" in n}
    video = ir_dict.get("video") or {}
    width = max(1, int(video.get("width", 1280)))
    height = max(1, int(video.get("height", 720)))
    aspect = float(width) / float(height)

    raw_cams: dict[str, Any] = {}
    has_named_cameras = isinstance((raw_data or {}).get("cameras"), dict)
    if has_named_cameras:
        raw_cams = (raw_data or {})["cameras"]
    elif isinstance((raw_data or {}).get("camera"), dict):
        raw_cams = {"camera": (raw_data or {})["camera"]}

    # Collect descendant sets so look_at: "plinth" frames plinth + attached children just like layout.py
    children_map: dict[str, list[str]] = {}
    for child, parents in obj_parents.items():
        for p in parents:
            children_map.setdefault(p, []).append(child)

    def _subject_box_for_target(target_ref: Any) -> tuple[str, AABB3 | None]:
        if not obj_boxes:
            return ("scene", None)
        all_box: AABB3 | None = None
        for b in obj_boxes.values():
            all_box = b if all_box is None else all_box.merged(b)

        if isinstance(target_ref, str) and target_ref in obj_boxes:
            included = {target_ref}
            queue = [target_ref]
            while queue:
                cur = queue.pop(0)
                for ch in children_map.get(cur, ()):
                    if ch not in included and ch in obj_boxes:
                        included.add(ch)
                        queue.append(ch)
            subj: AABB3 | None = None
            for name in included:
                b = obj_boxes[name]
                subj = b if subj is None else subj.merged(b)
            return target_ref, subj
        if isinstance(target_ref, (list, tuple)) and len(target_ref) == 3:
            lbl = f"[{_r4(float(target_ref[0]))}, {_r4(float(target_ref[1]))}, {_r4(float(target_ref[2]))}]"
            return lbl, all_box
        return "scene", all_box

    cam_specs: list[dict[str, Any]] = []
    for n in ir_objects:
        geom = n.get("geometry") or {}
        if geom.get("kind") != "camera":
            continue
        cid = str(n["id"])
        wm, pos = world_xf[nid := cid]
        track_id = n.get("track_to")
        if isinstance(track_id, str) and track_id in world_xf:
            tgt_pt = world_xf[track_id][1]
            fwd = _norm3(_sub3(tgt_pt, pos))
        else:
            # Blender / Three.js camera local forward is -Z
            fwd = _norm3((-wm[0][2], -wm[1][2], -wm[2][2]))
            tgt_pt = (pos[0] + fwd[0], pos[1] + fwd[1], pos[2] + fwd[2])
        is_top = abs(fwd[0]) < 1e-6 and abs(fwd[1]) < 1e-6 and fwd[2] < 0
        raw_look = raw_cams.get(cid, {}).get("look_at") if isinstance(raw_cams.get(cid), dict) else None
        src_paths = [f"cameras.{cid}", "camera"] if has_named_cameras else ["camera"]
        cam_specs.append(
            {
                "id": cid,
                "pos": pos,
                "tgt": tgt_pt,
                "fwd": fwd,
                "is_top": is_top,
                "lens_mm": float(geom.get("lens_mm", 50.0)),
                "sensor_width_mm": float(geom.get("sensor_width_mm", 36.0)),
                "near": float(geom.get("clip_start_m") or 0.05),
                "far": float(geom.get("clip_end_m") or 1000.0),
                "raw_look": raw_look,
                "src_paths": src_paths,
                "ir_src": n.get("src") or {},
            }
        )

    if not cam_specs and isinstance(ir_dict.get("camera"), dict):
        c = ir_dict["camera"]
        pos = (float(c["location"][0]), float(c["location"][1]), float(c["location"][2]))
        tgt_pt = (float(c["look_at"][0]), float(c["look_at"][1]), float(c["look_at"][2]))
        fwd = _norm3(_sub3(tgt_pt, pos))
        is_top = abs(fwd[0]) < 1e-6 and abs(fwd[1]) < 1e-6 and fwd[2] < 0
        raw_look = raw_cams.get("camera", {}).get("look_at") if isinstance(raw_cams.get("camera"), dict) else None
        cam_specs.append(
            {
                "id": "camera",
                "pos": pos,
                "tgt": tgt_pt,
                "fwd": fwd,
                "is_top": is_top,
                "lens_mm": float(c.get("lens_mm", 50.0)),
                "sensor_width_mm": float(c.get("sensor_width_mm", 36.0)),
                "near": float(c.get("clip_start_m") or 0.05),
                "far": float(c.get("clip_end_m") or 1000.0),
                "raw_look": raw_look,
                "src_paths": ["camera"],
                "ir_src": {},
            }
        )

    warnings: list[dict[str, Any]] = []
    cam_summaries: list[dict[str, Any]] = []

    edges = (
        (0, 1), (1, 3), (3, 2), (2, 0),
        (4, 5), (5, 7), (7, 6), (6, 4),
        (0, 4), (1, 5), (2, 6), (3, 7),
    )

    for cs in cam_specs:
        cid = cs["id"]
        pos = cs["pos"]
        tgt = cs["tgt"]
        fwd = cs["fwd"]
        up_world = (0.0, 1.0, 0.0) if cs["is_top"] else (0.0, 0.0, 1.0)
        right = _norm3(_cross3(fwd, up_world))
        up = _cross3(right, fwd)

        tan_h = cs["sensor_width_mm"] / (2.0 * cs["lens_mm"])
        tan_v = tan_h / aspect
        near = cs["near"]
        far = cs["far"]

        line, col, ypath = _lookup_src(source_map, cs["src_paths"], fallback=cs["ir_src"])
        src_file = _lookup_src_file(source_map, cs["src_paths"], fallback=cs["ir_src"])

        # 1. Check whether camera sits inside any subject AABB
        for obj_name, ob in obj_boxes.items():
            if ob.contains_strict(pos):
                warnings.append(
                    _make_warning(
                        "W_CAMERA_INSIDE_OBJECT",
                        f"Camera '{cid}' position {_vec3_r4(pos)} lies inside object '{obj_name}'.",
                        line,
                        col,
                        ypath,
                        hint=f"Pull camera '{cid}' outside '{obj_name}' bounds {_vec3_r4(ob.min_pt)}..{_vec3_r4(ob.max_pt)}.",
                        file=src_file,
                    )
                )

        target_label, subj_box = _subject_box_for_target(cs["raw_look"])
        if subj_box is None:
            cam_summaries.append(
                {
                    "id": cid,
                    "target": target_label,
                    "in_frame": "full",
                    "viewport_width_pct": 0.0,
                    "viewport_height_pct": 0.0,
                    "clipped_edges": [],
                }
            )
            continue

        corners_w = [
            (x, y, z)
            for x in (subj_box.min_pt[0], subj_box.max_pt[0])
            for y in (subj_box.min_pt[1], subj_box.max_pt[1])
            for z in (subj_box.min_pt[2], subj_box.max_pt[2])
        ]
        corners_cam = []
        clipped: set[str] = set()
        for pt in corners_w:
            d = _sub3(pt, pos)
            xc = _dot3(d, right)
            yc = _dot3(d, up)
            zc = _dot3(d, fwd)
            if zc < near:
                clipped.add("near")
            if zc > far:
                clipped.add("far")
            corners_cam.append((xc, yc, zc))

        # Project target center into camera space to detect targets outside frustum
        td = _sub3(tgt, pos)
        tz = _dot3(td, fwd)
        if tz <= near or tz >= far:
            target_outside = True
        else:
            tnx = _dot3(td, right) / (tz * tan_h)
            tny = _dot3(td, up) / (tz * tan_v)
            target_outside = abs(tnx) > 1.0 or abs(tny) > 1.0

        projected_x: list[float] = []
        projected_y: list[float] = []
        for i0, i1 in edges:
            seg = _clip_segment_to_near(corners_cam[i0], corners_cam[i1], near)
            if seg is None:
                continue
            for px, py, pz in seg:
                projected_x.append(px / (pz * tan_h))
                projected_y.append(py / (pz * tan_v))

        if not projected_x:
            in_frame = "outside"
            w_pct = 0.0
            h_pct = 0.0
            outside_frac = 1.0
        else:
            min_nx, max_nx = min(projected_x), max(projected_x)
            min_ny, max_ny = min(projected_y), max(projected_y)
            if min_nx < -1.0:
                clipped.add("left")
            if max_nx > 1.0:
                clipped.add("right")
            if min_ny < -1.0:
                clipped.add("bottom")
            if max_ny > 1.0:
                clipped.add("top")

            cx0, cx1 = max(-1.0, min_nx), min(1.0, max_nx)
            cy0, cy1 = max(-1.0, min_ny), min(1.0, max_ny)
            if cx1 <= cx0 or cy1 <= cy0:
                in_frame = "outside"
                w_pct = 0.0
                h_pct = 0.0
                outside_frac = 1.0
            else:
                w_pct = round((cx1 - cx0) / 2.0 * 100.0, 1)
                h_pct = round((cy1 - cy0) / 2.0 * 100.0, 1)
                total_area = max(1e-9, (max_nx - min_nx) * (max_ny - min_ny))
                outside_frac = 1.0 - ((cx1 - cx0) * (cy1 - cy0)) / total_area
                in_frame = "full" if not clipped else "partial"

        clipped_list = sorted(clipped)
        cam_summaries.append(
            {
                "id": cid,
                "target": target_label,
                "in_frame": in_frame,
                "viewport_width_pct": w_pct,
                "viewport_height_pct": h_pct,
                "clipped_edges": clipped_list,
            }
        )

        if in_frame == "outside" or target_outside or outside_frac > _OUT_OF_FRAME_MAX_CLIP_RATIO:
            warnings.append(
                _make_warning(
                    "W_OUT_OF_FRAME",
                    (
                        f"Camera '{cid}' framing for '{target_label}' is '{in_frame}' "
                        f"({outside_frac * 100.0:.0f}% outside viewport, clipped: {clipped_list or ['target']})."
                    ),
                    line,
                    col,
                    ypath,
                    hint=f"Adjust look_at, pull back shot (medium/wide), or widen lens_mm so '{target_label}' fits in frame.",
                    file=src_file,
                )
            )

    return warnings, cam_summaries


def analyze_compiled_scene(
    ir_dict: dict[str, Any],
    *,
    raw_data: dict[str, Any] | None = None,
    source_map: dict[str, Any] | None = None,
    mesh_cache: MeshCache | None = None,
    local_mesh_aabb_cache: dict[str, AABB3] | None = None,
    vertices_by_hash: dict[str, list[tuple[float, float, float]]] | None = None,
) -> dict[str, Any]:
    """Runs deterministic anchor, AABB overlap, and camera framing analysis on compiled IR."""
    ir_objects = ir_dict.get("objects") or []
    aabb_cache = local_mesh_aabb_cache if local_mesh_aabb_cache is not None else {}

    anchor_labels, socket_keys, root_srcs = _extract_object_anchors(raw_data, ir_objects)

    world_xf = _compose_world_transforms(ir_objects)
    obj_boxes, obj_parents, obj_order = _compute_object_aabbs(
        ir_objects,
        world_xf,
        mesh_cache,
        aabb_cache,
        vertices_by_hash=vertices_by_hash,
    )
    anchor_warnings = _check_shared_anchors(socket_keys, root_srcs, source_map, obj_boxes=obj_boxes)
    overlap_warnings = _check_object_overlaps(
        obj_order,
        obj_boxes,
        obj_parents,
        root_srcs,
        source_map,
        raw_data=raw_data,
    )
    cam_warnings, cam_summaries = _evaluate_cameras(
        ir_dict,
        raw_data,
        world_xf,
        obj_boxes,
        obj_parents,
        source_map,
    )

    obj_summaries = []
    for name in obj_order:
        box = obj_boxes.get(name)
        if box is None:
            continue
        obj_summaries.append(
            {
                "id": name,
                "size_m": _vec3_r4(box.size),
                "min_m": _vec3_r4(box.min_pt),
                "max_m": _vec3_r4(box.max_pt),
                "anchor": anchor_labels.get(name),
            }
        )

    return {
        "warnings": [*anchor_warnings, *overlap_warnings, *cam_warnings],
        "spatial_summary": {
            "objects": obj_summaries,
            "cameras": cam_summaries,
        },
    }
