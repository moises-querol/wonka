"""The folder where a package manager changes a copy of a project's files.

A container works in it, so it is emptied before each use, and is read through
no link.
"""

from __future__ import annotations

import shutil
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path


def fill(folder: Path, files: Mapping[str, str]) -> None:
    """Leave only these files in the folder."""
    shutil.rmtree(folder)
    # The sandbox mounts a clone's history read-only; no package manager reads it.
    (folder / ".git").mkdir(parents=True)
    write(folder, files)


def write(folder: Path, files: Mapping[str, str]) -> None:
    for path, text in files.items():
        target = folder / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="")


def stamp(time: datetime) -> str:
    """Write a UTC time as package managers take it."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ")
