"""Module entry point for `python -m engine_core`."""

from __future__ import annotations

import sys

from engine_core.cli import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
