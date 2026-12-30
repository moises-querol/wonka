"""What a clone's last installs were made from, so an unchanged one is not run again.

A toolchain's install is skipped when its command, its image, and every file
it installs from are as they were at its folder's last successful install,
and what that install made is still in the folder. Only the default Python
and Node installs are ever skipped: they read nothing but those files, and
leave their result inside the clone. Go and Rust keep their modules and
crates in the issue's own cache beside the clone, and a custom command may
read any file, so theirs always run.

The record is kept in the clone's `.git` folder, which no container may
write, so a new clone has none and installs everything again.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePath

from wonka import confined
from wonka.toolchain import (
    NODE_DEFAULTS,
    NODE_LOCK,
    NODE_PACKAGE,
    PYTHON_DEFAULTS,
    Toolchain,
)

_RECORD = "wonka-installed.json"
# The files each skippable install reads, by toolchain and install command.
_INPUTS = {
    (PYTHON_DEFAULTS.name, PYTHON_DEFAULTS.install): (
        "uv.lock",
        "pyproject.toml",
        ".python-version",
    ),
    (NODE_DEFAULTS.name, NODE_DEFAULTS.install): (NODE_LOCK, NODE_PACKAGE),
}


def fingerprint(repository: Path, toolchain: Toolchain) -> str | None:
    """Fingerprint what a toolchain's install reads, or None for one never skipped."""
    inputs = _INPUTS.get((toolchain.name, toolchain.install))
    if inputs is None:
        return None
    files = {name: _digest(repository, toolchain, name) for name in inputs}
    described = {"install": toolchain.install, "image": toolchain.image, **files}
    if toolchain.name == PYTHON_DEFAULTS.name:
        # It makes the `.venv` whose interpreter lives in the caches, so a
        # record from the previous shared-cache layout must not be reused.
        described["caches"] = "issue-local"
    text = json.dumps(described, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _digest(repository: Path, toolchain: Toolchain, name: str) -> str | None:
    """Hash a file of the toolchain's folder, or None for one missing or linked."""
    data = confined.read_bytes(repository, PurePath(toolchain.folder, name))
    return hashlib.sha256(data).hexdigest() if data is not None else None


def is_current(repository: Path, toolchain: Toolchain, value: str | None) -> bool:
    """Whether the folder's last install was made from `value` and is still there."""
    if value is None or _read(repository).get(toolchain.folder) != value:
        return False
    return _has_result(toolchain.directory(repository), toolchain)


def remember(repository: Path, toolchain: Toolchain, value: str | None) -> None:
    """Record what the folder's install was made from, or None before it runs.

    None is written before an install starts, so one that fails or stops
    halfway is never taken for complete.
    """
    record = _path(repository)
    if record is None:
        return
    installed = _read(repository)
    if value is None:
        if installed.pop(toolchain.folder, None) is None:
            return
    else:
        installed[toolchain.folder] = value
    record.write_text(json.dumps(installed, sort_keys=True), encoding="utf-8")


def _has_result(directory: Path, toolchain: Toolchain) -> bool:
    """Whether the folder still holds what its install made."""
    if toolchain.name == NODE_DEFAULTS.name:
        return (directory / "node_modules").is_dir()
    # The interpreter may link into the image, which does not resolve here.
    return os.path.lexists(directory / ".venv" / "bin" / "python")


def _path(repository: Path) -> Path | None:
    """Return the record's file, or None for a folder that is not a git clone."""
    git = repository / ".git"
    return git / _RECORD if git.is_dir() else None


def _read(repository: Path) -> dict[str, str]:
    """Return the fingerprint of each folder's last install, by folder."""
    record = _path(repository)
    if record is None or not record.is_file():
        return {}
    try:
        data = json.loads(record.read_text(encoding="utf-8"))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}
