from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path
from typing import Any

from .types import MeshData, Tri, Vec3


def mesh_digest(mesh: MeshData) -> str:
    """Deterministic SHA-256 digest of a MeshData (coordinates already rounded to 7 decimals)."""
    payload = {
        "vertices": [list(v) for v in mesh.vertices],
        "faces": [list(f) for f in mesh.faces],
        "corner_normals": [list(n) for n in mesh.corner_normals],
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _cache_filename(recipe_hash: str, kernel_version: str) -> str:
    key = f"{recipe_hash}|{kernel_version}".encode("utf-8")
    return hashlib.sha256(key).hexdigest() + ".json.gz"


class MeshCache:
    """Disk cache under .engine_cache/meshes/<hash>.json.gz keyed by (recipe_hash, kernel_version)."""

    def __init__(self, root_dir: Path | str = ".engine_cache/meshes") -> None:
        self.root_dir = Path(root_dir)

    def path_for(self, recipe_hash: str, kernel_version: str) -> Path:
        return self.root_dir / _cache_filename(recipe_hash, kernel_version)

    def get(self, recipe_hash: str, kernel_version: str) -> MeshData | None:
        path = self.path_for(recipe_hash, kernel_version)
        if not path.is_file():
            return None
        try:
            with gzip.open(path, "rt", encoding="utf-8") as fh:
                data = json.load(fh)
            if (
                data.get("recipe_hash") != recipe_hash
                or data.get("kernel_version") != kernel_version
            ):
                return None
            verts: tuple[Vec3, ...] = tuple((float(v[0]), float(v[1]), float(v[2])) for v in data["vertices"])
            faces: tuple[Tri, ...] = tuple((int(f[0]), int(f[1]), int(f[2])) for f in data["faces"])
            normals: tuple[Vec3, ...] = tuple((float(n[0]), float(n[1]), float(n[2])) for n in data["corner_normals"])
            mesh = MeshData(vertices=verts, faces=faces, corner_normals=normals)
            if data.get("digest") != mesh_digest(mesh):
                return None
            return mesh
        except Exception:
            return None

    def put(self, recipe_hash: str, kernel_version: str, mesh: MeshData) -> Path:
        self.root_dir.mkdir(parents=True, exist_ok=True)
        path = self.path_for(recipe_hash, kernel_version)
        payload: dict[str, Any] = {
            "recipe_hash": recipe_hash,
            "kernel_version": kernel_version,
            "digest": mesh_digest(mesh),
            "vertices": [list(v) for v in mesh.vertices],
            "faces": [list(f) for f in mesh.faces],
            "corner_normals": [list(n) for n in mesh.corner_normals],
        }
        tmp_path = path.with_suffix(".tmp")
        with gzip.open(tmp_path, "wt", encoding="utf-8") as fh:
            json.dump(payload, fh, sort_keys=True, separators=(",", ":"))
        tmp_path.replace(path)
        return path

    def get_or_build(
        self,
        recipe_hash: str,
        kernel_version: str,
        builder: Any,
    ) -> tuple[MeshData, bool]:
        """Return (mesh, cache_hit). Rebuilds automatically on miss or corruption."""
        cached = self.get(recipe_hash, kernel_version)
        if cached is not None:
            return cached, True
        mesh = builder()
        self.put(recipe_hash, kernel_version, mesh)
        return mesh, False
