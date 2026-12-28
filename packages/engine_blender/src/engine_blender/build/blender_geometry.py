"""Blender 5.3+ geometry builder mirroring the Studio 5-layer pipeline and manifold-3d v4."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import math
import os
from pathlib import Path
import site
import sys
from typing import Any, Mapping, Sequence

from .errors import EngineBlenderError

MAX_SDF_VOXELS = 262_144
MAX_TREE_DEPTH = 16
MIN_SEGMENTS = 3
MAX_SEGMENTS = 128


def _smin_quad(a: float, b: float, k: float) -> float:
    if k <= 1e-12:
        return a if a < b else b
    diff = abs(a - b)
    if diff >= k:
        return a if a < b else b
    h = (k - diff) / k
    m = a if a < b else b
    return m - h * h * k * 0.25


def _inverse_transform_point(
    x: float,
    y: float,
    z: float,
    translate: Sequence[float] | None,
    rotate_deg: Sequence[float] | None,
    scale: Sequence[float] | None,
) -> tuple[float, float, float, float]:
    px = x - float(translate[0]) if translate is not None else x
    py = y - float(translate[1]) if translate is not None else y
    pz = z - float(translate[2]) if translate is not None else z

    if rotate_deg is not None:
        rx = -math.radians(float(rotate_deg[0]))
        ry = -math.radians(float(rotate_deg[1]))
        rz = -math.radians(float(rotate_deg[2]))
        if rz != 0.0:
            cz, sz = math.cos(rz), math.sin(rz)
            px, py = px * cz - py * sz, px * sz + py * cz
        if ry != 0.0:
            cy, sy = math.cos(ry), math.sin(ry)
            px, pz = px * cy + pz * sy, -px * sy + pz * cy
        if rx != 0.0:
            cx, sx = math.cos(rx), math.sin(rx)
            py, pz = py * cx - pz * sx, py * sx + pz * cx

    scale_factor = 1.0
    if scale is not None:
        sx = float(scale[0])
        sy = float(scale[1])
        sz = float(scale[2])
        px /= sx
        py /= sy
        pz /= sz
        scale_factor = min(abs(sx), abs(sy), abs(sz))

    return px, py, pz, scale_factor


def eval_sdf(node: Mapping[str, Any], x: float, y: float, z: float) -> float:
    """Pure-Python SDF evaluator mirrored line-for-line against engine_ir.sdf_eval and TS sdf-eval."""
    lx, ly, lz, scale_factor = _inverse_transform_point(
        float(x),
        float(y),
        float(z),
        node.get("translate"),
        node.get("rotate_deg"),
        node.get("scale"),
    )

    op = str(node["op"])
    if op == "sphere":
        r = float(node["radius"])
        d = math.sqrt(lx * lx + ly * ly + lz * lz) - r
        return d * scale_factor

    if op == "box":
        sz = node["size"]
        r = float(node.get("radius") or 0.0)
        hx = 0.5 * float(sz[0]) - r
        hy = 0.5 * float(sz[1]) - r
        hz = 0.5 * float(sz[2]) - r
        qx = abs(lx) - hx
        qy = abs(ly) - hy
        qz = abs(lz) - hz
        ox = qx if qx > 0.0 else 0.0
        oy = qy if qy > 0.0 else 0.0
        oz = qz if qz > 0.0 else 0.0
        inside = min(max(qx, max(qy, qz)), 0.0)
        d = math.sqrt(ox * ox + oy * oy + oz * oz) + inside - r
        return d * scale_factor

    if op == "cylinder":
        r = float(node["radius"])
        h = float(node["height"])
        dx = math.hypot(lx, ly) - r
        dy = abs(lz) - 0.5 * h
        ox = dx if dx > 0.0 else 0.0
        oy = dy if dy > 0.0 else 0.0
        d = min(max(dx, dy), 0.0) + math.hypot(ox, oy)
        return d * scale_factor

    if op == "capsule":
        r = float(node["radius"])
        if node.get("a") is not None and node.get("b") is not None:
            ax, ay, az = float(node["a"][0]), float(node["a"][1]), float(node["a"][2])
            bx, by, bz = float(node["b"][0]), float(node["b"][1]), float(node["b"][2])
        else:
            half_h = 0.5 * float(node.get("height") or 0.0)
            ax, ay, az = 0.0, 0.0, -half_h
            bx, by, bz = 0.0, 0.0, half_h
        pax, pay, paz = lx - ax, ly - ay, lz - az
        bax, bay, baz = bx - ax, by - ay, bz - az
        ba2 = bax * bax + bay * bay + baz * baz
        if ba2 <= 1e-18:
            d = math.sqrt(pax * pax + pay * pay + paz * paz) - r
        else:
            t = (pax * bax + pay * bay + paz * baz) / ba2
            if t < 0.0:
                t = 0.0
            elif t > 1.0:
                t = 1.0
            rx, ry, rz = pax - bax * t, pay - bay * t, paz - baz * t
            d = math.sqrt(rx * rx + ry * ry + rz * rz) - r
        return d * scale_factor

    children = node["children"]
    k = float(node.get("k") if node.get("k") is not None else 0.05)
    acc = eval_sdf(children[0], lx, ly, lz)
    if op == "smooth_union":
        for child in children[1:]:
            acc = _smin_quad(acc, eval_sdf(child, lx, ly, lz), k)
        return acc * scale_factor
    if op == "smooth_subtract":
        for child in children[1:]:
            b_val = eval_sdf(child, lx, ly, lz)
            acc = -_smin_quad(-acc, b_val, k)
        return acc * scale_factor
    if op == "smooth_intersect":
        for child in children[1:]:
            b_val = eval_sdf(child, lx, ly, lz)
            acc = -_smin_quad(-acc, -b_val, k)
        return acc * scale_factor

    raise EngineBlenderError("X_BUILD_FAILED", f"Unsupported SDF op: {op!r}")


def _clamp_segments(val: Any, fallback: int = 32) -> int:
    n = int(round(float(val))) if val is not None else fallback
    return max(MIN_SEGMENTS, min(MAX_SEGMENTS, n))


def _normalize_sdf_bounds(bounds: Any) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    if isinstance(bounds, dict) and "min" in bounds and "max" in bounds:
        lo_raw, hi_raw = bounds["min"], bounds["max"]
    elif isinstance(bounds, (list, tuple)) and len(bounds) == 2:
        lo_raw, hi_raw = bounds[0], bounds[1]
    elif isinstance(bounds, (list, tuple)) and len(bounds) == 6:
        lo_raw, hi_raw = bounds[:3], bounds[3:]
    else:
        raise EngineBlenderError("X_BUILD_FAILED", f"Invalid SDF bounds: {bounds!r}")
    lo = (float(lo_raw[0]), float(lo_raw[1]), float(lo_raw[2]))
    hi = (float(hi_raw[0]), float(hi_raw[1]), float(hi_raw[2]))
    for i in range(3):
        if hi[i] <= lo[i]:
            raise EngineBlenderError("X_BUILD_FAILED", f"Invalid SDF bounds min[{i}]={lo[i]} >= max[{i}]={hi[i]}")
    return lo, hi


def _clamp_sdf_edge_length(
    bounds: tuple[tuple[float, float, float], tuple[float, float, float]],
    edge_length: float,
) -> float:
    lo, hi = bounds
    dx = max(1e-6, hi[0] - lo[0])
    dy = max(1e-6, hi[1] - lo[1])
    dz = max(1e-6, hi[2] - lo[2])
    vol = dx * dy * dz
    min_edge = (vol / float(MAX_SDF_VOXELS)) ** (1.0 / 3.0)
    clamped = max(float(edge_length) if edge_length else min_edge, min_edge)
    if (vol / (clamped ** 3)) > MAX_SDF_VOXELS:
        clamped = round(math.ceil(min_edge * 1_000_000.0) / 1_000_000.0, 6)
    return clamped


def _apply_transform(solid: Any, spec: Mapping[str, Any]) -> Any:
    cur = solid
    scale = spec.get("scale")
    if scale is not None:
        sx, sy, sz = float(scale[0]), float(scale[1]), float(scale[2])
        if sx != 1.0 or sy != 1.0 or sz != 1.0:
            cur = cur.scale([sx, sy, sz])
    rot = spec.get("rotate_deg")
    if rot is not None:
        rx, ry, rz = float(rot[0]), float(rot[1]), float(rot[2])
        if rx != 0.0 or ry != 0.0 or rz != 0.0:
            cur = cur.rotate([rx, ry, rz])
    trans = spec.get("translate")
    if trans is not None:
        tx, ty, tz = float(trans[0]), float(trans[1]), float(trans[2])
        if tx != 0.0 or ty != 0.0 or tz != 0.0:
            cur = cur.translate([tx, ty, tz])
    return cur


def _is_compatible_extension(path: Path) -> bool:
    if path.name == "__init__.py" or path.suffix == ".py":
        return True
    specific_suffixes = [s for s in importlib.machinery.EXTENSION_SUFFIXES if s not in (".pyd", ".so")]
    suffixes = specific_suffixes or list(importlib.machinery.EXTENSION_SUFFIXES)
    return any(path.name.endswith(sfx) for sfx in suffixes)


def _load_manifold3d_from_path(raw_path: str) -> Any | None:
    p = Path(raw_path)
    if not p.is_file() or not _is_compatible_extension(p):
        return None
    sub_locs = [str(p.parent)] if p.name == "__init__.py" else None
    spec = importlib.util.spec_from_file_location("manifold3d", str(p), submodule_search_locations=sub_locs)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["manifold3d"] = mod
    try:
        spec.loader.exec_module(mod)
    except Exception:
        sys.modules.pop("manifold3d", None)
        return None
    return mod


def _iter_fallback_manifold3d_candidates() -> list[Path]:
    candidates: list[Path] = []
    search_dirs: list[Path] = []
    try:
        usp = site.getusersitepackages()
        if usp:
            search_dirs.append(Path(usp))
    except Exception:
        pass
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            py_tag = f"Python{sys.version_info.major}{sys.version_info.minor}"
            search_dirs.append(Path(local_app) / "Programs" / "Python" / py_tag / "Lib" / "site-packages")

    for base in search_dirs:
        if not base.is_dir():
            continue
        for sfx in importlib.machinery.EXTENSION_SUFFIXES:
            candidates.append(base / f"manifold3d{sfx}")
        candidates.append(base / "manifold3d" / "__init__.py")
    return candidates


def _require_manifold3d() -> Any:
    try:
        import manifold3d  # type: ignore[import-not-found]
        return manifold3d
    except ImportError as exc:
        env_path = os.environ.get("MANIFOLD3D_PATH")
        host_py = os.environ.get("MANIFOLD3D_HOST_PY")
        blender_py = f"{sys.version_info.major}.{sys.version_info.minor}"
        if env_path and (not host_py or host_py == blender_py):
            loaded = _load_manifold3d_from_path(env_path)
            if loaded is not None:
                return loaded
        for cand in _iter_fallback_manifold3d_candidates():
            loaded = _load_manifold3d_from_path(str(cand))
            if loaded is not None:
                return loaded
        mismatch_note = (
            f" (host Python is {host_py}, Blender Python is {blender_py})"
            if host_py and host_py != blender_py
            else ""
        )
        raise EngineBlenderError(
            "X_BUILD_FAILED",
            f"manifold3d>=4.0.0 is required inside Blender for procedural 5-layer solids{mismatch_note}: {exc}",
            hint=(
                f'Install into Blender Python: "{sys.executable}" -m pip install "manifold3d>=4.0.0" '
                f"or run with Python {blender_py} where manifold3d>=4.0.0 is installed."
            ),
        ) from exc


def _build_sdf_solid(m3d: Any, root: Mapping[str, Any], bounds: Any, edge_length: float) -> Any:
    lo, hi = _normalize_sdf_bounds(bounds)
    clamped_edge = _clamp_sdf_edge_length((lo, hi), edge_length)
    bounds_list = [lo[0], lo[1], lo[2], hi[0], hi[1], hi[2]]
    return m3d.Manifold.level_set(lambda x, y, z: -eval_sdf(root, x, y, z), bounds_list, clamped_edge)


def build_solid(m3d: Any, node: Mapping[str, Any], depth: int = 1) -> Any:
    """Recursively builds a manifold3d Manifold matching apps/studio/src/worker/geometry.worker.ts."""
    if depth > MAX_TREE_DEPTH:
        raise EngineBlenderError("X_BUILD_FAILED", f"CSG recursion depth {depth} exceeds max {MAX_TREE_DEPTH}")

    CrossSection = m3d.CrossSection
    Manifold = m3d.Manifold
    op = str(node["op"])

    if op == "box":
        solid = Manifold.cube(list(node["size"]), bool(node.get("center", True)))
    elif op == "cylinder":
        segs = _clamp_segments(node.get("segments"), 32)
        top_r = float(node["top_radius"]) if node.get("top_radius") is not None else float(node["radius"])
        solid = Manifold.cylinder(
            float(node["height"]),
            float(node["radius"]),
            top_r,
            segs,
            bool(node.get("center", True)),
        )
    elif op == "cone":
        segs = _clamp_segments(node.get("segments"), 32)
        solid = Manifold.cylinder(
            float(node["height"]),
            float(node["radius"]),
            float(node.get("top_radius") or 0.0),
            segs,
            bool(node.get("center", True)),
        )
    elif op == "sphere":
        segs = _clamp_segments(node.get("segments"), 32)
        solid = Manifold.sphere(float(node["radius"]), segs)
    elif op == "extrude":
        cs = CrossSection.even_odd(node["contours"])
        divs = max(0, min(128, int(round(float(node.get("divisions") or 0)))))
        st = node.get("scale_top") or (1.0, 1.0)
        h_val = float(node["height"])
        solid = Manifold.extrude(
            cs,
            h_val,
            divs,
            float(node.get("twist_deg") or 0.0),
            (float(st[0]), float(st[1])),
        )
        if node.get("center", False):
            solid = solid.translate([0.0, 0.0, -0.5 * h_val])
    elif op == "lathe":
        cs = CrossSection.even_odd(node["contours"])
        segs = _clamp_segments(node.get("segments"), 32)
        solid = Manifold.revolve(cs, segs, float(node.get("revolve_deg") or 360.0))
    elif op == "mesh":
        np_mod = sys.modules["numpy"]
        mesh_obj = m3d.Mesh(
            vert_properties=np_mod.asarray(node["vertices"], dtype=np_mod.float32),
            tri_verts=np_mod.asarray(node["faces"], dtype=np_mod.uint32),
        )
        solid = Manifold(mesh_obj)
    elif op == "sdf":
        solid = _build_sdf_solid(m3d, node["root"], node["bounds"], float(node["edge_length"]))
    elif op == "union":
        parts = [build_solid(m3d, ch, depth + 1) for ch in node["children"]]
        solid = Manifold.batch_boolean(parts, m3d.OpType.Add)
    elif op == "subtract":
        children = node["children"]
        acc = build_solid(m3d, children[0], depth + 1)
        for ch in children[1:]:
            acc = acc - build_solid(m3d, ch, depth + 1)
        solid = acc
    elif op == "intersect":
        children = node["children"]
        acc = build_solid(m3d, children[0], depth + 1)
        for ch in children[1:]:
            acc = acc ^ build_solid(m3d, ch, depth + 1)
        solid = acc
    else:
        raise EngineBlenderError("X_BUILD_FAILED", f"Unsupported CSG op: {op!r}")

    return _apply_transform(solid, node)


def _compute_corner_normals(
    vertices: Sequence[Sequence[float]],
    faces: Sequence[Sequence[int]],
    smooth_angle_deg: float,
) -> list[tuple[float, float, float]]:
    cos_thresh = math.cos(math.radians(smooth_angle_deg)) - 1e-9
    face_normals: list[tuple[float, float, float]] = []
    vert_to_faces: list[list[int]] = [[] for _ in range(len(vertices))]

    for fi, tri in enumerate(faces):
        i0, i1, i2 = int(tri[0]), int(tri[1]), int(tri[2])
        v0, v1, v2 = vertices[i0], vertices[i1], vertices[i2]
        ax, ay, az = float(v1[0]) - float(v0[0]), float(v1[1]) - float(v0[1]), float(v1[2]) - float(v0[2])
        bx, by, bz = float(v2[0]) - float(v0[0]), float(v2[1]) - float(v0[1]), float(v2[2]) - float(v0[2])
        nx, ny, nz = ay * bz - az * by, az * bx - ax * bz, ax * by - ay * bx
        mag = math.sqrt(nx * nx + ny * ny + nz * nz)
        fn = (nx / mag, ny / mag, nz / mag) if mag > 1e-12 else (0.0, 0.0, 1.0)
        face_normals.append(fn)
        vert_to_faces[i0].append(fi)
        vert_to_faces[i1].append(fi)
        vert_to_faces[i2].append(fi)

    corner_normals: list[tuple[float, float, float]] = []
    for fi, tri in enumerate(faces):
        fn = face_normals[fi]
        for vi in tri:
            sx, sy, sz = 0.0, 0.0, 0.0
            for adj_fi in vert_to_faces[int(vi)]:
                afn = face_normals[adj_fi]
                if fn[0] * afn[0] + fn[1] * afn[1] + fn[2] * afn[2] >= cos_thresh:
                    sx += afn[0]
                    sy += afn[1]
                    sz += afn[2]
            mag = math.sqrt(sx * sx + sy * sy + sz * sz)
            corner_normals.append((sx / mag, sy / mag, sz / mag) if mag > 1e-12 else fn)
    return corner_normals


def _manifold_to_bpy_mesh(name: str, solid: Any, smooth_angle: float) -> Any:
    import bpy

    norm_solid = solid.calculate_normals(float(smooth_angle))
    raw_mesh = norm_solid.to_mesh()
    vp = raw_mesh.vert_properties.tolist()
    tris = raw_mesh.tri_verts.tolist()
    verts = [(float(row[0]), float(row[1]), float(row[2])) for row in vp]
    faces = [(int(t[0]), int(t[1]), int(t[2])) for t in tris]

    me = bpy.data.meshes.new(name)
    me.from_pydata(verts, [], faces)
    me.update()
    if hasattr(me, "polygons"):
        for poly in me.polygons:
            poly.use_smooth = True
    if vp and len(vp[0]) >= 6 and hasattr(me, "normals_split_custom_set_from_vertices"):
        normals = [(float(row[3]), float(row[4]), float(row[5])) for row in vp]
        me.normals_split_custom_set_from_vertices(normals)
    me.update()
    return me


def build_five_layer_object(node: dict[str, Any], **_kwargs: Any) -> Any:
    """Builds a Blender Mesh object for `extrude`, `lathe`, `mesh`, `csg`, or `sdf` IR nodes."""
    import bpy

    geom = node["geometry"]
    kind = str(geom.get("kind"))
    src = node.get("src")

    if kind == "mesh":
        verts = [(float(v[0]), float(v[1]), float(v[2])) for v in geom["vertices"]]
        faces = [(int(f[0]), int(f[1]), int(f[2])) for f in geom["faces"]]
        smooth_angle = float(geom.get("smooth_angle", 35.0))
        me = bpy.data.meshes.new(f"{node['id']}_mesh")
        me.from_pydata(verts, [], faces)
        me.update()
        if hasattr(me, "polygons"):
            for poly in me.polygons:
                poly.use_smooth = True
        if hasattr(me, "normals_split_custom_set"):
            c_norms = _compute_corner_normals(verts, faces, smooth_angle)
            me.normals_split_custom_set(c_norms)
        me.update()
        return bpy.data.objects.new(node["id"], me)

    m3d = _require_manifold3d()
    if kind == "extrude":
        cs = m3d.CrossSection.even_odd(geom["contours"])
        divs = max(0, min(128, int(round(float(geom.get("divisions") or 0)))))
        st = geom.get("scale_top") or (1.0, 1.0)
        h_val = float(geom["height"])
        solid = m3d.Manifold.extrude(
            cs,
            h_val,
            divs,
            float(geom.get("twist_deg") or 0.0),
            (float(st[0]), float(st[1])),
        )
        if geom.get("center", False):
            solid = solid.translate([0.0, 0.0, -0.5 * h_val])
        smooth_angle = float(geom.get("smooth_angle", 35.0))
    elif kind == "lathe":
        cs = m3d.CrossSection.even_odd(geom["contours"])
        segs = _clamp_segments(geom.get("segments"), 32)
        solid = m3d.Manifold.revolve(cs, segs, float(geom.get("revolve_deg") or 360.0))
        smooth_angle = float(geom.get("smooth_angle", 35.0))
    elif kind == "sdf":
        solid = _build_sdf_solid(m3d, geom["root"], geom["bounds"], float(geom["edge_length"]))
        smooth_angle = float(geom.get("smooth_angle", 45.0))
    elif kind == "csg":
        solid = build_solid(m3d, geom["tree"], 1)
        smooth_angle = float(geom.get("smooth_angle", 35.0))
    else:
        raise EngineBlenderError("X_UNKNOWN_KIND", f"Unsupported 5-layer geometry kind: {kind!r}", src=src)

    me = _manifold_to_bpy_mesh(f"{node['id']}_mesh", solid, smooth_angle)
    return bpy.data.objects.new(node["id"], me)


def resolve_uri_asset_path(project_root: str | None, uri: str, src: dict[str, Any] | None = None) -> str:
    """Resolves `local://...` or `preset://...` asset URIs cleanly inside sandboxed roots."""
    if not isinstance(uri, str) or "://" not in uri:
        raise EngineBlenderError("X_ASSET_IMPORT_FAILED", f"Invalid asset URI: {uri!r}", src=src)
    scheme, rel = uri.split("://", 1)
    if scheme not in ("local", "preset"):
        raise EngineBlenderError("X_ASSET_IMPORT_FAILED", f"Disallowed asset URI scheme in {uri!r}", src=src)
    rel_clean = rel.replace("\\", "/").lstrip("/")
    if not rel_clean or ".." in rel_clean.split("/"):
        raise EngineBlenderError("X_ASSET_IMPORT_FAILED", f"Invalid asset URI path: {uri!r}", src=src)

    candidates: list[Path] = []
    if project_root:
        root_path = Path(project_root).resolve()
        if scheme == "local":
            candidates.append(root_path / rel_clean)
            candidates.append(root_path / "assets" / rel_clean)
        else:
            candidates.append(root_path / "assets" / rel_clean)
            candidates.append(root_path / rel_clean)
    if scheme == "preset":
        here = Path(__file__).resolve()
        for parent in here.parents:
            preload_assets = parent / "apps" / "studio" / "public" / "preload" / "assets"
            if preload_assets.is_dir():
                candidates.append(preload_assets / rel_clean)
                break

    for cand in candidates:
        if cand.is_file():
            return str(cand.resolve())

    raise EngineBlenderError("X_ASSET_IMPORT_FAILED", f"Asset URI not found: {uri!r}", src=src)


def normalize_imported_asset_objects(
    root_empty: Any,
    meshes: Sequence[Any],
    fit_height: float | None = None,
    pivot: str | None = None,
) -> None:
    """Normalizes imported glTF objects inside +Z up Blender frame matching Three.js Scene loader."""
    import bpy
    import mathutils

    if fit_height is None and pivot is None:
        return
    if not meshes:
        return

    bpy.context.view_layer.update()

    def _compute_world_bbox() -> tuple[tuple[float, float, float], tuple[float, float, float]]:
        xs: list[float] = []
        ys: list[float] = []
        zs: list[float] = []
        for mesh_obj in meshes:
            mw = mesh_obj.matrix_world
            for corner in mesh_obj.bound_box:
                wc = mw @ mathutils.Vector(corner)
                xs.append(float(wc.x))
                ys.append(float(wc.y))
                zs.append(float(wc.z))
        return (min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs))

    bmin, bmax = _compute_world_bbox()
    top_children = [ch for ch in root_empty.children if ch.parent == root_empty]

    if fit_height is not None and float(fit_height) > 0.0:
        height_z = bmax[2] - bmin[2]
        if height_z > 1e-9:
            s = float(fit_height) / height_z
            for ch in top_children:
                ch.scale = (ch.scale[0] * s, ch.scale[1] * s, ch.scale[2] * s)
                ch.location = (ch.location[0] * s, ch.location[1] * s, ch.location[2] * s)
            bpy.context.view_layer.update()
            bmin, bmax = _compute_world_bbox()

    piv_mode = pivot or "bottom_center"
    if piv_mode == "origin":
        return

    cx = 0.5 * (bmin[0] + bmax[0])
    cy = 0.5 * (bmin[1] + bmax[1])
    cz = 0.5 * (bmin[2] + bmax[2]) if piv_mode == "center" else bmin[2]
    for ch in top_children:
        ch.location = (ch.location[0] - cx, ch.location[1] - cy, ch.location[2] - cz)
    bpy.context.view_layer.update()


def configure_camera_parity(
    cam_data: Any,
    lens_mm: float,
    sensor_width_mm: float,
    width: int,
    height: int,
) -> None:
    """Locks Blender camera vertical FoV and lens_mm to match THREE.PerspectiveCamera across all aspects."""
    aspect = max(1e-6, float(width) / max(1.0, float(height)))
    half_tan_h = float(sensor_width_mm) / (2.0 * float(lens_mm))
    v_fov_rad = 2.0 * math.atan(half_tan_h / aspect)
    cam_data.sensor_fit = "VERTICAL"
    cam_data.sensor_width = float(sensor_width_mm)
    cam_data.sensor_height = float(sensor_width_mm) / aspect
    cam_data.angle = v_fov_rad
