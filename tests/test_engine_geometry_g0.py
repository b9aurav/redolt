import pytest
from engine_geometry import (
    GeometryError,
    MeshData,
    build_mesh,
    compute_bounds,
    estimate_triangles,
    verify_mesh,
)


@pytest.mark.parametrize(
    "op,args",
    [
        ("rounded_box", {"size": [1.0, 0.5, 0.2], "radius": 0.0}),
        ("rounded_box", {"size": [1.0, 0.5, 0.2], "radius": 0.05, "fillet_segments": 4}),
        ("rounded_box", {"size": [0.4, 0.4, 0.4], "radius": 0.2, "fillet_segments": 6}),
        ("cylinder", {"radius": 0.1, "height": 0.5, "segments": 24}),
        ("cylinder", {"radius": 0.1, "height": 0.5, "segments": 5}),
        ("cylinder", {"radius": 0.1, "height": 0.5, "segments": 24, "cap_bevel": {"width": 0.02, "segments": 3}}),
        ("cylinder", {"radius": 0.1, "height": 0.2, "segments": 24, "cap_bevel": {"width": 0.05, "segments": 2}}),
        ("cone", {"radius": 0.2, "height": 0.6, "segments": 20}),
        ("cone", {"radius": 0.2, "height": 0.6, "segments": 3}),
        ("cone", {"radius": 0.2, "top_radius": 0.1, "height": 0.6, "segments": 20, "cap_bevel": {"width": 0.02, "segments": 2}}),
    ],
)
def test_g0_ops_topology_bounds_and_counts(op, args):
    mesh = build_mesh(op, args)
    verify_mesh(mesh)
    assert mesh.triangle_count == estimate_triangles(op, args)

    expected = compute_bounds(op, args)
    xs = [v[0] for v in mesh.vertices]
    ys = [v[1] for v in mesh.vertices]
    zs = [v[2] for v in mesh.vertices]
    assert (min(xs), min(ys), min(zs)) == pytest.approx(expected.min, abs=1e-6)
    assert (max(xs), max(ys), max(zs)) == pytest.approx(expected.max, abs=1e-6)


def test_g0_invalid_radius_raises():
    with pytest.raises(GeometryError) as exc:
        build_mesh("rounded_box", {"size": [1.0, 1.0, 0.2], "radius": 0.2})
    assert exc.value.code == "E_PROFILE"


def test_g0_unknown_op_raises():
    with pytest.raises(GeometryError) as exc:
        build_mesh("torus", {})
    assert exc.value.code == "E_UNKNOWN_OP"


def test_g0_verify_rejects_inverted_mesh():
    mesh = build_mesh("rounded_box", {"size": [1.0, 1.0, 1.0], "radius": 0.0})
    inverted_faces = tuple((a, c, b) for a, b, c in mesh.faces)
    bad = MeshData(vertices=mesh.vertices, faces=inverted_faces, corner_normals=mesh.corner_normals)
    with pytest.raises(GeometryError) as exc:
        verify_mesh(bad)
    assert exc.value.code == "E_GEOMETRY"
