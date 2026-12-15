from __future__ import annotations

from collections import Counter, defaultdict, deque

from .types import GeometryError, MeshData


def _tri_area2(v0: tuple[float, float, float], v1: tuple[float, float, float], v2: tuple[float, float, float]) -> float:
    ax, ay, az = v1[0] - v0[0], v1[1] - v0[1], v1[2] - v0[2]
    bx, by, bz = v2[0] - v0[0], v2[1] - v0[1], v2[2] - v0[2]
    cx, cy, cz = ay * bz - az * by, az * bx - ax * bz, ax * by - ay * bx
    return cx * cx + cy * cy + cz * cz


def _signed_tet_vol6(v0: tuple[float, float, float], v1: tuple[float, float, float], v2: tuple[float, float, float]) -> float:
    return (
        v0[0] * (v1[1] * v2[2] - v1[2] * v2[1])
        + v0[1] * (v1[2] * v2[0] - v1[0] * v2[2])
        + v0[2] * (v1[0] * v2[1] - v1[1] * v2[0])
    )


def verify_mesh(mesh: MeshData) -> None:
    """Verify closed, manifold, non-degenerate, outward-facing shell(s)."""
    if not mesh.faces:
        raise GeometryError("E_GEOMETRY", "mesh has no faces")
    if len(mesh.corner_normals) != 3 * len(mesh.faces):
        raise GeometryError("E_GEOMETRY", "corner_normals length mismatch")

    directed: Counter[tuple[int, int]] = Counter()
    undirected: Counter[tuple[int, int]] = Counter()
    edge_faces: dict[tuple[int, int], list[int]] = defaultdict(list)

    for fi, (i0, i1, i2) in enumerate(mesh.faces):
        if len({i0, i1, i2}) < 3:
            raise GeometryError("E_GEOMETRY", f"degenerate face {fi} with duplicate vertex index")
        if _tri_area2(mesh.vertices[i0], mesh.vertices[i1], mesh.vertices[i2]) <= 1e-20:
            raise GeometryError("E_GEOMETRY", f"zero-area face {fi}")
        for a, b in ((i0, i1), (i1, i2), (i2, i0)):
            directed[(a, b)] += 1
            ek = (a, b) if a < b else (b, a)
            undirected[ek] += 1
            edge_faces[ek].append(fi)

    for ek, count in undirected.items():
        if count != 2:
            raise GeometryError("E_GEOMETRY", f"non-manifold or open edge {ek} (incident faces={count})")
        a, b = ek
        if directed[(a, b)] != 1 or directed[(b, a)] != 1:
            raise GeometryError("E_GEOMETRY", f"inconsistent winding across edge {ek}")

    # Positive signed volume per connected shell
    visited = [False] * len(mesh.faces)
    for start in range(len(mesh.faces)):
        if visited[start]:
            continue
        q = deque([start])
        visited[start] = True
        vol6 = 0.0
        while q:
            fi = q.popleft()
            i0, i1, i2 = mesh.faces[fi]
            vol6 += _signed_tet_vol6(mesh.vertices[i0], mesh.vertices[i1], mesh.vertices[i2])
            for a, b in ((i0, i1), (i1, i2), (i2, i0)):
                ek = (a, b) if a < b else (b, a)
                for nxt in edge_faces[ek]:
                    if not visited[nxt]:
                        visited[nxt] = True
                        q.append(nxt)
        if vol6 <= 0.0:
            raise GeometryError("E_GEOMETRY", "inverted shell (non-positive signed volume)")
