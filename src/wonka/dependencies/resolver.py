"""What each language must do to add packages, and what Wonka checks of it.

A resolver turns a plan's requests into new texts of the manifest and the lock
file. Wonka does not take its word for which packages are new: it reads both
lock files itself, and refuses facts that do not cover exactly the difference.
"""

from __future__ import annotations

import hashlib
import shutil
from collections.abc import Iterator, Mapping, Sequence, Set
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from wonka.dependencies import cargo, golang, node, python
from wonka.dependencies.checks import Resolved
from wonka.dependencies.resolution import Request, Resolver
from wonka.lockfiles import rule
from wonka.lockfiles.model import Package, Reader, join, places, shown
from wonka.toolchain import (
    GO,
    NODE,
    NODE_LOCK,
    NODE_PACKAGE,
    PYTHON,
    RUST,
    RUST_LOCK,
    RUST_MANIFEST,
    Toolchain,
)

# By toolchain name.
RESOLVERS: dict[str, Resolver] = {
    PYTHON: python.resolve,
    NODE: node.resolve,
    GO: golang.resolve,
    RUST: cargo.resolve,
}
# Where a resolver works, in the issue's folder as the clone is.
_FOLDER = "resolving"
# The only files a resolver may change, in its folder or one above it.
_FILES = {
    PYTHON: ("pyproject.toml", "uv.lock"),
    NODE: (NODE_PACKAGE, NODE_LOCK),
    GO: ("go.mod", "go.sum"),
    RUST: (RUST_MANIFEST, RUST_LOCK),
}


@dataclass(frozen=True)
class Outcome:
    """The verified result for all of a plan's requests.

    `inputs` holds the digest of each base file the resolvers read, None for a
    missing one, so a later call can tell whether the result still stands.
    """

    files: dict[str, str]
    inputs: dict[str, str | None]
    additions: tuple[rule.Addition, ...]
    facts: dict[Package, Resolved]


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def resolve(
    base: Reader,
    toolchains: Sequence[Toolchain],
    requests: Sequence[Request],
    issue_folder: Path,
    builds: Set[str] = frozenset(),
) -> Outcome:
    """Resolve the requests and verify the result against the lock files.

    `builds` holds the digests of the packages that may be built for it.

    Raises `ValueError` when a resolver fails, changes another file or a
    setting, or gives facts on other packages than the ones that are new.
    """
    files: dict[str, str] = {}
    inputs: dict[str, str | None] = {}

    def read_base(path: str) -> str | None:
        text = base(path)
        inputs[path] = None if text is None else digest(text)
        return text

    def read(path: str) -> str | None:
        return files[path] if path in files else read_base(path)

    asked = {request.folder for request in requests}
    used = [toolchain for toolchain in toolchains if toolchain.folder in asked]
    resolved: list[Resolved] = []
    for toolchain in used:
        own = [item for item in requests if item.folder == toolchain.folder]
        with _working_folder(issue_folder) as folder:
            resolution = RESOLVERS[toolchain.name](read, toolchain, own, folder, builds)
        _check_files(toolchain, resolution.files)
        _check_changes(own, resolution.files, read)
        for path in resolution.files:
            read_base(path)
        files.update(resolution.files)
        resolved += resolution.packages
    additions = dict.fromkeys(
        addition
        for toolchain in used
        for addition in rule.additions(toolchain, read_base, read)
    )
    return Outcome(files, inputs, tuple(additions), _facts(resolved, additions))


@contextmanager
def _working_folder(issue_folder: Path) -> Iterator[Path]:
    """Give an empty folder, also after a run that died, and remove it again."""
    folder = issue_folder / _FOLDER
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _check_files(toolchain: Toolchain, files: Mapping[str, str]) -> None:
    allowed = {
        join(place, name)
        for place in places(toolchain.folder)
        for name in _FILES[toolchain.name]
    }
    if others := sorted(set(files) - allowed):
        raise ValueError(
            f"Resolving {toolchain.name} packages would change "
            f"{', '.join(map(shown, others))}, which is not its manifest or lock file."
        )


def _check_changes(
    requests: Sequence[Request], files: Mapping[str, str], read: Reader
) -> None:
    """Refuse a folder's requests when they change none of its files.

    Only the folder as a whole is checked: a request already met beside one
    that changes a file passes.
    """
    if any(read(path) != text for path, text in files.items()):
        return
    names = ", ".join(shown(request.name) for request in requests)
    raise ValueError(
        f"{names} {'is' if len(requests) == 1 else 'are'} already there in a "
        "version the request allows, so the request changes nothing. Comment "
        "`/wonka plan <guidance>` to plan afresh."
    )


def _facts(
    resolved: Sequence[Resolved], additions: Mapping[rule.Addition, None]
) -> dict[Package, Resolved]:
    """Return the facts by package, refusing any that do not match what is new."""
    facts: dict[Package, Resolved] = {}
    for item in resolved:
        if facts.setdefault(item.package, item) != item:
            raise ValueError(
                f"The resolver gave two answers on {_label(item.package)}."
            )
    new = {addition.package for addition in additions}
    if wrong := sorted(new ^ set(facts), key=lambda package: package.identity):
        raise ValueError(
            "The resolver's facts do not match what the lock file gains: "
            f"{', '.join(map(_label, wrong))}."
        )
    return facts


def _label(package: Package) -> str:
    return f"{shown(package.name)} {shown(package.version)}".strip()
