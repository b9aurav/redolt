"""Task 1 (v0.9) tests: fit-to-box camera framing, constants, presets, check --json, and negative checks."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from engine_core.cli import main as cli_main
from engine_core.compile import compile_text
from engine_core.errors import Stage1Error

_VIEW_DIRS: dict[str, tuple[float, float, float]] = {
    "front": (0.0, -1.0, 0.0),
    "back": (0.0, 1.0, 0.0),
    "left": (-1.0, 0.0, 0.0),
    "right": (1.0, 0.0, 0.0),
    "three_quarter": (0.707107, -0.707107, 0.0),
}
_SHOT_FILL = {"close": 0.85, "medium": 0.65, "wide": 0.40}


def _ref_box_fit(
    bmin: tuple[float, float, float],
    bmax: tuple[float, float, float],
    *,
    view: str,
    shot: str,
    width: int,
    height: int,
    fill_override: float | None = None,
    lens_mm: float = 50.0,
    sensor_width_mm: float = 36.0,
    elevation_deg: float = 15.0,
) -> tuple[float, tuple[float, float, float], tuple[float, float, float], float, float]:
    """Independent reference implementation of the Task 1 box-framing equations."""
    tx = 0.5 * (bmin[0] + bmax[0])
    ty = 0.5 * (bmin[1] + bmax[1])
    tz = 0.5 * (bmin[2] + bmax[2])
    t = (tx, ty, tz)

    if view == "top":
        f = (0.0, 0.0, -1.0)
        up_w = (0.0, 1.0, 0.0)
    else:
        dx, dy, dz = _VIEW_DIRS[view]
        el = math.radians(elevation_deg)
        ce, se = math.cos(el), math.sin(el)
        f = (-(dx * ce), -(dy * ce), -(dz * ce + se))
        up_w = (0.0, 0.0, 1.0)

    # r = normalize(f x up_w)
    rx = f[1] * up_w[2] - f[2] * up_w[1]
    ry = f[2] * up_w[0] - f[0] * up_w[2]
    rz = f[0] * up_w[1] - f[1] * up_w[0]
    rm = math.sqrt(rx * rx + ry * ry + rz * rz)
    r = (rx / rm, ry / rm, rz / rm)
    # u = r x f
    u = (
        r[1] * f[2] - r[2] * f[1],
        r[2] * f[0] - r[0] * f[2],
        r[0] * f[1] - r[1] * f[0],
    )

    hfov = 2.0 * math.atan(sensor_width_mm / (2.0 * lens_mm))
    aspect = width / height
    vfov = 2.0 * math.atan(math.tan(hfov / 2.0) / aspect)
    th = math.tan(hfov / 2.0)
    tv = math.tan(vfov / 2.0)
    fill = fill_override if fill_override is not None else _SHOT_FILL[shot]

    corners = [(cx, cy, cz) for cx in (bmin[0], bmax[0]) for cy in (bmin[1], bmax[1]) for cz in (bmin[2], bmax[2])]
    proj: list[tuple[float, float, float]] = []
    d = -1e18
    for cx, cy, cz in corners:
        ox, oy, oz = cx - tx, cy - ty, cz - tz
        xi = ox * r[0] + oy * r[1] + oz * r[2]
        yi = ox * u[0] + oy * u[1] + oz * u[2]
        zi = ox * f[0] + oy * f[1] + oz * f[2]
        proj.append((xi, yi, zi))
        d = max(d, abs(xi) / (fill * th) - zi, abs(yi) / (fill * tv) - zi, -zi + 0.001)

    loc = (tx - d * f[0], ty - d * f[1], tz - d * f[2])
    fx_ach = max(abs(xi) / ((d + zi) * th) for xi, _yi, zi in proj)
    fy_ach = max(abs(yi) / ((d + zi) * tv) for _xi, yi, zi in proj)
    return d, loc, t, fx_ach, fy_ach


@pytest.mark.parametrize("view", ["front", "back", "left", "right", "top", "three_quarter"])
@pytest.mark.parametrize("size_str,wh", [("1280x720", (1280, 720)), ("480x640", (480, 640))])
def test_v09_box_fit_flat_plinth_with_small_object_all_views_and_aspects(
    view: str, size_str: str, wh: tuple[int, int]
) -> None:
    # Flat wide plinth 0.35 x 0.35 x 0.026 with a small object 0.10 x 0.10 x 0.12 on top
    yaml_cfg = f"""
video: {{length: 1s, fps: 24, size: {size_str}, quality: low, seed: 1}}
objects:
  plinth:
    position: center
    parts:
      base: {{shape: box, size: [0.35, 0.35, 0.026]}}
  fig:
    on_top_of: plinth
    parts:
      body: {{shape: box, size: [0.10, 0.10, 0.12]}}
