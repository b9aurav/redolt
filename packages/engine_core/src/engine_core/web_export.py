"""Stage 1 web preview bundle exporter and `EMSH` v1 binary mesh packer (Section 31)."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import struct
from typing import Any

from engine_geometry import GeometryError, MeshCache, MeshData, build_mesh, verify_mesh
from engine_geometry.types import clean_vec3

from .compile import CompileOutput, compile_file, compile_text
from .errors import SourceLocation, Stage1Diagnostic, Stage1Error
from .models import ModelError, load_model_file

EMSH_MAGIC = b"EMSH"
EMSH_VERSION = 1
_EMSH_HEADER = struct.Struct("<4sIII")


def emsh_filename(recipe_hash: str) -> str:
    """Returns a cross-platform filesystem-safe `.emsh` filename for `recipe_hash`."""
    safe = recipe_hash.replace(":", "_").replace("/", "_").replace("\\", "_")
    return f"{safe}.emsh"


def _default_player_dist_dir() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        cand = parent / "packages" / "engine_three" / "dist"
        if cand.is_dir():
            return cand
    root = here.parents[4] if len(here.parents) > 4 else here.parents[-1]
    return root / "packages" / "engine_three" / "dist"


def split_and_pack_emsh(mesh: MeshData) -> bytes:
    """Packs `MeshData` into little-endian `EMSH` v1 binary format, splitting diverging corner normals.

    Header (16 bytes):
      - magic[4]: b"EMSH"
      - uint32 version: 1
      - uint32 vertex_count (V)
      - uint32 index_count (3 * T)
    Payload:
      - positions: float32[3 * V] (canonical Z-up meters)
      - normals:   float32[3 * V] (canonical Z-up unit normals)
      - indices:   uint32[3 * T]  (CCW outward triangle vertex indices)
    """
    if len(mesh.corner_normals) != 3 * len(mesh.faces):
        raise ValueError(
            f"corner_normals length mismatch: expected {3 * len(mesh.faces)}, got {len(mesh.corner_normals)}"
        )

    vert_map: dict[tuple[int, tuple[float, float, float]], int] = {}
    positions: list[float] = []
    normals: list[float] = []
    indices: list[int] = []

    for fi, tri in enumerate(mesh.faces):
        base = 3 * fi
        for corner_offset in range(3):
            vi = int(tri[corner_offset])
            vx, vy, vz = mesh.vertices[vi]
            nx, ny, nz = clean_vec3(mesh.corner_normals[base + corner_offset], decimals=7)
            key = (vi, (nx, ny, nz))
            split_idx = vert_map.get(key)
            if split_idx is None:
                split_idx = len(positions) // 3
                vert_map[key] = split_idx
                positions.extend((float(vx), float(vy), float(vz)))
                normals.extend((float(nx), float(ny), float(nz)))
            indices.append(split_idx)

    vertex_count = len(positions) // 3
    index_count = len(indices)
    header = _EMSH_HEADER.pack(EMSH_MAGIC, EMSH_VERSION, vertex_count, index_count)
    pos_bytes = struct.pack(f"<{len(positions)}f", *positions) if positions else b""
    norm_bytes = struct.pack(f"<{len(normals)}f", *normals) if normals else b""
    idx_bytes = struct.pack(f"<{len(indices)}I", *indices) if indices else b""
    return header + pos_bytes + norm_bytes + idx_bytes


def read_emsh(data: bytes) -> dict[str, Any]:
    """Decodes an `EMSH` v1 binary buffer into vertices, normals, and triangle indices."""
    if len(data) < _EMSH_HEADER.size:
        raise ValueError(f"EMSH buffer too short: {len(data)} bytes")
    magic, version, vertex_count, index_count = _EMSH_HEADER.unpack_from(data, 0)
    if magic != EMSH_MAGIC:
        raise ValueError(f"Invalid EMSH magic: {magic!r}")
    if version != EMSH_VERSION:
        raise ValueError(f"Unsupported EMSH version: {version}")
    if index_count % 3 != 0:
        raise ValueError(f"Invalid EMSH index_count {index_count}: must be divisible by 3")

    expected_len = _EMSH_HEADER.size + (vertex_count * 3 * 4) * 2 + (index_count * 4)
    if len(data) != expected_len:
        raise ValueError(f"EMSH size mismatch: expected {expected_len} bytes, got {len(data)}")

    offset = _EMSH_HEADER.size
    pos_floats = struct.unpack_from(f"<{vertex_count * 3}f", data, offset) if vertex_count else ()
    offset += vertex_count * 3 * 4
    norm_floats = struct.unpack_from(f"<{vertex_count * 3}f", data, offset) if vertex_count else ()
    offset += vertex_count * 3 * 4
    idx_ints = struct.unpack_from(f"<{index_count}I", data, offset) if index_count else ()

    positions = [(pos_floats[i], pos_floats[i + 1], pos_floats[i + 2]) for i in range(0, len(pos_floats), 3)]
    normals = [(norm_floats[i], norm_floats[i + 1], norm_floats[i + 2]) for i in range(0, len(norm_floats), 3)]
    faces = [(idx_ints[i], idx_ints[i + 1], idx_ints[i + 2]) for i in range(0, len(idx_ints), 3)]
    return {
        "version": version,
        "vertex_count": vertex_count,
        "index_count": index_count,
        "positions": positions,
        "normals": normals,
        "faces": faces,
    }


@dataclass(frozen=True)
class WebExportResult:
    """Outputs and metadata produced by `export_web_bundle`."""

    out_dir: Path
    ir_path: Path
    mesh_files: dict[str, Path]
    compiled: CompileOutput


def _is_model_yaml_path(p: Path) -> bool:
    name = p.name.lower()
    return name.endswith(".model.yaml") or name.endswith(".model.yml")


def _compile_for_web(
    cfg_path: Path,
    root_path: Path,
    *,
    target: str,
    approx: bool,
) -> CompileOutput:
    if not _is_model_yaml_path(cfg_path):
        return compile_file(
            cfg_path,
            project_root=root_path,
            target=target,
            allow_preview_approximations=approx,
        )

    rel_model = cfg_path.resolve().relative_to(root_path.resolve()).as_posix()
    try:
        spec = load_model_file(rel_model, project_root=root_path)
    except ModelError as exc:
        loc = SourceLocation(file=rel_model, line=1, column=1, yaml_path="<root>")
        msg = f"{exc.message} ({exc.hint})" if exc.hint else exc.message
        raise Stage1Error([Stage1Diagnostic(exc.code, msg, loc)]) from exc

    model_name = str(spec["model"])
    wrapper_yaml = (
        "video: {length: 1s, fps: 24, size: 1280x720, quality: low, seed: 1}\n"
        "import:\n"
        f"  - {rel_model}\n"
        "objects:\n"
        "  preview_model:\n"
        f"    use: {model_name}\n"
        "    position: center\n"
        "scene:\n"
        '  floor: {color: "#1B1E24"}\n'
        '  background: "#20252C"\n'
        "  light: studio_soft\n"
        "camera: {view: three_quarter, shot: medium, fit: box, look_at: preview_model}\n"
        "output: preview.mp4\n"
    )
    return compile_text(
        wrapper_yaml,
        file_label=rel_model,
        target=target,
        project_root=root_path,
        allow_preview_approximations=approx,
    )


def export_web_bundle(
    config_path: str | Path,
    out_dir: str | Path,
    *,
    project_root: str | Path | None = None,
    target: str = "threejs",
    player_dist_dir: Path | None = None,
    include_player: bool = True,
    approx: bool = False,
) -> WebExportResult:
    """Compiles `config_path` for `target` and emits a static web preview bundle to `out_dir`."""
    cfg_path = Path(config_path)
    root_path = Path(project_root).resolve() if project_root is not None else cfg_path.resolve().parent
    dest_dir = Path(out_dir).resolve()

    compiled = _compile_for_web(cfg_path, root_path, target=target, approx=approx)
    ir_dict = json.loads(compiled.ir_json)

    mesh_cache = MeshCache(root_path / ".engine_cache" / "meshes")
    built_meshes: dict[str, bytes] = {}
    asset_copies: list[tuple[Path, str]] = []
    diags: list[Stage1Diagnostic] = []

    root_real = os.path.realpath(str(root_path))
    assets_by_id = {a["id"]: a for a in ir_dict.get("assets", []) if isinstance(a, dict) and "id" in a}
    copied_asset_ids: set[str] = set()

    for node in ir_dict.get("objects", []):
        geom = node.get("geometry") or {}
        kind = geom.get("kind")
        if kind in ("asset", "decal"):
            aid = str(geom.get("asset_id") or "")
            asset_entry = assets_by_id.get(aid)
            if asset_entry is None or aid in copied_asset_ids:
                continue
            copied_asset_ids.add(aid)
            rel_path = str(asset_entry.get("path") or "")
            ext = Path(rel_path).suffix.lower()
            src = node.get("src") or {}
            loc = SourceLocation(
                file=str(src.get("file", cfg_path)),
                line=int(src.get("line", 1)),
                column=int(src.get("column", 1)),
                yaml_path=str(src.get("yaml_path", node.get("id", "<node>"))),
            )
            allowed_exts = (".glb", ".gltf") if kind == "asset" else (".png", ".jpg", ".jpeg")
            if ext not in allowed_exts:
                diags.append(
                    Stage1Diagnostic(
                        "E_UNSUPPORTED_BY_TARGET",
                        f"Target '{target}' only supports {'/'.join(allowed_exts)} {kind}s, got '{rel_path}'",
                        loc,
                    )
                )
                continue
            if not rel_path or os.path.isabs(rel_path) or "\\" in rel_path or ".." in rel_path.split("/"):
                diags.append(Stage1Diagnostic("E_PATH_ESCAPE", f"Invalid asset path '{rel_path}'", loc))
                continue
            src_real = os.path.realpath(os.path.join(root_real, rel_path))
            if os.path.commonpath([root_real, src_real]) != root_real or not os.path.isfile(src_real):
                diags.append(Stage1Diagnostic("E_ASSET_MISSING", f"Asset file missing: '{rel_path}'", loc))
                continue
            asset_copies.append((Path(src_real), rel_path))
            continue

        if kind != "mesh_recipe":
            continue
        recipe_hash = str(geom.get("recipe_hash") or "")
        if not recipe_hash or recipe_hash in built_meshes:
            continue
        try:
            mesh_data, _ = mesh_cache.get_or_build(
                recipe_hash,
                str(geom.get("kernel_version", "0.1.0")),
                lambda g=geom: _build_and_verify_mesh(g),
            )
            built_meshes[recipe_hash] = split_and_pack_emsh(mesh_data)
        except GeometryError as exc:
            src = node.get("src") or {}
            loc = SourceLocation(
                file=str(src.get("file", cfg_path)),
                line=int(src.get("line", 1)),
                column=int(src.get("column", 1)),
                yaml_path=str(src.get("yaml_path", node.get("id", "<node>"))),
            )
            msg = f"{exc.message} ({exc.hint})" if exc.hint else exc.message
            diags.append(Stage1Diagnostic(exc.code, msg, loc))

    if diags:
        raise Stage1Error(diags)

    dest_dir.mkdir(parents=True, exist_ok=True)
    if include_player:
        dist_dir = player_dist_dir if player_dist_dir is not None else _default_player_dist_dir()
        if not dist_dir.is_dir():
            raise FileNotFoundError(
                f"Built web player assets not found at '{dist_dir}'. Build packages/engine_three first."
            )
        for item in sorted(dist_dir.iterdir()):
            target_item = dest_dir / item.name
            if item.is_dir():
                if target_item.exists():
                    shutil.rmtree(target_item)
                shutil.copytree(item, target_item)
            else:
                shutil.copy2(item, target_item)

    ir_path = dest_dir / "scene_ir.json"
    ir_path.write_text(compiled.ir_json, encoding="utf-8", newline="\n")

    mesh_files: dict[str, Path] = {}
    if built_meshes:
        meshes_dir = dest_dir / "meshes"
        meshes_dir.mkdir(parents=True, exist_ok=True)
        legacy_ads = meshes_dir / "sha256"
        if legacy_ads.is_file() and legacy_ads.stat().st_size == 0:
            legacy_ads.unlink()
        for recipe_hash, payload in sorted(built_meshes.items()):
            mesh_path = meshes_dir / emsh_filename(recipe_hash)
            mesh_path.write_bytes(payload)
            mesh_files[recipe_hash] = mesh_path

    for src_asset, rel_path in asset_copies:
        dst_asset = (dest_dir / rel_path).resolve()
        if os.path.commonpath([str(dest_dir), str(dst_asset)]) != str(dest_dir):
            raise ValueError(f"Asset export path escapes output directory: {rel_path}")
        dst_asset.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_asset, dst_asset)

    return WebExportResult(
        out_dir=dest_dir,
        ir_path=ir_path,
        mesh_files=mesh_files,
        compiled=compiled,
    )


def _build_and_verify_mesh(geom: dict[str, Any]) -> MeshData:
    mesh = build_mesh(geom["op"], geom["args"], geom.get("modifiers"))
    verify_mesh(mesh)
    return mesh
