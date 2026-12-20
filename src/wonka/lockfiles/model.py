"""What every toolchain's lock file is read into, and helpers to read one strictly.

The readers fail closed: text that cannot be parsed, or has a shape they do not
expect, raises `LockFileError` naming the file.
"""

from __future__ import annotations

import hashlib
import json
import posixpath
import re
import tomllib
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, NamedTuple

# A file's text by its path from the repository's root, or None when missing. The
# base branch's also takes a path with a final slash, for the folders in it.
Reader = Callable[[str], str | None]
Table = dict[str, Any]
_MAX_SHOWN_CHARS = 80
# How the source of a requirement that only a project's build fetches begins.
BUILD_REQUIREMENT = "build requirement"
_MAX_REASON_CHARS = 200
_UNSAFE = re.compile(r"[^A-Za-z0-9@._/+:~=<>!,;*^-]")


class LockFileError(ValueError):
    """What an install would fetch is not approved, or cannot be read."""


class PackageVersion(NamedTuple):
    """A package version, wherever an install fetches it from."""

    ecosystem: str
    name: str
    version: str


@dataclass(frozen=True)
class Package:
    """A third-party package that an install fetches.

    `source` says where from, in the lock file's own terms, empty for the
    toolchain's registry. `hashes` holds one entry per file the lock file pins,
    with the file's URL where it names one.
    """

    ecosystem: str
    name: str
    version: str
    source: str = ""
    hashes: frozenset[str] = frozenset()

    @property
    def identity(self) -> tuple[str, str, str, str]:
        return (self.ecosystem, self.name, self.version, self.source)

    @property
    def digest(self) -> str:
        """Identify exactly this package, with its source and its hashes."""
        exact = canonical([*self.identity, *sorted(self.hashes)])
        return hashlib.sha256(exact.encode("utf-8")).hexdigest()

    @property
    def is_build_requirement(self) -> bool:
        """Whether `version` is only a range, from which each build picks anew."""
        return self.source.startswith(BUILD_REQUIREMENT)

    @property
    def package_version(self) -> PackageVersion:
        return PackageVersion(self.ecosystem, self.name, self.version)


@dataclass
class Inputs:
    """What decides which packages one folder's install fetches.

    `packages` holds each file's packages. `settings` holds the settings of
    each file that redirect an install or widen what it fetches, as JSON; a
    file with none has no entry.
    """

    packages: dict[str, set[Package]] = field(default_factory=dict)
    settings: dict[str, str] = field(default_factory=dict)

    def add(self, file: str, *packages: Package) -> None:
        self.packages.setdefault(file, set()).update(packages)

    def set(self, file: str, settings: object) -> None:
        if settings:
            self.settings[file] = canonical(settings)


def shown(text: str) -> str:
    """Make untrusted text safe for a message: bounded, with no markup or controls."""
    return _UNSAFE.sub("?", text[:_MAX_SHOWN_CHARS])


def canonical(value: object) -> str:
    """Write a parsed value so that only a change of meaning changes the text."""
    return json.dumps(value, sort_keys=True, default=str)


def places(folder: str) -> list[str]:
    """Return a folder and the ones above it, up to the repository's root.

    Every package manager here looks in the folders above for a workspace's
    root or for settings.
    """
    parts = [part for part in folder.split("/") if part not in ("", ".")]
    return ["/".join(parts[:end]) for end in range(len(parts), -1, -1)]


def join(folder: str, name: str) -> str:
    return posixpath.join(folder, name)


def inside(folder: str, path: str) -> str | None:
    """Return a path relative to `folder` from the root, or None when it leaves it."""
    joined = posixpath.normpath(posixpath.join(folder, path))
    if joined == ".." or joined.startswith(("/", "../")):
        return None
    return "" if joined == "." else joined


@contextmanager
def reading(file: str) -> Iterator[None]:
    """Turn any failure to make sense of a file into an error that names it."""
    try:
        yield
    except LockFileError:
        raise
    except (ValueError, RecursionError) as error:
        reason = _UNSAFE_REASON.sub("?", str(error))[:_MAX_REASON_CHARS]
        raise LockFileError(
            f"{shown(file)} cannot be read, so nothing is installed from it: "
            f"{type(error).__name__} {reason}"
        ) from error


# A parser's message may quote the file.
_UNSAFE_REASON = re.compile(r"[^A-Za-z0-9 @._/+:=,()-]")


def parse_toml(text: str) -> Table:
    return tomllib.loads(text)


def parse_json(text: str) -> Table:
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("it does not hold a JSON object")
    return data


def table(data: Mapping[str, Any], key: str) -> Table:
    """Return a table of `data`, empty when it has none."""
    value = data.get(key, {})
    if not isinstance(value, dict):
        raise ValueError(f"{key} is not a table")
    return value


def tables(data: Mapping[str, Any], key: str) -> list[Table]:
    """Return a list of tables of `data`, empty when it has none."""
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise ValueError(f"{key} is not a list of tables")
    return value


def string(data: Mapping[str, Any], key: str, *, required: bool = False) -> str:
    """Return a string of `data`, empty when it has none and need not."""
    value = data.get(key)
    if value is None and not required:
        return ""
    if not isinstance(value, str) or (required and not value):
        raise ValueError(f"{key} is missing or not a string")
    return value
