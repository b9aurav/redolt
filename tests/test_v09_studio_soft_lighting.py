"""Task 3 (v0.9) tests: studio_soft area lighting, light_area feature, EEVEE multi-view luminance & shadow softness."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from engine_core.cli import main as cli_main
from engine_core.compile import compile_file, compile_text
from test_h0_look_quality import _decode_png_rgb, _mean_rec709_luminance
from test_m1_executor import BLENDER_SRC, _run_blender_expr, requires_blender
from test_p0_golden_images import GOLDEN_PIXEL_MEAN_TOLERANCE, _mean_normalized_pixel_diff

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures"
GOLDEN_PNG = REPO_ROOT / "tests" / "golden_images" / "studio_soft_showcase.png"


def test_v09_studio_soft_ir_and_light_area_feature() -> None:
    out_soft = compile_text(
        """
video: {length: 1s, fps: 24, size: 320x240, quality: low}
objects:
  box: {parts: {b: {shape: box, size: [0.4, 0.4, 0.2]}}}
scene: {light: studio_soft}
output: out.mp4
"""
    )
    assert out_soft.ir.ir_version == "0.2.0"
    assert "light_area" in out_soft.ir.features
    lights = out_soft.ir.lights
    assert len(lights) == 3
    assert all(lt.preset == "studio_soft" and lt.type == "AREA" for lt in lights)
    assert all(lt.location is not None and lt.size_m is not None and lt.shape is not None for lt in lights)
    key_e = lights[0].energy
    fill_e = lights[1].energy
    assert fill_e / key_e == pytest.approx(0.3, abs=1e-4)

    # Existing `studio` preset remains unchanged and omits light_area
    out_hard = compile_text(
        """
video: {length: 1s, fps: 24, size: 320x240, quality: low}
objects:
  box: {parts: {b: {shape: box, size: [0.4, 0.4, 0.2]}}}
scene: {light: studio}
output: out.mp4
"""
    )
    assert "light_area" not in out_hard.ir.features
    assert all(lt.type == "SUN" and lt.size_m is None and lt.location is None for lt in out_hard.ir.lights)

    # Disallow studio_soft if target capability lacks light_area
    from unittest import mock
    from engine_core.errors import Stage1Error

    caps = json.loads((REPO_ROOT / "capabilities" / "blender.json").read_text(encoding="utf-8"))
    caps_no_area = dict(caps)
    caps_no_area["features"] = [f for f in caps["features"] if f != "light_area"]
    with mock.patch("engine_core.emit.get_capabilities", return_value=caps_no_area):
        with pytest.raises(Stage1Error) as exc_cap:
            compile_text(
                """
video: {length: 1s, fps: 24, size: 320x240, quality: low}
objects:
  box: {parts: {b: {shape: box, size: [0.4, 0.4, 0.2]}}}
scene: {light: studio_soft}
output: out.mp4
"""
            )
    assert exc_cap.value.items[0].code == "E_UNSUPPORTED_BY_TARGET"


@requires_blender
def test_v09_blender_area_lights_and_golden_preview_match(tmp_path: Path) -> None:
    scene_yaml = FIXTURES_DIR / "studio_soft_showcase.yaml"
    compiled = compile_file(scene_yaml, project_root=FIXTURES_DIR)
    ir_path = tmp_path / "soft_ir.json"
    ir_path.write_text(compiled.ir_json, encoding="utf-8")

    inspect_code = f"""
import sys, json
sys.path.insert(0, {str(BLENDER_SRC)!r})
import bpy
from engine_blender.build.scene_setup import build_scene_from_ir

ir = json.loads(open({str(ir_path)!r}, 'r', encoding='utf-8').read())
bpy.ops.wm.read_factory_settings(use_empty=True)
build_scene_from_ir(ir, greybox=False)

