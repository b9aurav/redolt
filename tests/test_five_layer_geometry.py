"""Phase 4 unit, safety clamp, SDF parity, and reference scene tests for the 5-layer geometry pipeline."""

from __future__ import annotations

import importlib.util
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
BLENDER_SRC = REPO_ROOT / "packages" / "engine_blender" / "src"
if str(BLENDER_SRC) not in sys.path:
    sys.path.insert(0, str(BLENDER_SRC))

from engine_blender.build.blender_geometry import eval_sdf as blender_eval_sdf
from engine_core.cli import main as cli_main
from engine_core.compile import compile_file, compile_text
from engine_core.errors import Stage1Error
from engine_geometry.tube import build_tube
from engine_geometry.verify import verify_mesh
from engine_ir import (
    CsgGeometryIR,
    ExtrudeGeometryIR,
    GeometryIRValidationError,
    LatheGeometryIR,
    MeshGeometryIR,
    SceneIR,
    SdfGeometryIR,
    clamp_sdf_edge_length,
    clamp_segments,
    eval_sdf,
    lower_tube_to_mesh_ir,
    normalize_sdf_bounds,
    validate_and_lower_geometry,
    validate_asset_src,
)
from engine_ir.models import AssetGeometry

STUDIO_DIR = REPO_ROOT / "apps" / "studio"


def _find_blender() -> str | None:
    cand = Path(r"C:\Program Files\Blender Foundation\Blender 5.3\blender.exe")
    if cand.is_file():
        return str(cand)
    return shutil.which("blender")


def _find_node() -> str | None:
    return shutil.which("node")


def _has_blender_manifold3d(blender_bin: str) -> bool:
    """Return True when manifold3d>=4.0.0 loads inside Blender (directly or via host bridge)."""
    from engine_core import executor as exec_mod

    env = os.environ.copy()
    host_path = exec_mod._find_host_manifold3d()
    if host_path:
        env["MANIFOLD3D_PATH"] = host_path
        env["MANIFOLD3D_HOST_PY"] = f"{sys.version_info.major}.{sys.version_info.minor}"
    expr = (
        f"import sys; sys.path.insert(0, {str(BLENDER_SRC)!r}); "
        "from engine_blender.build.blender_geometry import _require_manifold3d; "
        "_require_manifold3d(); print('M3D_BLENDER_OK')"
    )
    res = subprocess.run(
        [blender_bin, "--factory-startup", "-b", "--python-exit-code", "1", "--python-expr", expr],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    return res.returncode == 0 and "M3D_BLENDER_OK" in res.stdout


def test_five_geometry_types_parse_and_validate_to_ir() -> None:
    ex = validate_and_lower_geometry(
        "extrude",
        {
            "contours": [[[-0.5, -0.5], [0.5, -0.5], [0.5, 0.5], [-0.5, 0.5]]],
            "height": 0.25,
        },
        node_id="n_extrude",
    )
    assert isinstance(ex, ExtrudeGeometryIR)
    assert ex.height == 0.25

    lt = validate_and_lower_geometry(
        "lathe",
        {"contours": [[[0.0, 0.0], [0.2, 0.0], [0.15, 0.3], [0.0, 0.3]]], "segments": 24},
        node_id="n_lathe",
    )
    assert isinstance(lt, LatheGeometryIR)
    assert lt.segments == 24

    tb = validate_and_lower_geometry(
        "tube",
        {
            "path": [[0.0, 0.0, 0.0], [0.0, 0.1, 0.1], [0.0, 0.2, 0.0]],
            "radius": 0.015,
            "radial_segments": 12,
            "tubular_segments": 6,
            "cap": "round",
        },
        node_id="n_tube",
    )
    assert isinstance(tb, MeshGeometryIR)
    assert tb.kind == "mesh"
    assert len(tb.vertices) > 20
    assert len(tb.faces) > 20

    ms = validate_and_lower_geometry(
        "mesh",
        {
            "vertices": [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]],
            "faces": [[0, 2, 1], [0, 1, 3], [1, 2, 3], [2, 0, 3]],
            "smooth_angle": 20.0,
        },
        node_id="n_mesh",
    )
    assert isinstance(ms, MeshGeometryIR)
    assert ms.smooth_angle == 20.0

    csg = validate_and_lower_geometry(
        "csg",
        {
            "tree": {
                "op": "subtract",
                "children": [
                    {"op": "box", "size": [1.0, 1.0, 1.0]},
                    {"op": "sphere", "radius": 0.6, "translate": [0.1, 0.0, 0.0]},
                ],
            }
        },
        node_id="n_csg",
    )
    assert isinstance(csg, CsgGeometryIR)
    assert csg.tree.op == "subtract"

    sdf = validate_and_lower_geometry(
        "sdf",
        {
            "bounds": [[-1.0, -1.0, -1.0], [1.0, 1.0, 1.0]],
            "edge_length": 0.05,
            "root": {
                "op": "smooth_union",
                "k": 0.05,
                "children": [
                    {"op": "sphere", "radius": 0.5},
                    {"op": "capsule", "radius": 0.2, "a": [-0.5, 0.0, 0.0], "b": [0.5, 0.0, 0.0]},
                ],
            },
        },
        node_id="n_sdf",
    )
    assert isinstance(sdf, SdfGeometryIR)
    assert sdf.bounds == ((-1.0, -1.0, -1.0), (1.0, 1.0, 1.0))

    ag = AssetGeometry(kind="asset", src="preset://benchmark_prop.glb", fit_height=0.5, pivot="bottom_center")
    assert ag.src == "preset://benchmark_prop.glb"
    assert ag.fit_height == 0.5
    assert ag.pivot == "bottom_center"


