"""Single-source-of-truth branding loader for IR, CLI, and tooling."""

from __future__ import annotations

from dataclasses import dataclass
from importlib import resources
import json
import os
from typing import Optional


@dataclass(frozen=True)
class BrandConfig:
    name: str
    slug: str
    cli_command: str
    dist_prefix: str
    env_prefix: str
    tagline: str
    domain: Optional[str] = None
    repo_url: Optional[str] = None


def load_brand() -> BrandConfig:
    raw_text = resources.files("engine_ir").joinpath("branding.json").read_text(encoding="utf-8")
    data = json.loads(raw_text)
    return BrandConfig(
        name=str(data["name"]),
        slug=str(data["slug"]),
        cli_command=str(data["cli_command"]),
        dist_prefix=str(data["dist_prefix"]),
        env_prefix=str(data["env_prefix"]),
        tagline=str(data["tagline"]),
        domain=data.get("domain"),
        repo_url=data.get("repo_url"),
    )


BRAND: BrandConfig = load_brand()


def env(suffix: str, default: Optional[str] = None) -> Optional[str]:
    """Reads an environment variable prefixed with `<BRAND.env_prefix>_`."""
    clean_suffix = suffix.lstrip("_")
    return os.environ.get(f"{BRAND.env_prefix}_{clean_suffix}", default)
