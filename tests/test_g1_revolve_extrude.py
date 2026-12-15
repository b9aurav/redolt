from pathlib import Path

import pytest
from engine_core.models import (
    ModelError,
    compile_model_instance,
    resolve_model_name,
    verify_model_geometry,
)
from engine_geometry import (
    GeometryError,
    build_mesh,
    compute_bounds,
    estimate_triangles,
    verify_mesh,
)


@pytest.mark.parametrize(
    "op,args",
    [
        (
            "revolve",
            {
                "profile": [[0, 0], [0.035, 0], [0.035, 0.14], [0.012, 0.19], [0.012, 0.24], [0, 0.24]],
                "segments": 32,
                "fillet": 0.004,
                "fillet_segments": 6,
            },
        ),
        (
            "revolve",
            {
                "profile": [[0, 0.05], [0.1, 0.05], [0.08, 0.25], [0, 0.25]],
                "segments": 16,
            },
        ),
        (
            "extrude",
            {
                "profile": [[-0.2, -0.1], [0.2, -0.1], [0.2, 0.1], [-0.2, 0.1]],
                "depth": 0.05,
                "fillet": 0.01,
                "fillet_segments": 4,
            },
        ),
        (
            "extrude",
            {
                "profile": [[-0.5, -0.3], [0.5, -0.3], [0.5, 0.3], [-0.5, 0.3]],
                "holes": [
                    [[-0.35, -0.15], [-0.05, -0.15], [-0.05, 0.15], [-0.35, 0.15]],
                    [[0.1, -0.1], [0.35, -0.1], [0.35, 0.1], [0.1, 0.1]],
                ],
                "depth": 0.04,
                "fillet": 0.01,
                "fillet_segments": 3,
            },
        ),
    ],
)
def test_g1_ops_topology_bounds_and_counts(op, args):
    mesh = build_mesh(op, args)
    verify_mesh(mesh)
    assert mesh.triangle_count == estimate_triangles(op, args)

    expected = compute_bounds(op, args)
    xs = [v[0] for v in mesh.vertices]
    ys = [v[1] for v in mesh.vertices]
    zs = [v[2] for v in mesh.vertices]
    assert (min(xs), min(ys), min(zs)) == pytest.approx(expected.min, abs=1e-6)
    assert (max(xs), max(ys), max(zs)) == pytest.approx(expected.max, abs=1e-6)


def test_g1_builtin_bottle_and_device_body(tmp_path: Path):
    for name in ("builtin:bottle", "builtin:device_body"):
        spec = resolve_model_name(name, tmp_path)
        inst = compile_model_instance("hero", spec, verify_geometry=True)
        verify_model_geometry(inst)
        assert inst.total_triangles > 0


def test_g1_revolve_negative_cases():
    # Negative z -> E_PROFILE
    with pytest.raises(GeometryError) as e:
        build_mesh("revolve", {"profile": [[0, -0.1], [0.1, 0], [0, 0.2]], "segments": 16})
    assert e.value.code == "E_PROFILE"

    # First/last not on axis -> E_PROFILE
    with pytest.raises(GeometryError) as e:
        build_mesh("revolve", {"profile": [[0.1, 0], [0.2, 0.1], [0, 0.2]], "segments": 16})
    assert e.value.code == "E_PROFILE"

    # Fillet too large -> E_PROFILE with hint
    with pytest.raises(GeometryError) as e:
        build_mesh(
            "revolve",
            {"profile": [[0, 0], [0.1, 0], [0.1, 0.02], [0, 0.02]], "segments": 16, "fillet": 0.05},
        )
    assert e.value.code == "E_PROFILE"
    assert e.value.hint is not None


def test_g1_extrude_hole_negative_cases():
    outer = [[-1, -1], [1, -1], [1, 1], [-1, 1]]

    # Hole outside outer -> E_PROFILE
    with pytest.raises(GeometryError) as e:
        build_mesh("extrude", {"profile": outer, "holes": [[[2, 2], [3, 2], [3, 3]]], "depth": 0.1})
    assert e.value.code == "E_PROFILE"

    # Overlapping holes -> E_PROFILE
    h1 = [[-0.5, -0.5], [0.2, -0.5], [0.2, 0.5], [-0.5, 0.5]]
    h2 = [[0.0, -0.5], [0.6, -0.5], [0.6, 0.5], [0.0, 0.5]]
    with pytest.raises(GeometryError) as e:
        build_mesh("extrude", {"profile": outer, "holes": [h1, h2], "depth": 0.1})
    assert e.value.code == "E_PROFILE"

    # Off-center extrude preserves x, y as written
    mesh = build_mesh("extrude", {"profile": [[1, 2], [2, 2], [2, 3], [1, 3]], "depth": 0.5})
    verify_mesh(mesh)
    b = compute_bounds("extrude", {"profile": [[1, 2], [2, 2], [2, 3], [1, 3]], "depth": 0.5})
    assert b.min == (1.0, 2.0, 0.0)
    assert b.max == (2.0, 3.0, 0.5)
