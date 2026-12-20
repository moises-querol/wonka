"""The rule on lock files: an install fetches only what the base branch approved.

An agent, a guideline command, or an update onto the base can change what a
folder's install fetches, and the install is the one step with a network. So
before it, the packages of the clone are compared with those of the base
branch, one by one and never as text, and any other stops the issue.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

from wonka import confined
from wonka.lockfiles import go, node, python, rust
from wonka.lockfiles.model import (
    Inputs,
    LockFileError,
    Package,
    Reader,
    join,
    places,
    reading,
    shown,
)
from wonka.toolchain import GO, NODE, PYTHON, RUST, Toolchain, default_install

_READERS: dict[str, tuple[tuple[str, ...], Callable[[Reader, str], Inputs]]] = {
    PYTHON: (python.LOCKS, python.read),
    GO: (go.LOCKS, go.read),
    RUST: (rust.LOCKS, rust.read),
    NODE: (node.LOCKS, node.read),
}
_MAX_LISTED = 10


def check(
    repository: Path, toolchains: Sequence[Toolchain], approved: Sequence[Reader]
) -> None:
    """Raise `LockFileError` if an install would fetch a package nobody approved.

    Each of `approved` reads the files of a commit whose packages are
    approved, such as the base branch's.
    """
    clone = _clone_reader(repository)
    refused: dict[str, None] = {}
    for toolchain in toolchains:
        for kind in _kinds(clone, toolchain):
            read = _READERS[kind][1]
            inputs = read(clone, toolchain.folder)
            accepted = [_approved(read, reader, toolchain) for reader in approved]
            refused |= dict.fromkeys(_refused(inputs, accepted))
    if refused:
        listed = list(refused)
        more = len(listed) - _MAX_LISTED
        raise LockFileError(
            "Nothing was installed, as it would fetch what the base branch does "
            f"not have: {'; '.join(listed[:_MAX_LISTED])}"
            f"{f'; and {more} more' if more > 0 else ''}. "
            "If the work needs it, add it to the base branch yourself. Otherwise "
            f"undo the change in {repository}, or delete the issue's folder and "
            "branch to start over."
        )


def _clone_reader(repository: Path) -> Reader:
    def read(path: str) -> str | None:
        data = confined.read_bytes(repository, path)
        if data is None:
            if os.path.lexists(repository / path):
                raise LockFileError(
                    f"{shown(path)} is a link or not a regular file, so nothing "
                    "is installed from it."
                )
            return None
        with reading(path):
            return data.decode("utf-8")

    return read


def _kinds(clone: Reader, toolchain: Toolchain) -> list[str]:
    """Return the toolchains whose lock files an install may read.

    The default install reads its own toolchain's. Another command may read any.
    """
    if toolchain.install == default_install(toolchain.name):
        return [toolchain.name]
    return [
        kind
        for kind, (locks, _) in _READERS.items()
        if any(
            clone(join(place, lock)) is not None
            for place in places(toolchain.folder)
            for lock in locks
        )
    ]


def _approved(
    read: Callable[[Reader, str], Inputs], reader: Reader, toolchain: Toolchain
) -> Inputs:
    try:
        return read(reader, toolchain.folder)
    except LockFileError as error:
        raise LockFileError(f"On the base branch, {error}") from error


def _refused(inputs: Inputs, accepted: Sequence[Inputs]) -> Iterator[str]:
    """Return what an install fetches that none of `accepted` does."""
    for file, packages in sorted(inputs.packages.items()):
        known = {
            package for other in accepted for package in other.packages.get(file, ())
        }
        for package in sorted(packages - known, key=lambda package: package.identity):
            reason = _difference(package, known)
            if reason is not None:
                name = f"{shown(package.name)} {shown(package.version)}".strip()
                yield f"{name} in {shown(file)} ({reason})"
    files = {file for other in (inputs, *accepted) for file in other.settings}
    for file in sorted(files):
        if inputs.settings.get(file) not in [
            other.settings.get(file) for other in accepted
        ]:
            yield f"{shown(file)} (changed settings that choose what is installed)"


def _difference(package: Package, known: set[Package]) -> str | None:
    """Say how a package differs from the approved ones, or None if it does not.

    Fewer hashes are fine, as they allow less, but none at all allow anything.
    """
    same = [other for other in known if other.identity == package.identity]
    if same:
        hashes = frozenset[str]().union(*(other.hashes for other in same))
        if package.hashes and package.hashes <= hashes:
            return None
        return "another hash" if package.hashes else "its hash is gone"
    named = [other for other in known if other.name == package.name]
    if any(other.version == package.version for other in named):
        return "another source"
    return "another version" if named else "new"
