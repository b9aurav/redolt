from pathlib import Path

import pytest
from engine_core.models import (
    ModelError,
    compile_model_instance,
    resolve_anchor,
    resolve_model_name,
    verify_model_geometry,
)
from engine_geometry import (
    KERNEL_VERSION,
    GeometryError,
    MeshCache,
    build_mesh,
    compute_bounds,
    estimate_triangles,
    mesh_digest,
    verify_mesh,
)


def test_g2_mirror_merged_and_unmerged():
    # Off-center box touching x=0 plane -> merged mirror welds seam and drops interior face
    args = {"profile": [[0.0, -0.1], [0.2, -0.1], [0.2, 0.1], [0.0, 0.1]], "depth": 0.1}
    m_merged = build_mesh("extrude", args, {"mirror": {"axis": "x", "merge": True}})
    verify_mesh(m_merged)
    xs = [v[0] for v in m_merged.vertices]
    assert min(xs) == pytest.approx(-0.2)
    assert max(xs) == pytest.approx(0.2)

    # Disjoint off-center box -> unmerged mirror creates 2 closed manifold shells
    args_sep = {"profile": [[0.1, -0.1], [0.2, -0.1], [0.2, 0.1], [0.1, 0.1]], "depth": 0.1}
    m_unmerged = build_mesh("extrude", args_sep, {"mirror": {"axis": "x", "merge": False}})
    verify_mesh(m_unmerged)
    assert m_unmerged.triangle_count == estimate_triangles("extrude", args_sep, {"mirror": {"axis": "x", "merge": False}})


def test_g2_array_linear_and_radial_and_limit():
    args = {"profile": [[0.08, -0.01], [0.11, -0.006], [0.11, 0.006], [0.08, 0.01]], "depth": 0.02}
    mods = {"array": {"count": 12, "offset": [0, 0, 0], "rotate_deg": [0, 0, 30]}}
    m = build_mesh("extrude", args, mods)
    verify_mesh(m)
    assert m.triangle_count == estimate_triangles("extrude", args, mods)

    b = compute_bounds("extrude", args, mods)
    xs = [v[0] for v in m.vertices]
    ys = [v[1] for v in m.vertices]
    assert min(xs) >= b.min[0] - 1e-6 and max(xs) <= b.max[0] + 1e-6
    assert min(ys) >= b.min[1] - 1e-6 and max(ys) <= b.max[1] + 1e-6

    # Exceeding array.count limit -> E_LIMIT before building
    with pytest.raises(GeometryError) as e:
        estimate_triangles("extrude", args, {"array": {"count": 1000}})
    assert e.value.code == "E_LIMIT"


def test_g2_custom_anchor_lookup_order():
    custom = {"mouth": [0.0, 0.0, 0.24], "top": [9.0, 9.0, 9.0]}
    # Standard bbox anchor wins over custom anchor of same name
    assert resolve_anchor("top", (-0.1, -0.1, 0.0), (0.1, 0.1, 0.5), custom) == (0.0, 0.0, 0.5)
    # Custom anchor resolves when not a standard bbox anchor
    assert resolve_anchor("mouth", (-0.1, -0.1, 0.0), (0.1, 0.1, 0.5), custom) == (0.0, 0.0, 0.24)
    # Unknown anchor -> E_UNKNOWN_ANCHOR
    with pytest.raises(ModelError) as e:
        resolve_anchor("nonexistent", (-0.1, -0.1, 0.0), (0.1, 0.1, 0.5), custom)
    assert e.value.code == "E_UNKNOWN_ANCHOR"


def test_g2_all_four_starter_models(tmp_path: Path):
    for name in ("builtin:pedestal", "builtin:bottle", "builtin:device_body", "builtin:gear"):
        spec = resolve_model_name(name, tmp_path)
        inst = compile_model_instance("starter", spec, verify_geometry=True)
        verify_model_geometry(inst)
        assert inst.total_triangles > 0


def test_g2_disk_cache_hit_and_corrupt_rebuild(tmp_path: Path):
    cache = MeshCache(tmp_path / ".engine_cache" / "meshes")
    recipe_hash = "sha256:" + "a" * 64
    calls = 0

    def _build():
        nonlocal calls
        calls += 1
        return build_mesh("rounded_box", {"size": [0.2, 0.2, 0.2], "radius": 0.02, "fillet_segments": 4})

    m1, hit1 = cache.get_or_build(recipe_hash, KERNEL_VERSION, _build)
    assert not hit1 and calls == 1

    m2, hit2 = cache.get_or_build(recipe_hash, KERNEL_VERSION, _build)
    assert hit2 and calls == 1
    assert mesh_digest(m1) == mesh_digest(m2)

    # Corrupt cache file -> must rebuild cleanly
    cache_file = cache.path_for(recipe_hash, KERNEL_VERSION)
    cache_file.write_bytes(b"corrupt-gzip-data")
    m3, hit3 = cache.get_or_build(recipe_hash, KERNEL_VERSION, _build)
    assert not hit3 and calls == 2
    assert mesh_digest(m3) == mesh_digest(m1)