area_objs = [o for o in bpy.data.objects if o.type == 'LIGHT' and o.data.type == 'AREA']
assert len(area_objs) == 3, len(area_objs)
for obj, spec in zip(area_objs, ir['lights']):
    assert obj.data.shape == spec['shape']
    assert abs(obj.data.size - spec['size_m']) < 1e-4
    assert abs(obj.data.energy - spec['energy']) < 1e-3
    assert tuple(round(v, 4) for v in obj.location) == tuple(round(v, 4) for v in spec['location'])
print('AREA_LIGHTS_OK')
"""
    res = _run_blender_expr(inspect_code)
    assert res.returncode == 0, f"Area light inspect failed:\n{res.stdout}\n{res.stderr}"
    assert "AREA_LIGHTS_OK" in res.stdout

    # Golden image parity check on committed studio_soft_showcase.yaml
    out_dir = tmp_path / "golden_check"
    rc = cli_main(["preview", str(scene_yaml), "--frame", "0", "--out", str(out_dir)])
    assert rc == 0
    rendered = sorted(out_dir.rglob("frame_000000.png"))[0]
    diff = _mean_normalized_pixel_diff(rendered, GOLDEN_PNG)
    assert diff <= GOLDEN_PIXEL_MEAN_TOLERANCE, f"diff={diff:.4f} exceeded tolerance"


def _plinth_shadow_max_edge_jump(png_path: Path) -> float:
    w, h, px = _decode_png_rgb(png_path)
    max_jump = 0.0
    for y in range(int(0.58 * h), int(0.67 * h)):
        row = []
        for x in range(int(0.26 * w), int(0.45 * w)):
            idx = (y * w + x) * 3
            luma = (0.2126 * px[idx] + 0.7152 * px[idx + 1] + 0.0722 * px[idx + 2]) / 255.0
            row.append(luma)
        step = max(abs(row[i + 1] - row[i]) for i in range(len(row) - 1))
        if step > max_jump:
            max_jump = step
    return max_jump


@requires_blender
def test_v09_studio_soft_views_luminance_and_shadow_softness(tmp_path: Path) -> None:
    soft_yaml = FIXTURES_DIR / "studio_soft_showcase.yaml"
    soft_out = tmp_path / "soft_views"
    rc_soft = cli_main(
        [
            "preview",
            str(soft_yaml),
            "--views",
            "front,back,left,right,three_quarter",
            "--frame",
            "0",
            "--out",
            str(soft_out),
        ]
    )
    assert rc_soft == 0

    lumas: dict[str, float] = {}
    for view in ("front", "back", "left", "right", "three_quarter"):
        png = soft_out / "views" / view / "frame_000000.png"
        assert png.is_file()
        _, _, mean_l = _mean_rec709_luminance(png)
        lumas[view] = mean_l
        # Provisional per-view luminance floor: 0.10
        assert mean_l >= 0.10, f"view '{view}' mean luminance {mean_l:.4f} below floor 0.10"

    # Back view >= 35% of front view luminance
    assert lumas["back"] >= 0.35 * lumas["front"], (
        f"back={lumas['back']:.4f} < 0.35 * front={lumas['front']:.4f}"
    )

    # Compare shadow edge gradient softness against `studio`
    hard_yaml = tmp_path / "studio_hard.yaml"
    hard_yaml.write_text(
        soft_yaml.read_text(encoding="utf-8").replace("light: studio_soft", "light: studio"),
        encoding="utf-8",
    )
    hard_out = tmp_path / "hard_views"
    rc_hard = cli_main(
        [
            "preview",
            str(hard_yaml),
            "--views",
            "front",
            "--frame",
            "0",
            "--out",
            str(hard_out),
        ]
    )
    assert rc_hard == 0

    soft_jump = _plinth_shadow_max_edge_jump(soft_out / "views" / "front" / "frame_000000.png")
    hard_jump = _plinth_shadow_max_edge_jump(hard_out / "views" / "front" / "frame_000000.png")
    assert soft_jump < 0.5 * hard_jump, f"soft_jump={soft_jump:.4f} not clearly softer than hard_jump={hard_jump:.4f}"
