"""Packaged Wonka prompts and the user's overrides of them."""

from __future__ import annotations

from importlib.resources import files

from wonka.settings import prompts_root


def load(name: str) -> str:
    """Return a prompt by file name, preferring the user's override of it.

    Overrides come only from the user's prompts folder, never from a clone.
    """
    override = prompts_root() / name
    if override.is_file():
        return override.read_text(encoding="utf-8")
    return files(__name__).joinpath(name).read_text(encoding="utf-8")
