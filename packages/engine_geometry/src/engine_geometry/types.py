from __future__ import annotations

from dataclasses import dataclass

Vec3 = tuple[float, float, float]
Tri = tuple[int, int, int]


class GeometryError(ValueError):
    """Raised on invalid geometry arguments or topology verification failure."""

    def __init__(self, code: str, message: str, hint: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint


@dataclass(frozen=True)
class Bounds:
    min: Vec3
    max: Vec3


@dataclass(frozen=True)
class MeshData:
    vertices: tuple[Vec3, ...]
    faces: tuple[Tri, ...]
    corner_normals: tuple[Vec3, ...]  # len == 3 * len(faces), aligned to faces

    @property
    def triangle_count(self) -> int:
        return len(self.faces)


def clean_float(v: float, decimals: int = 7) -> float:
    r = round(float(v), decimals)
    return 0.0 if r == 0.0 else r


def clean_vec3(v: Vec3, decimals: int = 7) -> Vec3:
    return (
        clean_float(v[0], decimals),
        clean_float(v[1], decimals),
        clean_float(v[2], decimals),
    )
