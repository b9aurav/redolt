"""Prepares self-hosted Pyodide 0.29.5, pure-Python + Redolt wheels, and preload files for Redolt Studio.

Run from repo root or apps/studio:
  python apps/studio/scripts/prepare_pyodide.py [--clean]
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import urllib.request

PYODIDE_VERSION = "0.29.5"
PYODIDE_CORE_URL = (
    f"https://github.com/pyodide/pyodide/releases/download/"
    f"{PYODIDE_VERSION}/pyodide-core-{PYODIDE_VERSION}.tar.bz2"
)
PYODIDE_CDN_BASE = f"https://cdn.jsdelivr.net/pyodide/v{PYODIDE_VERSION}/full"

SCRIPT_PATH = Path(__file__).resolve()
STUDIO_DIR = SCRIPT_PATH.parent.parent
REPO_ROOT = STUDIO_DIR.parent.parent
CACHE_DIR = STUDIO_DIR / ".cache"
PYODIDE_DIR = STUDIO_DIR / "public" / "pyodide"
PY_WHEELS_DIR = STUDIO_DIR / "public" / "py"
PRELOAD_DIR = STUDIO_DIR / "public" / "preload"
PRELOAD_MODELS_DIR = PRELOAD_DIR / "models"
PRELOAD_EXAMPLES_DIR = PRELOAD_DIR / "examples"
PRELOAD_ASSETS_DIR = PRELOAD_DIR / "assets"

LOCAL_PACKAGES = [
    REPO_ROOT / "packages" / "engine_ir",
    REPO_ROOT / "packages" / "engine_geometry",
    REPO_ROOT / "packages" / "engine_core",
]

EXTRA_PURE_PY_DEPS = ["ruamel.yaml"]
PYODIDE_LOCK_ROOTS = ["pydantic"]


def _norm(name: str) -> str:
    return name.lower().replace("_", "-")


def download(url: str, dest: Path) -> None:
    if dest.exists():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    print(f"Downloading {url} -> {dest.name}")
    urllib.request.urlretrieve(url, dest)


def extract_pyodide_core() -> None:
    if (PYODIDE_DIR / "pyodide.mjs").exists() and (PYODIDE_DIR / "pyodide.asm.wasm").exists():
        print("Pyodide core already extracted.")
        return
    archive = CACHE_DIR / f"pyodide-core-{PYODIDE_VERSION}.tar.bz2"
    download(PYODIDE_CORE_URL, archive)
    PYODIDE_DIR.mkdir(parents=True, exist_ok=True)
    print(f"Extracting pyodide-core-{PYODIDE_VERSION}...")
    with tarfile.open(archive, "r:bz2") as tf:
        for member in tf.getmembers():
            parts = Path(member.name).parts
            if len(parts) <= 1:
                continue
            member.name = str(Path(*parts[1:]))
            tf.extract(member, PYODIDE_DIR, filter="data")


def download_pyodide_pydantic_tree() -> list[dict[str, str]]:
    lock_path = PYODIDE_DIR / "pyodide-lock.json"
    download(f"{PYODIDE_CDN_BASE}/pyodide-lock.json", lock_path)

    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    packages = lock["packages"]
    by_norm = {_norm(k): k for k in packages}

    needed: set[str] = set()
    queue = list(PYODIDE_LOCK_ROOTS)
    while queue:
        raw = queue.pop(0)
        key = by_norm.get(_norm(raw))
        if key is None:
            raise RuntimeError(f"Package '{raw}' not found in pyodide-lock.json")
        if key in needed:
            continue
        needed.add(key)
        for dep in packages[key].get("depends", []):
            queue.append(dep)

    pulled: list[dict[str, str]] = []
    print(f"Pulling {len(needed)} Pyodide lockfile packages: {sorted(needed)}")
    for pkg in sorted(needed):
        info = packages[pkg]
        file_name = info.get("file_name")
        if file_name:
            download(f"{PYODIDE_CDN_BASE}/{file_name}", PYODIDE_DIR / file_name)
        pulled.append(
            {
                "name": str(info.get("name", pkg)),
                "version": str(info.get("version", "")),
                "file_name": str(file_name or ""),
            }
        )
    return pulled


def build_wheels() -> list[str]:
    PY_WHEELS_DIR.mkdir(parents=True, exist_ok=True)
    for old_whl in PY_WHEELS_DIR.glob("*.whl"):
        old_whl.unlink()

    for dep in EXTRA_PURE_PY_DEPS:
        print(f"Downloading pure-Python wheel: {dep}")
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "download",
                "--no-deps",
                "--only-binary=:all:",
                "--platform",
                "any",
                "--python-version",
                "313",
                "-d",
                str(PY_WHEELS_DIR),
                dep,
            ],
            check=True,
        )

    for pkg_dir in LOCAL_PACKAGES:
        print(f"Building wheel: {pkg_dir.name}")
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "wheel",
                "--no-deps",
                "--no-build-isolation",
                "-w",
                str(PY_WHEELS_DIR),
                str(pkg_dir),
            ],
            check=True,
        )
        build_tmp = pkg_dir / "build"
        if build_tmp.is_dir():
            shutil.rmtree(build_tmp, ignore_errors=True)

    return sorted(p.name for p in PY_WHEELS_DIR.glob("*.whl"))


def sync_preload_models_and_examples() -> tuple[list[str], list[str], list[str]]:
    PRELOAD_MODELS_DIR.mkdir(parents=True, exist_ok=True)
    PRELOAD_EXAMPLES_DIR.mkdir(parents=True, exist_ok=True)
    PRELOAD_ASSETS_DIR.mkdir(parents=True, exist_ok=True)

    models_src = REPO_ROOT / "examples" / "models"
    mounted_models: list[str] = []
    for src in sorted(models_src.glob("*.model.yaml")):
        dst = PRELOAD_MODELS_DIR / src.name
        shutil.copy2(src, dst)
        mounted_models.append(f"preload/models/{src.name}")

    examples_src = REPO_ROOT / "examples"
    mounted_examples: list[str] = []
    for src in sorted(examples_src.glob("*.yaml")):
        if src.name.endswith(".model.yaml"):
            continue
        dst = PRELOAD_EXAMPLES_DIR / src.name
        shutil.copy2(src, dst)
        mounted_examples.append(f"preload/examples/{src.name}")

    # Copy example assets (e.g., decal PNGs referenced by iphone_v2.model.yaml)
    assets_src = REPO_ROOT / "examples" / "assets"
    mounted_assets: list[str] = []
    if assets_src.is_dir():
        for src in sorted(assets_src.rglob("*")):
            if src.is_file():
                rel = src.relative_to(assets_src).as_posix()
                dst = PRELOAD_ASSETS_DIR / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                mounted_assets.append(f"preload/assets/{rel}")

    return mounted_models, mounted_examples, mounted_assets


def generate_bench_snapshot() -> None:
    """Writes verified model_agent_bench prompts + deterministic reference summary to preload/bench.json."""
    prompts_path = REPO_ROOT / "benchmarks" / "model_agent_bench" / "prompts.json"
    if not prompts_path.is_file():
        return

    bench_dir = REPO_ROOT / "benchmarks" / "model_agent_bench"
    if str(bench_dir) not in sys.path:
        sys.path.insert(0, str(bench_dir))
    for pkg in ("engine_ir", "engine_geometry", "engine_core"):
        pkg_src = str(REPO_ROOT / "packages" / pkg / "src")
        if pkg_src not in sys.path:
            sys.path.insert(0, pkg_src)

    from harness import evaluate_model_text, summarize_runs

    prompts = json.loads(prompts_path.read_text(encoding="utf-8"))
    builtin_dir = REPO_ROOT / "packages" / "engine_core" / "src" / "engine_core" / "builtin_models"
    examples_dir = REPO_ROOT / "examples"
    fixtures_dir = REPO_ROOT / "tests" / "fixtures"

    ref_sources = {
        "bottle_revolve": builtin_dir / "bottle.model.yaml",
        "device_enclosure": builtin_dir / "device_body.model.yaml",
        "spur_gear": builtin_dir / "gear.model.yaml",
        "phone_v2": examples_dir / "models" / "iphone_v2.model.yaml",
        "stylized_robot": examples_dir / "models" / "robot.model.yaml",
        "owl_figurine": fixtures_dir / "models" / "owl.model.yaml",
        "potted_plant": examples_dir / "models" / "potted_plant.model.yaml",
    }

    results = []
    for prompt in prompts:
        pid = str(prompt["id"])
        src_path = ref_sources.get(pid)
        if src_path and src_path.is_file():
            results.append(evaluate_model_text(pid, src_path.read_text(encoding="utf-8")))

    summary = summarize_runs(results, model_name="h6-reference")
    payload = {
        "source": "benchmarks/model_agent_bench/prompts.json & harness.py",
        "prompt_count": len(prompts),
        "prompts": prompts,
        "reference_run": summary,
        "comparative_runs_available": False,
        "note": (
            "Verified deterministic Stage 1 + manifold geometry check over the 7 benchmark tasks "
            "using reference .model.yaml sources. No external LLM vs. no-feedback comparison runs "
            "are archived in benchmarks/model_agent_bench/."
        ),
    }
    (PRELOAD_DIR / "bench.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def dir_size_mb(path: Path) -> float:
    if not path.exists():
        return 0.0
    total = sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
    return round(total / (1024 * 1024), 2)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Prepare self-hosted Pyodide and wheels for Redolt Studio.")
    parser.add_argument("--clean", action="store_true", help="Remove existing public/pyodide and public/py before building.")
    args = parser.parse_args(argv)

    if args.clean:
        shutil.rmtree(PYODIDE_DIR, ignore_errors=True)
        shutil.rmtree(PY_WHEELS_DIR, ignore_errors=True)

    extract_pyodide_core()
    pyodide_pkgs = download_pyodide_pydantic_tree()
    wheel_names = build_wheels()
    mounted_models, mounted_examples, mounted_assets = sync_preload_models_and_examples()
    generate_bench_snapshot()

    manifest = {
        "pyodideVersion": PYODIDE_VERSION,
        "pyodidePackages": pyodide_pkgs,
        "localWheels": [f"py/{w}" for w in wheel_names],
        "mountedModels": mounted_models,
        "mountedExamples": mounted_examples,
        "mountedAssets": mounted_assets,
        "bundleSizeMB": {
            "pyodide": dir_size_mb(PYODIDE_DIR),
            "py": dir_size_mb(PY_WHEELS_DIR),
            "total": round(dir_size_mb(PYODIDE_DIR) + dir_size_mb(PY_WHEELS_DIR), 2),
        },
    }
    (PY_WHEELS_DIR / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(
        f"Prepared Pyodide {PYODIDE_VERSION}: "
        f"pyodide={manifest['bundleSizeMB']['pyodide']} MB, "
        f"py={manifest['bundleSizeMB']['py']} MB, "
        f"total={manifest['bundleSizeMB']['total']} MB"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
