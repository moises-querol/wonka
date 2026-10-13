"""Packaged Wonka prompts."""

from __future__ import annotations

from importlib.resources import files


def load(name: str) -> str:
    """Return a packaged prompt by file name."""
    return files(__name__).joinpath(name).read_text(encoding="utf-8")
