"""Pytest configuration supporting `--update-golden` (Section 14)."""

from __future__ import annotations

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--update-golden",
        action="store_true",
        default=False,
        help="Regenerate committed *.ir.json golden files from examples/*.yaml and tests/fixtures/*.yaml via Stage 1",
    )


@pytest.fixture
def update_golden(request: pytest.FixtureRequest) -> bool:
    return bool(request.config.getoption("--update-golden"))
