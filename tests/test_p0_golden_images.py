"""P0 benchmark golden IR verification and single-frame CPU golden-image tests (Sections 14, 15.1, 21)."""

from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import struct
import subprocess
import zlib

import pytest

from engine_core.cli import main as cli_main
from engine_core.compile import compile_file
from test_m1_executor import BLENDER_BIN, requires_blender
from test_m2_stage1 import _assert_ir_approx_equal

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLES_DIR = REPO_ROOT / "examples"
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures"
GOLDEN_IMAGES_DIR = REPO_ROOT / "tests" / "golden_images"


def _resolve_benchmark_yaml(scene_name: str) -> Path:
    ex_path = EXAMPLES_DIR / f"{scene_name}.yaml"
    return ex_path if ex_path.is_file() else (FIXTURES_DIR / f"{scene_name}.yaml")

BENCHMARK_SCENES: tuple[str, ...] = (
    "stage_test",
    "rocket_launch",
    "glb_test",
    "pbr_showcase",
    "zen_courtyard",
)

# Provisional normalized [0.0, 1.0] mean per-channel pixel tolerance across CPU drivers
GOLDEN_PIXEL_MEAN_TOLERANCE: float = 0.03
REFERENCE_BLENDER_VERSION: tuple[int, int] = (5, 3)


def _parse_blender_major_minor(version_output: str) -> tuple[int, int] | None:
    """Extracts `(major, minor)` from `blender --version` stdout."""
    m = re.search(r"\bBlender\s+(\d+)\.(\d+)", version_output)
    return (int(m.group(1)), int(m.group(2))) if m else None


