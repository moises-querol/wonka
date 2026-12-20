"""The rule on lock files: an install fetches only packages that are approved.

An agent, a guideline command, or an update onto the base can change what a
folder's install fetches, and the install is the one step with a network. So
before it, the packages of the clone are compared with those of the base
branch, and with those approved for this issue, one by one and never
as text, and any other stops the issue.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator, Mapping, Sequence, Set
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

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
# The packages approved for one issue, by the file that may hold them.
Allowed = Mapping[str, Set[Package]]
NOTHING_ALLOWED: Allowed = MappingProxyType({})


@dataclass(frozen=True)
class Addition:
    """A package a lock file gains, and the versions of it that it had before."""

    file: str
    package: Package
    earlier: tuple[str, ...]


def additions(toolchain: Toolchain, base: Reader, changed: Reader) -> list[Addition]:
    """Return what `changed` makes a toolchain's install fetch beyond `base`.

    These are the packages `check` refuses until they are approved. A changed
    setting is no exact package that could be, so it raises `LockFileError`.
    """
    read = _READERS[toolchain.name][1]
    before, after = _approved(read, base, toolchain), read(changed, toolchain.folder)
    for file in sorted({*before.settings, *after.settings}):
        if before.settings.get(file) != after.settings.get(file):
            raise LockFileError(
                f"{shown(file)} would change settings that choose what is "
                "installed. They are not a package, so `/wonka allow` cannot "
                "accept them. Change them on the base branch yourself, or comment "
                "`/wonka plan <guidance>` to have Wonka do without them."
            )
    found = []
    for file, packages in sorted(after.packages.items()):
        known = before.packages.get(file, set())
        for package in sorted(packages - known, key=lambda package: package.identity):
            if _difference(package, known) is not None:
                versions = {other.version for other in known if _same(other, package)}
                found.append(Addition(file, package, tuple(sorted(versions))))
    return found


def _same(one: Package, other: Package) -> bool:
    return one.name == other.name


def check(
    repository: Path,
    toolchains: Sequence[Toolchain],
    approved: Sequence[Reader],
    allowed: Allowed = NOTHING_ALLOWED,
) -> None:
    """Raise `LockFileError` if an install would fetch a package nobody approved.

    Each of `approved` reads the files of a commit whose packages are
    approved, such as the base branch's. `allowed` adds packages only: the
    settings must still be those of such a commit.
    """
    clone = _clone_reader(repository)
    refused: dict[str, None] = {}
    for toolchain in toolchains:
        for kind in _kinds(clone, toolchain):
            read = _READERS[kind][1]
            inputs = read(clone, toolchain.folder)
            accepted = [_approved(read, reader, toolchain) for reader in approved]
            refused |= dict.fromkeys(_refused(inputs, accepted, allowed))
    if refused:
        listed = list(refused)
        more = len(listed) - _MAX_LISTED
        raise LockFileError(
            "Nothing was installed, as it would fetch what the base branch does "
            "not have and was not approved for the issue: "
            f"{'; '.join(listed[:_MAX_LISTED])}"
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


def _refused(
    inputs: Inputs, accepted: Sequence[Inputs], allowed: Allowed
) -> Iterator[str]:
    """Return what an install fetches that none of `accepted` does, nor is allowed."""
    for file, packages in sorted(inputs.packages.items()):
        known = {
            package for other in accepted for package in other.packages.get(file, ())
        } | set(allowed.get(file, ()))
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
    named = [other for other in known if _same(other, package)]
    if any(other.version == package.version for other in named):
        return "another source"
    return "another version" if named else "new"
