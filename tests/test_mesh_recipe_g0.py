from __future__ import annotations

from typing import Any

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "packages" / "engine_blender" / "src"))

import pytest
from engine_blender.build.mesh_recipe import MeshRecipeBuildError, build_mesh_recipe
from engine_core.models import compile_model_instance
from engine_ir.mesh_recipe import MeshRecipeGeometry, validate_custom_anchors


class _FakeMesh:
    def __init__(self, name: str) -> None:
        self.name = name
        self.vertices: list[Any] = []
        self.edges: list[Any] = []
        self.faces: list[Any] = []
        self.custom_normals: list[Any] | None = None
        self.update_calls = 0

    def from_pydata(self, verts: list[Any], edges: list[Any], faces: list[Any]) -> None:
        self.vertices = list(verts)
        self.edges = list(edges)
        self.faces = list(faces)

    def normals_split_custom_set(self, normals: list[Any]) -> None:
        self.custom_normals = list(normals)

    def update(self) -> None:
        self.update_calls += 1


class _FakeObject:
    def __init__(self, name: str, data: _FakeMesh) -> None:
        self.name = name
        self.data = data
        self.location = (0.0, 0.0, 0.0)
        self.rotation_euler = (0.0, 0.0, 0.0)
        self.rotation_mode = "XYZ"
        self.scale = (1.0, 1.0, 1.0)


class _FakeCollection:
    def __init__(self, cls: type) -> None:
        self._cls = cls
        self.created: list[Any] = []

    def new(self, *args: Any) -> Any:
        obj = self._cls(*args)
        self.created.append(obj)
        return obj


class _FakeBpy:
    def __init__(self) -> None:
        self.data = type(
            "Data",
            (),
            {
                "meshes": _FakeCollection(_FakeMesh),
                "objects": _FakeCollection(_FakeObject),
            },
        )()


def _sample_pedestal_spec() -> dict[str, Any]:
    return {
        "model": "pedestal",
        "model_version": "1.0.0",
        "crease_deg": 30,
        "params": {
            "width": {"type": "number", "default": 0.6, "min": 0.1, "max": 3.0},
            "height": {"type": "number", "default": 0.8, "min": 0.1, "max": 3.0},
        },
        "anchors": {"top_surface": [0, 0, "$height"]},
        "parts": {
            "plinth": {
                "op": "rounded_box",
                "size": ["$width", "$width", "$height"],
                "radius": 0.015,
                "fillet_segments": 4,
            }
        },
    }


def test_mesh_recipe_ir_model_validates_compiled_output():
    inst = compile_model_instance("p1", _sample_pedestal_spec())
    geom = MeshRecipeGeometry.model_validate(inst.parts[0].geometry)
    assert geom.kind == "mesh_recipe"
    assert geom.triangles == inst.parts[0].triangles
    assert geom.recipe_hash.startswith("sha256:")

    anchors = validate_custom_anchors(inst.anchors)
    assert anchors == {"top_surface": (0.0, 0.0, 0.8)}


def test_blender_builder_creates_mesh_applies_normals_and_shares_datablock():
    inst = compile_model_instance("p1", _sample_pedestal_spec())
    geom_dict = inst.parts[0].geometry

    fake_bpy = _FakeBpy()
    mesh_cache: dict[str, Any] = {}

    node_a = {
        "id": "p1.plinth",
        "src": {"file": "scene.yaml", "line": 4, "column": 3, "yaml_path": "objects.p1"},
        "geometry": geom_dict,
        "transform": {"location": [0.0, 0.0, 0.0], "rotation_euler": [0.0, 0.0, 0.0], "rotation_order": "XYZ", "scale": [1.0, 1.0, 1.0]},
    }
    node_b = {
        "id": "p2.plinth",
        "src": {"file": "scene.yaml", "line": 5, "column": 3, "yaml_path": "objects.p2"},
        "geometry": geom_dict,
        "transform": {"location": [2.0, 0.0, 0.0], "rotation_euler": [0.0, 0.0, 0.0], "rotation_order": "XYZ", "scale": [1.0, 1.0, 1.0]},
    }

    obj_a = build_mesh_recipe(node_a, mesh_cache=mesh_cache, bpy_module=fake_bpy)
    obj_b = build_mesh_recipe(node_b, mesh_cache=mesh_cache, bpy_module=fake_bpy)

    # Equal recipe_hash shares one mesh datablock
    assert len(fake_bpy.data.meshes.created) == 1
    assert obj_a.data is obj_b.data
    assert len(obj_a.data.faces) == geom_dict["triangles"]
    assert obj_a.data.custom_normals is not None
    assert len(obj_a.data.custom_normals) == 3 * len(obj_a.data.faces)
    assert obj_b.location == (2.0, 0.0, 0.0)


def test_blender_builder_raises_x_mesh_failed_with_src():
    fake_bpy = _FakeBpy()
    bad_node = {
        "id": "bad.part",
        "src": {"file": "scene.yaml", "line": 9, "column": 1, "yaml_path": "objects.bad"},
        "geometry": {
            "kind": "mesh_recipe",
            "op": "unknown_op",
            "args": {},
            "recipe_hash": "sha256:" + "0" * 64,
        },
    }
    with pytest.raises(MeshRecipeBuildError) as exc:
        build_mesh_recipe(bad_node, mesh_cache={}, bpy_module=fake_bpy)
    assert exc.value.code == "X_MESH_FAILED"
    assert exc.value.src == bad_node["src"]