def _paeth_predictor(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _decode_png_rgb(png_path: Path) -> tuple[int, int, bytearray]:
    """Decodes an 8-bit RGB/RGBA PNG into flat RGB bytes using only the standard library."""
    raw = png_path.read_bytes()
    assert raw[:8] == b"\x89PNG\r\n\x1a\n", f"Not a valid PNG: {png_path}"
    pos = 8
    width = height = bit_depth = color_type = 0
    idat_chunks: list[bytes] = []

    while pos < len(raw):
        length = struct.unpack(">I", raw[pos : pos + 4])[0]
        ctype = raw[pos + 4 : pos + 8]
        chunk_data = raw[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            width, height, bit_depth, color_type, _comp, _filt, _interlace = struct.unpack(">IIBBBBB", chunk_data)
        elif ctype == b"IDAT":
            idat_chunks.append(chunk_data)
        elif ctype == b"IEND":
            break

    assert bit_depth == 8 and color_type in (2, 6), f"Unsupported PNG format bit_depth={bit_depth}, color_type={color_type}"
    channels = 3 if color_type == 2 else 4
    stride = width * channels
    decompressed = zlib.decompress(b"".join(idat_chunks))

    rgb_out = bytearray(width * height * 3)
    prev_row = bytearray(stride)
    in_pos = 0
    out_pos = 0

    for _y in range(height):
        ftype = decompressed[in_pos]
        in_pos += 1
        row = bytearray(decompressed[in_pos : in_pos + stride])
        in_pos += stride

        if ftype == 1:  # Sub
            for x in range(channels, stride):
                row[x] = (row[x] + row[x - channels]) & 0xFF
        elif ftype == 2:  # Up
            for x in range(stride):
                row[x] = (row[x] + prev_row[x]) & 0xFF
        elif ftype == 3:  # Average
            for x in range(stride):
                left = row[x - channels] if x >= channels else 0
                row[x] = (row[x] + ((left + prev_row[x]) >> 1)) & 0xFF
        elif ftype == 4:  # Paeth
            for x in range(stride):
                left = row[x - channels] if x >= channels else 0
                up = prev_row[x]
                up_left = prev_row[x - channels] if x >= channels else 0
                row[x] = (row[x] + _paeth_predictor(left, up, up_left)) & 0xFF
        elif ftype != 0:
            raise AssertionError(f"Unknown PNG filter type {ftype}")

        prev_row = row
        for x in range(0, stride, channels):
            rgb_out[out_pos] = row[x]
            rgb_out[out_pos + 1] = row[x + 1]
            rgb_out[out_pos + 2] = row[x + 2]
            out_pos += 3

    return width, height, rgb_out


def _mean_normalized_pixel_diff(img_a: Path, img_b: Path) -> float:
    wa, ha, px_a = _decode_png_rgb(img_a)
    wb, hb, px_b = _decode_png_rgb(img_b)
    assert (wa, ha) == (wb, hb), f"Image dimensions differ: {(wa, ha)} vs {(wb, hb)}"
    assert len(px_a) == len(px_b) and len(px_a) > 0
    total_abs_diff = sum(abs(a - b) for a, b in zip(px_a, px_b))
    return total_abs_diff / (len(px_a) * 255.0)


def test_five_benchmarks_compile_to_committed_golden_ir(update_golden: bool) -> None:
    for scene_name in BENCHMARK_SCENES:
        yaml_path = _resolve_benchmark_yaml(scene_name)
        assert yaml_path.is_file(), f"Missing benchmark config: {yaml_path}"
        compiled = compile_file(yaml_path, project_root=yaml_path.parent)
        golden_ir_path = yaml_path.with_suffix(".ir.json")

        if update_golden:
            golden_ir_path.write_text(compiled.ir_json, encoding="utf-8", newline="\n")
            continue

        assert golden_ir_path.is_file(), f"Missing golden IR {golden_ir_path}; run pytest --update-golden"
        actual_dict = json.loads(compiled.ir_json)
        expected_dict = json.loads(golden_ir_path.read_text(encoding="utf-8"))
        _assert_ir_approx_equal(actual_dict, expected_dict)


@requires_blender
def test_benchmark_single_frame_golden_images(update_golden: bool, tmp_path: Path) -> None:
    if not update_golden:
        assert BLENDER_BIN is not None
        ver_out = subprocess.check_output([BLENDER_BIN, "--version"], text=True)
        ver = _parse_blender_major_minor(ver_out)
        if ver != REFERENCE_BLENDER_VERSION:
            ver_str = f"{ver[0]}.{ver[1]}" if ver else "unknown"
            pytest.skip(
                f"Strict golden image baselines are pinned to Blender "
                f"{REFERENCE_BLENDER_VERSION[0]}.{REFERENCE_BLENDER_VERSION[1]} (found {ver_str})"
            )

    GOLDEN_IMAGES_DIR.mkdir(parents=True, exist_ok=True)

    for scene_name in BENCHMARK_SCENES:
        yaml_path = _resolve_benchmark_yaml(scene_name)
        out_dir = tmp_path / scene_name
        rc = cli_main(["preview", str(yaml_path), "--frame", "0", "--out", str(out_dir)])
        assert rc == 0, f"Single-frame preview failed for {scene_name}"

        rendered_pngs = sorted(out_dir.rglob("frame_000000.png"))
        assert len(rendered_pngs) == 1, f"Expected 1 frame_000000.png for {scene_name}, found {rendered_pngs}"
        rendered_png = rendered_pngs[0]

        golden_png = GOLDEN_IMAGES_DIR / f"{scene_name}.png"
        if update_golden:
            shutil.copy2(rendered_png, golden_png)
            continue

        assert golden_png.is_file(), (
            f"Missing golden frame {golden_png}; run 'pytest --update-golden' or 'python scripts/generate_p0_goldens.py'"
        )
        diff = _mean_normalized_pixel_diff(rendered_png, golden_png)
        assert diff <= GOLDEN_PIXEL_MEAN_TOLERANCE, (
            f"Golden frame drift on {scene_name}: mean diff {diff:.4f} > {GOLDEN_PIXEL_MEAN_TOLERANCE}"
        )
