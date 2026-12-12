"""Headless Blender tool to generate `<asset>.assetinfo.json` sidecars."""

from __future__ import annotations

import hashlib
import json
import os
import sys


def compute_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else sys.argv[1:]
    if not argv:
        print("Usage: blender --factory-startup -b -P inspect_asset.py -- <asset_path>", file=sys.stderr)
        return 2
    asset_path = os.path.abspath(argv[0])
    sidecar = f"{os.path.splitext(asset_path)[0]}.assetinfo.json"
    info = {
        "asset_id": os.path.splitext(os.path.basename(asset_path))[0],
        "source": os.path.basename(asset_path),
        "sha256": compute_sha256(asset_path),
    }
    with open(sidecar, "w", encoding="utf-8", newline="\n") as f:
        json.dump(info, f, indent=2)
        f.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