camera: {{view: {view}, shot: medium, fit: box, look_at: plinth}}
output: out.mp4
"""
    out = compile_text(yaml_cfg)
    cam = out.ir.camera
    assert cam is not None

    ref_d, ref_loc, ref_t, ref_fx, ref_fy = _ref_box_fit(
        (-0.175, -0.175, 0.0),
        (0.175, 0.175, 0.146),
        view=view,
        shot="medium",
        width=wh[0],
        height=wh[1],
    )
    info = out.camera_info["main"]
    assert info["fit"] == "box"
    assert info["d"] == pytest.approx(ref_d, abs=1e-6)
    assert info["fill"]["x"] == pytest.approx(ref_fx, abs=1e-6)
    assert info["fill"]["y"] == pytest.approx(ref_fy, abs=1e-6)
    assert max(info["fill"]["x"], info["fill"]["y"]) == pytest.approx(0.65, abs=1e-6)
    assert cam.look_at == pytest.approx(ref_t, abs=1e-6)
    assert cam.location == pytest.approx(ref_loc, abs=1e-6)


@pytest.mark.parametrize("shot,expected_fill", [("close", 0.85), ("medium", 0.65), ("wide", 0.40)])
def test_v09_box_fit_tall_narrow_box_shots_and_custom_fill(shot: str, expected_fill: float) -> None:
    yaml_cfg = f"""
video: {{length: 1s, fps: 24, size: 1280x720, quality: low, seed: 1}}
objects:
  tower:
    position: center
    parts:
      mast: {{shape: box, size: [0.10, 0.10, 1.20]}}
camera: {{view: three_quarter, shot: {shot}, fit: box, look_at: tower}}
output: out.mp4
"""
    out = compile_text(yaml_cfg)
    ref_d, ref_loc, _t, ref_fx, ref_fy = _ref_box_fit(
        (-0.05, -0.05, 0.0),
        (0.05, 0.05, 1.20),
        view="three_quarter",
        shot=shot,
        width=1280,
        height=720,
    )
    info = out.camera_info["main"]
    assert info["d"] == pytest.approx(ref_d, abs=1e-6)
    assert info["fill"]["x"] == pytest.approx(ref_fx, abs=1e-6)
    assert info["fill"]["y"] == pytest.approx(ref_fy, abs=1e-6)
    assert max(ref_fx, ref_fy) == pytest.approx(expected_fill, abs=1e-6)
    assert out.ir.camera is not None
    assert out.ir.camera.location == pytest.approx(ref_loc, abs=1e-6)

    # Custom fill override
    out_custom = compile_text(
        yaml_cfg.replace(f"shot: {shot}, fit: box", f"shot: {shot}, fit: box, fill: 0.78")
    )
    info_c = out_custom.camera_info["main"]
    assert max(info_c["fill"]["x"], info_c["fill"]["y"]) == pytest.approx(0.78, abs=1e-6)


def test_v09_box_fit_camera_presets_and_validation_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # dolly_in uses the computed box-fit d
    yaml_preset = """
video: {length: 2s, fps: 24, size: 1280x720, quality: low, seed: 1}
objects:
  plinth:
    position: center
    parts:
      base: {shape: box, size: [0.35, 0.35, 0.026]}
camera: {view: front, shot: medium, fit: box, fill: 0.70, look_at: plinth}
story:
  - {camera: main, do: dolly_in(0.25), time: 0-2s}
output: out.mp4
"""
    out_p = compile_text(yaml_preset)
    d0 = out_p.camera_info["main"]["d"]
    cam_node = next(n for n in out_p.ir.objects if n.id == "main")
    tgt_node = next(n for n in out_p.ir.objects if n.id == "main.target")
    dx = cam_node.transform.location[0] - tgt_node.transform.location[0]
    dy = cam_node.transform.location[1] - tgt_node.transform.location[1]
    dz = cam_node.transform.location[2] - tgt_node.transform.location[2]
    assert math.sqrt(dx * dx + dy * dy + dz * dz) == pytest.approx(d0, abs=1e-5)

    # engine check --json reports fit, d, and fill per axis
    cfg_file = tmp_path / "check_fit.yaml"
    cfg_file.write_text(yaml_preset, encoding="utf-8")
    rc = cli_main(["check", str(cfg_file), "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert "cameras" in payload
    assert payload["cameras"]["main"]["fit"] == "box"
    assert payload["cameras"]["main"]["d"] == pytest.approx(d0, abs=1e-6)
    assert payload["cameras"]["main"]["fill"]["x"] <= 0.70 + 1e-6
    assert payload["cameras"]["main"]["fill"]["y"] <= 0.70 + 1e-6
    assert max(payload["cameras"]["main"]["fill"]["x"], payload["cameras"]["main"]["fill"]["y"]) == pytest.approx(
        0.70, abs=1e-6
    )

    # E_SCHEMA: fit: box with explicit [x, y, z] look_at
    with pytest.raises(Stage1Error) as exc_xyz:
        compile_text(
            """
video: {length: 1s, fps: 24, size: 640x480, quality: low}
objects:
  b: {parts: {p: {shape: box, size: [1, 1, 1]}}}
camera: {fit: box, look_at: [0, 0, 0]}
output: out.mp4
"""
        )
    assert exc_xyz.value.items[0].code == "E_SCHEMA"

    # E_SCHEMA: fill out of [0.2, 0.95]
    for bad_fill in (0.15, 0.99):
        with pytest.raises(Stage1Error) as exc_fill:
            compile_text(
                f"""
video: {{length: 1s, fps: 24, size: 640x480, quality: low}}
objects:
  b: {{parts: {{p: {{shape: box, size: [1, 1, 1]}}}}}}
camera: {{fit: box, fill: {bad_fill}, look_at: b}}
output: out.mp4
"""
            )
        assert exc_fill.value.items[0].code == "E_SCHEMA"
