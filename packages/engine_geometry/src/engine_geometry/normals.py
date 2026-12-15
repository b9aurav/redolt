from __future__ import annotations

import math

from .types import Tri, Vec3, clean_vec3


def _sub(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _cross(a: Vec3, b: Vec3) -> Vec3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _dot(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _normalize(v: Vec3) -> Vec3:
    mag = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    if mag <= 1e-12:
        return (0.0, 0.0, 1.0)
    return (v[0] / mag, v[1] / mag, v[2] / mag)


def compute_corner_normals(
    vertices: tuple[Vec3, ...],
    faces: tuple[Tri, ...],
    crease_deg: float = 30.0,
) -> tuple[Vec3, ...]:
    """Compute per-face-corner normals, smoothing faces meeting below crease_deg."""
    cos_thresh = math.cos(math.radians(crease_deg))

    face_normals: list[Vec3] = []
    vert_to_faces: list[list[int]] = [[] for _ in range(len(vertices))]

    for fi, (i0, i1, i2) in enumerate(faces):
        fn = _normalize(_cross(_sub(vertices[i1], vertices[i0]), _sub(vertices[i2], vertices[i0])))
        face_normals.append(fn)
        vert_to_faces[i0].append(fi)
        vert_to_faces[i1].append(fi)
        vert_to_faces[i2].append(fi)

    corner_normals: list[Vec3] = []
    for fi, tri in enumerate(faces):
        fn = face_normals[fi]
        for vi in tri:
            sx, sy, sz = 0.0, 0.0, 0.0
            for adj_fi in vert_to_faces[vi]:
                afn = face_normals[adj_fi]
                if _dot(fn, afn) >= cos_thresh - 1e-9:
                    sx += afn[0]
                    sy += afn[1]
                    sz += afn[2]
            corner_normals.append(clean_vec3(_normalize((sx, sy, sz))))

    return tuple(corner_normals)