def test_safety_clamps_and_adversarial_rejections() -> None:
    # Segments clamped to [3, 128]
    assert clamp_segments(1) == 3
    assert clamp_segments(999) == 128
    lt = validate_and_lower_geometry(
        "lathe",
        {"contours": [[[0.0, 0.0], [0.2, 0.0], [0.2, 0.3], [0.0, 0.3]]], "segments": 500},
        node_id="clamped_lathe",
    )
    assert isinstance(lt, LatheGeometryIR)
    assert lt.segments == 128

    # SDF voxel clamp enforces <= 262_144 voxels
    bounds = normalize_sdf_bounds([[-1.0, -1.0, -1.0], [1.0, 1.0, 1.0]])
    clamped_edge = clamp_sdf_edge_length(bounds, 0.0001)
    dx, dy, dz = 2.0, 2.0, 2.0
    assert (dx * dy * dz) / (clamped_edge ** 3) <= 262_144

    # External https:// / http:// asset URIs and traversal rejected loudly
    for bad_src in (
        "https://evil.example.com/prop.glb",
        "http://evil.example.com/prop.glb",
        "local://../secret.glb",
        "file:///etc/passwd",
    ):
        with pytest.raises(GeometryIRValidationError) as exc_info:
            validate_asset_src(bad_src, node_id="bad_asset")
        assert exc_info.value.code == "E_PATH_ESCAPE"

    # Invalid face indices rejected cleanly
    with pytest.raises(GeometryIRValidationError) as bad_face:
        validate_and_lower_geometry(
            "mesh",
            {
                "vertices": [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
                "faces": [[0, 1, 5]],
            },
            node_id="bad_mesh",
        )
    assert "out of bounds" in str(bad_face.value)

    # Vertex cap > 50_000 rejected cleanly
    with pytest.raises(GeometryIRValidationError) as too_many_verts:
        validate_and_lower_geometry(
            "mesh",
            {
                "vertices": [[float(i), 0.0, 0.0] for i in range(50_001)],
                "faces": [[0, 1, 2]],
            },
            node_id="huge_mesh",
        )
    assert too_many_verts.value.code == "E_LIMIT"

    # Recursive CSG depth > 16 rejected cleanly
    tree: dict = {"op": "box", "size": [1.0, 1.0, 1.0]}
    for _ in range(17):
        tree = {"op": "union", "children": [tree]}
    with pytest.raises(GeometryIRValidationError) as deep_err:
        validate_and_lower_geometry("csg", {"tree": tree}, node_id="deep_csg")
    assert deep_err.value.code == "E_LIMIT"

    # No eval() in SDFs
    with pytest.raises(GeometryIRValidationError):
        validate_and_lower_geometry(
            "sdf",
            {"bounds": [[-1, -1, -1], [1, 1, 1]], "edge_length": 0.1, "root": {"expr": "x*x + y*y - 1"}},
            node_id="eval_sdf",
        )


def test_tube_open_and_closed_bishop_frames() -> None:
    open_mesh = build_tube(
        [[0.0, 0.0, 0.0], [0.05, 0.02, 0.08], [0.10, 0.0, 0.16]],
        radius=0.01,
        segments=12,
        path_segments=6,
        cap="round",
        closed=False,
    )
    verify_mesh(open_mesh)

    closed_pts = [
        [0.12 * math.cos(2.0 * math.pi * i / 8.0), 0.12 * math.sin(2.0 * math.pi * i / 8.0), 0.0]
        for i in range(8)
    ]
    closed_mesh = build_tube(
        closed_pts,
        radius=0.015,
        segments=12,
        path_segments=4,
        closed=True,
    )
    verify_mesh(closed_mesh)

    lowered = lower_tube_to_mesh_ir(
        {
            "path": closed_pts,
            "radius": 0.015,
            "radial_segments": 12,
            "tubular_segments": 4,
            "closed": True,
        },
        node_id="closed_ring",
    )
    assert isinstance(lowered, MeshGeometryIR)
    assert len(lowered.faces) == 2 * (8 * 4) * 12


def test_eval_sdf_20_point_parity_python_blender_js() -> None:
    node_bin = _find_node()
    if node_bin is None:
        pytest.skip("node binary not available")

    sdf_tree = {
        "op": "smooth_union",
        "k": 0.06,
        "children": [
            {
                "op": "smooth_subtract",
                "k": 0.04,
                "children": [
                    {
                        "op": "box",
                        "size": [0.4, 0.3, 0.2],
                        "radius": 0.02,
                        "rotate_deg": [15.0, -25.0, 35.0],
                        "translate": [0.05, -0.03, 0.02],
                    },
                    {
                        "op": "cylinder",
                        "radius": 0.08,
                        "height": 0.5,
                        "rotate_deg": [0.0, 90.0, 0.0],
                        "translate": [0.0, 0.0, 0.0],
                    },
                ],
            },
            {
                "op": "smooth_intersect",
                "k": 0.03,
                "children": [
                    {"op": "sphere", "radius": 0.22, "scale": [1.2, 0.9, 1.0], "translate": [-0.04, 0.04, 0.0]},
                    {"op": "capsule", "radius": 0.07, "a": [-0.15, -0.1, -0.05], "b": [0.15, 0.12, 0.08]},
                ],
            },
        ],
    }

    sample_points = [
        (0.0, 0.0, 0.0),
        (0.1, 0.0, 0.0),
        (-0.1, 0.05, 0.02),
        (0.2, -0.15, 0.08),
        (-0.25, -0.2, -0.1),
        (0.0, 0.0, 0.15),
        (0.0, 0.0, -0.15),
        (0.3, 0.3, 0.3),
        (-0.08, 0.12, -0.04),
        (0.04, -0.04, 0.04),
        (0.16, 0.08, -0.02),
        (-0.18, 0.0, 0.09),
        (0.07, 0.11, -0.09),
        (-0.02, -0.14, 0.01),
        (0.22, 0.01, 0.01),
        (-0.22, -0.02, -0.03),
        (0.11, -0.09, 0.11),
        (-0.13, 0.13, 0.13),
        (0.5, -0.5, 0.5),
        (-0.01, 0.02, -0.03),
    ]
    assert len(sample_points) == 20

    py_vals = [eval_sdf(sdf_tree, x, y, z) for x, y, z in sample_points]
    bl_vals = [blender_eval_sdf(sdf_tree, x, y, z) for x, y, z in sample_points]

    # Run Node/esbuild against TypeScript apps/studio/src/worker/sdf-eval.ts
    esbuild_js = STUDIO_DIR / "node_modules" / "esbuild" / "lib" / "main.js"
    if not esbuild_js.is_file():
        pytest.skip("apps/studio esbuild not installed")

    payload_json = json.dumps({"tree": sdf_tree, "points": sample_points})
    node_script = (
        f"import * as esbuild from {esbuild_js.as_uri()!r};"
        "const payload = JSON.parse(process.env.SDF_PAYLOAD);"
        f"const res = await esbuild.build({{ entryPoints: [{str(STUDIO_DIR / 'src' / 'worker' / 'sdf-eval.ts')!r}], bundle: true, write: false, format: 'esm', platform: 'neutral' }});"
        "const code = res.outputFiles[0].text;"
        "const mod = await import('data:text/javascript;base64,' + Buffer.from(code).toString('base64'));"
        "const out = payload.points.map(([x,y,z]) => mod.evalSdf(payload.tree, x, y, z));"
        "console.log(JSON.stringify(out));"
    )
    import os

    env = os.environ.copy()
    env["SDF_PAYLOAD"] = payload_json
    proc = subprocess.run(
        [node_bin, "--input-type=module", "-e", node_script],
        cwd=str(STUDIO_DIR),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    js_vals = json.loads(proc.stdout.strip().splitlines()[-1])
    assert len(js_vals) == 20

    for idx, (pv, bv, jv) in enumerate(zip(py_vals, bl_vals, js_vals)):
        assert abs(pv - bv) < 1e-12, f"Python/Blender mismatch at pt {idx}: {pv} vs {bv}"
        assert abs(pv - jv) < 1e-5, f"Python/JS mismatch at pt {idx}: {pv} vs {jv}"


def test_reference_scene_compiles_validates_and_matches_blender(tmp_path: Path) -> None:
    scene_path = REPO_ROOT / "examples" / "five_layer_geometry_showcase.yaml"
    assert scene_path.is_file()

    assert cli_main(["check", str(scene_path), "--json"]) == 0
    compiled = compile_file(scene_path, project_root=REPO_ROOT, target="threejs", allow_preview_approximations=True)
    ir = compiled.ir
    kinds = {obj.geometry.kind for obj in ir.objects}
    assert {"extrude", "lathe", "mesh", "csg"}.issubset(kinds)

    ir_file = tmp_path / "showcase.ir.json"
    ir_file.write_text(compiled.ir_json, encoding="utf-8")

    # Also test Blender build_scene_from_ir when Blender 5.3 + manifold3d are available
    blender_bin = _find_blender()
    if blender_bin is None:
        pytest.skip("Blender 5.3 binary not installed")
    if importlib.util.find_spec("manifold3d") is None or not _has_blender_manifold3d(blender_bin):
        pytest.skip("manifold3d>=4.0.0 not available for Blender Python")

    # Pass host cp313 site-packages so Blender 3.13 sees manifold3d if present there
    import site
    import manifold3d  # noqa: F401

    sp_dirs = [p for p in site.getsitepackages() if Path(p).is_dir()]
    if Path(manifold3d.__file__).resolve().parent.name == "manifold3d":
        sp_dirs.insert(0, str(Path(manifold3d.__file__).resolve().parent.parent))
    else:
        sp_dirs.insert(0, str(Path(manifold3d.__file__).resolve().parent))
    expr = (
        "import json, sys; from pathlib import Path; "
        f"sys.path.insert(0, {str(REPO_ROOT / 'packages' / 'engine_blender' / 'src')!r}); "
        f"sys.path.insert(0, {str(REPO_ROOT / 'packages' / 'engine_geometry' / 'src')!r}); "
        f"[sys.path.append(p) for p in {sp_dirs!r} if p not in sys.path]; "
        "import bpy; "
        "from engine_blender.build.scene_setup import build_scene_from_ir; "
        f"ir = json.loads(Path({str(ir_file)!r}).read_text(encoding='utf-8')); "
        "res = build_scene_from_ir(ir, project_root=None); "
        "obj_counts = {k: len(v.data.polygons) for k, v in res['objects'].items() if getattr(v, 'type', '') == 'MESH'}; "
        "cam = res['camera']; "
        "print('BLENDER_5LAYER_OK', json.dumps({'counts': obj_counts, 'sensor_fit': cam.data.sensor_fit, 'lens': round(cam.data.lens, 4)}))"
    )
    res = subprocess.run(
        [blender_bin, "--factory-startup", "-b", "--python-exit-code", "1", "--python-expr", expr],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"Blender 5-layer build failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    marker = [ln for ln in res.stdout.splitlines() if ln.startswith("BLENDER_5LAYER_OK ")]
    assert marker, f"Missing BLENDER_5LAYER_OK in stdout:\n{res.stdout}"
    payload = json.loads(marker[-1].split(" ", 1)[1])
    counts = payload["counts"]
    assert counts["flanged_base.plate"] > 0
    assert counts["turned_collar.ring"] > 0
    assert counts["bridge_handle.arch"] > 0
    assert counts["facet_gem.octa"] == 8
    assert counts["organic_pod.carved_pod"] > 0
    assert payload["sensor_fit"] == "VERTICAL"
    assert payload["lens"] == pytest.approx(ir.camera.lens_mm, abs=1e-3)


def test_executor_bridges_host_manifold3d_and_guards_abi(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from engine_blender.build import blender_geometry
    from engine_blender.build.errors import EngineBlenderError
    from engine_core import executor as exec_mod

    # Ensure host discovery locates manifold3d when installed and stays safe when absent
    host_path = exec_mod._find_host_manifold3d()
    if importlib.util.find_spec("manifold3d") is not None:
        assert host_path is not None and Path(host_path).is_file()
    else:
        assert host_path is None

    fake_manifold = tmp_path / "fake_manifold3d.py"
    fake_manifold.write_text("# stub\n", encoding="utf-8")
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name: SimpleNamespace(origin=str(fake_manifold)) if name == "manifold3d" else None,
    )
    assert exec_mod._find_host_manifold3d() == str(fake_manifold)
    monkeypatch.undo()

    # ABI mismatch guard: cp312 extension file must be rejected on non-3.12 runtimes,
    # and missing module raises X_BUILD_FAILED with an actionable install hint.
    monkeypatch.setitem(sys.modules, "manifold3d", None)
    monkeypatch.setattr(blender_geometry, "_iter_fallback_manifold3d_candidates", lambda: [])
    monkeypatch.setenv("MANIFOLD3D_PATH", str(tmp_path / "manifold3d.cp399-win_amd64.pyd"))
    (tmp_path / "manifold3d.cp399-win_amd64.pyd").write_bytes(b"")
    monkeypatch.setenv("MANIFOLD3D_HOST_PY", "3.99")

    orig_import = __import__

    def _block_manifold(name: str, *args: object, **kwargs: object) -> object:
        if name == "manifold3d":
            raise ImportError("blocked for test")
        return orig_import(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", _block_manifold)
    with pytest.raises(EngineBlenderError) as exc_info:
        blender_geometry._require_manifold3d()
    assert exc_info.value.code == "X_BUILD_FAILED"
    assert exc_info.value.hint and "manifold3d>=4.0.0" in exc_info.value.hint
    monkeypatch.undo()

    # Live Blender executor smoke test via run_blender_executor (without manual sys.path injection)
    blender_bin = _find_blender()
    if blender_bin is None:
        pytest.skip("Blender 5.3 binary not installed")
    if not _has_blender_manifold3d(blender_bin):
        pytest.skip("manifold3d>=4.0.0 not available for Blender Python")

    scene_path = REPO_ROOT / "examples" / "cinema_camera_showcase.yaml"
    compiled = compile_file(scene_path, project_root=REPO_ROOT, target="blender")
    rc, err, _out, _stderr = exec_mod.run_blender_executor(
        compiled.ir_json,
        mode="preview",
        out_dir=tmp_path,
        project_root=REPO_ROOT,
        frames="0-0",
        greybox=True,
    )
    assert rc == 0, f"run_blender_executor failed: {err}"
    assert err is None
    assert list(tmp_path.rglob("*.png"))
