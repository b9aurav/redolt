"""M0 tests: IR Pydantic model & JSON Schema validation (Section 6 & Section 15)."""

from __future__ import annotations

import copy
import pytest
from pydantic import ValidationError
from engine_ir import SceneIR, dumps_canonical_ir, get_ir_json_schema, round_ir_float, validate_ir_dict


SECTION_6_EXAMPLE_IR = {
    "ir_version": "0.1.0",
    "producer": {"name": "engine-core", "version": "0.1.0"},
    "source": {"entry": "video.yaml", "sha256": "abc123def456"},
    "canonical": {
        "up": "Z",
        "handedness": "right",
        "unit": "m",
        "angle": "rad",
        "rotation_order": "XYZ",
        "frame_base": 0,
    },
    "seed": 1,
    "video": {"fps": 24, "width": 1920, "height": 1080, "frame_start": 0, "frame_end": 192},
    "assets": [],
    "objects": [
        {
            "id": "table",
            "src": {"file": "video.yaml", "line": 13, "column": 3, "yaml_path": "objects.table"},
            "parent": None,
            "attach": None,
            "pivot": None,
            "geometry": {"kind": "group"},
            "material": None,
            "deform": {},
            "transform": {
                "location": [0, 0, 0],
                "rotation_euler": [0, 0, 0],
                "rotation_order": "XYZ",
                "scale": [1, 1, 1],
            },
        },
        {
            "id": "table.top",
            "src": {"file": "video.yaml", "line": 16, "column": 7, "yaml_path": "objects.table.parts.top"},
            "parent": "table",
            "attach": None,
            "pivot": None,
            "geometry": {"kind": "primitive", "shape": "box", "size": [2, 1, 0.1], "segments": 1},
            "material": {"color": [0.2582, 0.1022, 0.0242, 1.0], "roughness": 0.5, "metallic": 0.0},
            "deform": {},
            "transform": {
                "location": [0, 0, 0.95],
                "rotation_euler": [0, 0, 0],
                "rotation_order": "XYZ",
                "scale": [1, 1, 1],
            },
        },
        {
            "id": "ball",
            "src": {"file": "video.yaml", "line": 17, "column": 3, "yaml_path": "objects.ball"},
            "parent": "table",
            "attach": {"to": "table", "anchor": "top", "mode": "rigid"},
            "pivot": None,
            "geometry": {"kind": "group"},
            "material": None,
            "deform": {},
            "transform": {
                "location": [-0.5, 0, 1.0],
                "rotation_euler": [0, 0, 0],
                "rotation_order": "XYZ",
                "scale": [1, 1, 1],
            },
        },
        {
            "id": "ball.body",
            "src": {"file": "video.yaml", "line": 21, "column": 7, "yaml_path": "objects.ball.parts.body"},
            "parent": "ball",
            "attach": None,
            "pivot": None,
            "geometry": {"kind": "primitive", "shape": "sphere", "size": [0.3, 0.3, 0.3], "segments": 32},
            "material": {"color": [1.0, 0.0, 0.0, 1.0], "roughness": 0.5, "metallic": 0.0},
            "deform": {},
            "transform": {
                "location": [0, 0, 0.15],
                "rotation_euler": [0, 0, 0],
                "rotation_order": "XYZ",
                "scale": [1, 1, 1],
            },
        },
    ],
    "tracks": [
        {
            "id": "t1",
            "src": {"file": "video.yaml", "line": 24, "column": 5, "yaml_path": "story[0]"},
            "target": {"object": "ball", "channel": "location.z"},
            "keys": [
                {"frame": 24, "value": 1.0, "easing": "ease_out"},
                {"frame": 40, "value": 1.8, "easing": "ease_in"},
                {"frame": 56, "value": 1.0, "easing": "ease_out"},
                {"frame": 72, "value": 1.8, "easing": "ease_in"},
                {"frame": 88, "value": 1.0, "easing": "ease_out"},
                {"frame": 104, "value": 1.8, "easing": "ease_in"},
                {"frame": 120, "value": 1.0, "easing": "linear"},
            ],
        }
    ],
    "camera": {"location": [0.0, -5.527647, 2.581128], "look_at": [0.0, 0.0, 1.1], "lens_mm": 50, "sensor_width_mm": 36},
    "lights": [{"preset": "morning", "type": "SUN", "color": [1.0, 0.85, 0.7], "energy": 3.0, "rotation_euler": [0.9, 0.0, 0.6]}],
    "environment": {"floor": {"color": [0.2159, 0.2159, 0.2159, 1.0], "size": 50}, "background": [0.3185, 0.521, 0.7913, 1.0]},
    "audio": [],
    "output": {
        "path": "video.mp4",
        "format": "mp4",
        "frame_start": 0,
        "frame_end": 192,
        "preview": {"engine": "fast", "width": 960, "height": 540, "samples": 16},
        "final": {"engine": "quality", "width": 1920, "height": 1080, "samples": 128},
    },
}


def test_section_6_example_ir_validates() -> None:
    ir = validate_ir_dict(SECTION_6_EXAMPLE_IR)
    assert isinstance(ir, SceneIR)
    assert ir.camera.location == (0.0, -5.527647, 2.581128)
    assert ir.output.path == "video.mp4"
    serialized = dumps_canonical_ir(ir)
    assert '"ir_version": "0.1.0"' in serialized
    schema = get_ir_json_schema()
    assert schema["type"] == "object"


def test_float_rounding_and_negative_zero() -> None:
    assert round_ir_float(-0.0000001) == 0.0
    assert str(round_ir_float(-0.0)) == "0.0"
    assert round_ir_float(2.58112849) == 2.581128


def test_invalid_ir_unknown_channel_fails() -> None:
    bad = copy.deepcopy(SECTION_6_EXAMPLE_IR)
    bad["tracks"][0]["target"]["channel"] = "modifiers.bend"
    with pytest.raises(ValidationError):
        validate_ir_dict(bad)


def test_invalid_ir_parent_attach_mismatch_fails() -> None:
    bad = copy.deepcopy(SECTION_6_EXAMPLE_IR)
    bad["objects"][2]["parent"] = None
    with pytest.raises(ValidationError):
        validate_ir_dict(bad)


def test_invalid_ir_group_with_material_fails() -> None:
    bad = copy.deepcopy(SECTION_6_EXAMPLE_IR)
    bad["objects"][0]["material"] = {"color": [1.0, 1.0, 1.0, 1.0], "roughness": 0.5, "metallic": 0.0}
    with pytest.raises(ValidationError):
        validate_ir_dict(bad)


def test_invalid_ir_non_monotonic_keyframes_fails() -> None:
    bad = copy.deepcopy(SECTION_6_EXAMPLE_IR)
    bad["tracks"][0]["keys"][1]["frame"] = 24
    with pytest.raises(ValidationError):
        validate_ir_dict(bad)


def test_invalid_ir_output_path_escape_fails() -> None:
    bad = copy.deepcopy(SECTION_6_EXAMPLE_IR)
    bad["output"]["path"] = "../escape.mp4"
    with pytest.raises(ValidationError):
        validate_ir_dict(bad)
