"""What a plan asks of a language's resolver, and what the resolver answers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from wonka.dependencies.checks import Resolved
from wonka.lockfiles.model import Reader
from wonka.toolchain import Toolchain


@dataclass(frozen=True)
class Request:
    """A package a plan asks for, its name and range checked to be plain ones.

    `version` is empty for any version, and `folder` is a toolchain's.
    """

    name: str
    version: str
    folder: str
    development: bool


@dataclass(frozen=True)
class Resolution:
    """What a resolver answers.

    `files` maps each file it changes, by its path from the repository's root,
    to its new text. `packages` holds the registry's facts on each package the
    lock file gains, the ones other packages need included.
    """

    files: Mapping[str, str]
    packages: Sequence[Resolved]


class Resolver(Protocol):
    """Resolves the requests for one toolchain's folder.

    It runs the build code of only the packages whose `Package.digest` is in
    `builds`, and of no other. One it would have to build to learn what else it
    needs has `needs_build` set in the answer, which is then not complete.

    `base` reads the base branch's files. `folder` is an empty one beside the
    issue's clone, where a container can work as in a clone; it is removed
    afterwards. The answer should be the same while the base's files and the
    registry are. A failure raises `ValueError`, but a fact the registry did not
    give is None, so that a person can decide.
    """

    def __call__(
        self,
        base: Reader,
        toolchain: Toolchain,
        requests: Sequence[Request],
        folder: Path,
        builds: Set[str],
    ) -> Resolution: ...
