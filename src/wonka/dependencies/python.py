"""Adds packages to a uv project, and says what PyPI knows of what uv chose.

uv works on a copy of the base branch's manifests, in the toolchain's image and
with the isolation of an install. It builds nothing of the repository, and a
package only to learn what it needs, once a person accepted that for exactly
that package. So no other code runs before the packages are approved.
"""

from __future__ import annotations

import json
import posixpath
import re
import shutil
from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from email.parser import HeaderParser
from pathlib import Path
from subprocess import CompletedProcess
from typing import Any

from wonka import confined, environment, settings
from wonka.dependencies import pypi
from wonka.dependencies.checks import Resolved
from wonka.dependencies.resolution import Request, Resolution
from wonka.dependencies.uv_files import (
    METADATA_KEY,
    Metadata,
    check_restored,
    fix_version,
    forget_metadata,
    lock_versions,
    locked_metadata,
    tell_metadata,
    unlock_versions,
    untold_names,
)
from wonka.lockfiles import rule
from wonka.lockfiles.model import (
    LockFileError,
    Package,
    Reader,
    Table,
    canonical,
    inside,
    join,
    parse_toml,
    places,
    shown,
    string,
    table,
    tables,
)
from wonka.lockfiles.python import BUILT_FROM_SOURCE, parse_lock
from wonka.toolchain import Toolchain

_LOCK = "uv.lock"
_PROJECT = "pyproject.toml"
_CONFIG = "uv.toml"
_PYTHON_VERSION = ".python-version"
# What uv reads in a folder or one above it.
_READ = (_PROJECT, _LOCK, _CONFIG, _PYTHON_VERSION)
_PYPI_SOURCE = canonical({"registry": pypi.INDEX})
_CUTOFF_SETTINGS = ("exclude-newer", "exclude-newer-package")
# The parts of a range, as https://packaging.python.org writes them. A version
# alone means exactly that one.
_VERSION = r"\d+(?:\.\d+)*(?:(?:a|b|rc)\d+)?(?:\.post\d+)?(?:\.dev\d+)?(?:\.\*)?"
_CLAUSE = re.compile(rf"(~=|==|!=|<=|>=|<|>)? ?({_VERSION})")
_RANGE = re.compile(rf"{_CLAUSE.pattern}(?:(?:, ?| ){_CLAUSE.pattern})*")
_SHA256 = "sha256:"
_SHA256_HEX = re.compile(r"[0-9a-f]{64}")
# Where the build of an accepted package happens, in the folder uv runs in.
_REQUIREMENTS = "requirements.txt"
_BUILT = "built"
# uv names the package it would have to build to learn what it needs, ...
_NO_WHEEL = re.compile(r"Wheels are required for `([^`]+)`")
# ... or to install it.
_NOT_BUILT = re.compile(r"Distribution `([A-Za-z0-9._-]+)[^`]*` can't be installed")
_MAX_OUTPUT_CHARS = 2000


class _UvError(ValueError):
    """uv found no answer, perhaps as it may not build the `unbuilt` packages."""

    def __init__(self, message: str, unbuilt: Set[str] = frozenset()) -> None:
        super().__init__(message)
        self.unbuilt = unbuilt


def specifier(version: str) -> str:
    """Return a requested range as Python writes it, empty for any version."""
    if version and not _RANGE.fullmatch(version):
        raise ValueError(
            f"{shown(version)} is no Python version range, such as `>=1.2,<2`"
        )
    return ",".join(
        f"{operator or '=='}{number}" for operator, number in _CLAUSE.findall(version)
    )


def resolve(
    base: Reader,
    toolchain: Toolchain,
    requests: Sequence[Request],
    folder: Path,
    builds: Set[str],
) -> Resolution:
    """Have uv add the requests to the folder's own project, as `Resolver` says.

    uv prefers versions old enough to pass the check of their age. When that
    leaves it no answer, it may choose newer ones, which the check then shows.
    """
    files = _base_files(base, toolchain.folder)
    cutoff = _cutoff(files, toolchain.folder)
    work = _Work(files, toolchain, requests, folder, builds)
    try:
        changed, unread = work.choose(cutoff)
    except _UvError:
        if not cutoff:
            raise
        changed, unread = work.choose(())
    gained = [
        addition.package
        for addition in rule.additions(
            toolchain, base, lambda path: changed.get(path) or base(path)
        )
    ]
    packages = list(dict.fromkeys(gained))
    unbuilt = _needing_a_build(toolchain, folder) if packages else set()
    releases = pypi.releases(
        package.package_version for package in packages if _is_on_pypi(package)
    )
    return Resolution(
        changed,
        [
            replace(
                _facts(package, releases.get(package.package_version, {}), unbuilt),
                needs_build=package in unread,
            )
            for package in packages
        ],
    )


def _base_files(base: Reader, folder: str) -> dict[str, str]:
    """Return what uv reads of the project, by path from the repository's root.

    The lock file names the other projects of a workspace, so they need no
    search, and one it does not name changes nothing in it.
    """
    wanted = [join(place, name) for place in places(folder) for name in _READ]
    files = {path: text for path in wanted if (text := base(path)) is not None}
    for place in places(folder):
        lock = files.get(join(place, _LOCK))
        for path, _ in parse_lock(parse_toml(lock))[1] if lock else ():
            project = inside(place, path)
            if project is None:
                raise LockFileError(
                    f"{shown(path)} is outside the repository, so uv cannot read it."
                )
            manifest = join(project, _PROJECT)
            text = base(manifest)
            if text is not None:
                files[manifest] = text
    return files


def _cutoff(files: Mapping[str, str], folder: str) -> tuple[str, ...]:
    """Return the options that have uv choose only versions that are old enough.

    uv would also replace every locked package that is newer, so those are
    exempt. A project with a limit of its own keeps it.
    """
    days = settings.dependencies().min_age_days
    if not days or _limits_age(files, folder):
        return ()
    now = datetime.now(UTC)
    oldest = now - timedelta(days=days)
    newer = {
        str(entry.get("name"))
        for place in places(folder)
        if (lock := files.get(join(place, _LOCK)))
        for entry in tables(parse_toml(lock), "package")
        if "registry" in table(entry, "source") and not _is_older(entry, oldest)
    }
    options = ["--exclude-newer", _stamp(oldest)]
    for name in sorted(newer):
        options += ["--exclude-newer-package", f"{name}={_stamp(now)}"]
    return tuple(options)


def _limits_age(files: Mapping[str, str], folder: str) -> bool:
    for place in places(folder):
        project = parse_toml(files.get(join(place, _PROJECT), ""))
        config = parse_toml(files.get(join(place, _CONFIG), ""))
        for own in (table(table(project, "tool"), "uv"), config):
            if any(name in own for name in _CUTOFF_SETTINGS):
                return True
    return False


def _stamp(time: datetime) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_older(entry: dict[str, Any], oldest: datetime) -> bool:
    """Whether a locked package surely had all its files by then."""
    sdist = table(entry, "sdist")
    pinned = [*tables(entry, "wheels"), *([sdist] if sdist else [])]
    try:
        times = [datetime.fromisoformat(str(file["upload-time"])) for file in pinned]
        return bool(times) and max(times) <= oldest
    except (KeyError, ValueError, TypeError):
        return False


@dataclass
class _Work:
    """One project, whose files uv works on in `folder`, as often as it takes.

    `builds` holds the digests of the packages whose build code may run.
    """

    files: Mapping[str, str]
    toolchain: Toolchain
    requests: Sequence[Request]
    folder: Path
    builds: Set[str]

    def choose(self, cutoff: Sequence[str]) -> tuple[dict[str, str], set[Package]]:
        """Return the files uv changes, and the packages whose needs are unknown.

        uv can lock a package without a wheel only once it knows what the
        package needs. That comes from the base branch's lock file, or from a
        build a person allowed. Otherwise uv is told that it needs nothing, so
        that a person sees which exact version uv would build.
        """
        known = locked_metadata(self._locked(self.files))
        untold = self._untold()
        known = [item for item in known if item.name not in untold]
        told = {item.name for item in known}
        while True:
            try:
                changed = self._add(cutoff, known, told)
            except _UvError as error:
                missing = error.unbuilt - told - untold
                if not missing:
                    raise
                told |= missing
                continue
            packages = parse_lock(self._locked({**self.files, **changed}))[0]
            read = {(item.name, item.version) for item in known}
            unread = {
                package
                for package in packages
                if package.name in told and (package.name, package.version) not in read
            }
            allowed = [item for item in unread if item.digest in self.builds]
            if not allowed:
                return changed, unread
            known += [self._build(package) for package in allowed]

    @property
    def _root(self) -> str:
        """The folder of the lock file, whose settings count for uv."""
        folders = places(self.toolchain.folder)
        return next(
            (place for place in folders if join(place, _LOCK) in self.files),
            folders[0],
        )

    def _locked(self, files: Mapping[str, str]) -> Table:
        return parse_toml(files.get(join(self._root, _LOCK), ""))

    def _settings(self) -> tuple[str, str]:
        """Return the file uv reads its settings from, and the table in it."""
        config = join(self._root, _CONFIG)
        if config in self.files:
            return config, METADATA_KEY
        return join(self._root, _PROJECT), f"tool.uv.{METADATA_KEY}"

    def _untold(self) -> set[str]:
        path, _ = self._settings()
        settings = parse_toml(self.files.get(path, ""))
        if not path.endswith(_CONFIG):
            settings = table(table(settings, "tool"), "uv")
        manifests = [
            parse_toml(text)
            for path, text in self.files.items()
            if path.endswith(_PROJECT)
        ]
        own = tables(settings, METADATA_KEY)
        return untold_names(self._locked(self.files), manifests, own)

    def _add(
        self, cutoff: Sequence[str], known: Sequence[Metadata], told: Set[str]
    ) -> dict[str, str]:
        """Run uv on a fresh copy of the files, and return the ones it changed."""
        lock = join(self._root, _LOCK)
        files = dict(self.files)
        versions = [
            edit
            for path, text in files.items()
            if path.endswith(_PROJECT) and (edit := fix_version(path, text))
        ]
        for edit in versions:
            files[edit.path] = files[edit.path].replace(edit.old, edit.new, 1)
        if versions:
            fixed = {posixpath.dirname(edit.path) for edit in versions}
            projects = parse_lock(self._locked(self.files))[1]
            paths = [path for path, _ in projects if inside(self._root, path) in fixed]
            files[lock] = lock_versions(files[lock], paths)
        metadata = None
        if told:
            path, key = self._settings()
            metadata = tell_metadata(path, files[path], key, known, told)
            files[path] += metadata.new
        self._fill(files)
        # A name given here may be built, were uv not told what it needs.
        allowed = [f"--no-binary-package={name}" for name in sorted(told)]
        for development in (False, True):
            wanted = [
                f"{request.name}{specifier(request.version)}"
                for request in self.requests
                if request.development is development
            ]
            if wanted:
                group = ["--dev"] if development else []
                # Nothing after `--` can be an option.
                options = ["add", "--no-sync", "--no-build", *allowed, *group]
                self._uv([*options, *cutoff, "--", *wanted])
        if cutoff:
            # uv notes the cutoff in the lock file, which then fails the project's
            # own `uv lock --check`. Locking without it keeps the versions.
            self._uv(["lock", "--no-build", *allowed])
        result = {path: self._read(path) for path in files}
        if metadata:
            result[metadata.path] = metadata.undo(result[metadata.path])
            result[lock] = forget_metadata(result[lock], told)
            self._write(result)
            # What uv was told is gone, so this also proves that nothing needs it.
            self._uv(["lock", "--check", "--no-build"])
        for edit in versions:
            result[edit.path] = edit.undo(result[edit.path])
        if versions:
            result[lock] = unlock_versions(result[lock])
        for path, text in result.items():
            check_restored(path, text)
        return {
            path: text
            for path, text in result.items()
            if path.endswith((_PROJECT, _LOCK)) and text != self.files[path]
        }

    def _build(self, package: Package) -> Metadata:
        """Build exactly this package, and return what its metadata says.

        uv accepts only the file the lock file pins, and builds nothing else: a
        build requirement without a wheel is an error. The build may write
        anything in the folder, so only the metadata is read from it.
        """
        (pinned,) = package.hashes or ("",)
        sha256, _ = _pinned(pinned)
        index = json.loads(package.source.removesuffix(BUILT_FROM_SOURCE))["registry"]
        if not _SHA256_HEX.fullmatch(sha256):
            raise ValueError(
                f"{_label(package)} has no hash in the lock file, so Wonka cannot "
                "build exactly what was accepted."
            )
        requirement = f"{package.name}=={package.version} --hash={_SHA256}{sha256}\n"
        self._fill({join(self.toolchain.folder, _REQUIREMENTS): requirement})
        options = [
            *("--no-config", "--no-deps", "--require-hashes"),
            *("--only-binary=:all:", f"--no-binary={package.name}"),
            *(f"--default-index={index}", f"--target={_BUILT}", *self._python()),
        ]
        command = ["pip", "install", *options, "-r", _REQUIREMENTS]
        result = _run(self.toolchain, self.folder, command)
        if result.returncode:
            raise ValueError(
                f"uv could not build {_label(package)}, which a person accepted, so "
                f"no package was added: {_last(result.stderr)}"
            )
        built = join(self.toolchain.folder, _BUILT)
        found = [
            name
            for name in confined.folder_names(self.folder, built)
            if name.endswith(".dist-info")
        ]
        text = (
            confined.read_text(self.folder, join(join(built, found[0]), "METADATA"))
            if len(found) == 1
            else None
        )
        if text is None:
            raise ValueError(f"The build of {_label(package)} left no metadata.")
        headers = HeaderParser().parsestr(text)
        return Metadata(
            package.name,
            package.version,
            tuple(headers.get_all("Requires-Dist", [])),
            tuple(headers.get_all("Provides-Extra", [])),
            headers.get("Requires-Python", ""),
        )

    def _python(self) -> list[str]:
        """Ask for the Python the project uses, which may decide what a build needs."""
        for place in places(self.toolchain.folder):
            lines = self.files.get(join(place, _PYTHON_VERSION), "").splitlines()
            for line in lines:
                if line.strip() and not line.startswith("#"):
                    return [f"--python={line.strip()}"]
        project = parse_toml(self.files.get(join(self._root, _PROJECT), ""))
        wanted = string(table(project, "project"), "requires-python")
        return [f"--python={wanted}"] if wanted else []

    def _fill(self, files: Mapping[str, str]) -> None:
        """Leave only these files in the folder."""
        shutil.rmtree(self.folder)
        # The sandbox mounts a clone's history read-only, and uv needs none.
        (self.folder / ".git").mkdir(parents=True)
        self._write(files)

    def _write(self, files: Mapping[str, str]) -> None:
        for path, text in files.items():
            target = self.folder / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8", newline="")

    def _read(self, path: str) -> str:
        text = confined.read_text(self.folder, path)
        if text is None:
            raise _UvError(f"uv left no {shown(path)}.")
        return text

    def _uv(self, arguments: list[str]) -> None:
        result = _run(self.toolchain, self.folder, arguments)
        if result.returncode:
            raise _UvError(
                _explain(result.stderr), set(_NO_WHEEL.findall(result.stderr))
            )


def _run(
    toolchain: Toolchain, folder: Path, arguments: list[str]
) -> CompletedProcess[str]:
    command, timeout = ["uv", *arguments], settings.command_timeout()
    return environment.resolve_packages(folder, toolchain, command, timeout)


def _label(package: Package) -> str:
    return f"{shown(package.name)} {shown(package.version)}"


def _last(output: str) -> str:
    return output[-_MAX_OUTPUT_CHARS:].strip()


def _explain(output: str) -> str:
    """Say why uv found no answer, and what a person can do when it must build."""
    if unbuilt := _NO_WHEEL.search(output):
        name = shown(unbuilt[1])
        return (
            f"uv has no answer without building {name}, which has no wheel, and "
            "nothing is built before a person accepts it. Comment `/wonka plan "
            "<guidance>` to change what the plan asks for, or add the packages on "
            f"the base branch yourself. uv said: {_last(output)}"
        )
    if unbuilt := _NOT_BUILT.search(output):
        name = shown(unbuilt[1])
        return (
            f"uv would have to build {name} to learn its dependencies, "
            "such as when its pyproject.toml lists them as `dynamic`, and Wonka "
            "builds nothing while it looks for packages. Add the packages on the "
            "base branch yourself."
        )
    return f"uv could not add the packages: {_last(output)}"


def _needing_a_build(toolchain: Toolchain, folder: Path) -> set[str] | None:
    """Return the packages an install here would build, None when uv does not say.

    uv alone knows which wheels fit the image. It names one package at a time.
    """
    found: set[str] = set()
    while True:
        skipped = [f"--no-install-package={name}" for name in sorted(found)]
        options = ["--frozen", "--dry-run", "--no-build", "--no-install-workspace"]
        result = _run(toolchain, folder, ["sync", *options, *skipped])
        if not result.returncode:
            return found
        unbuilt = _NOT_BUILT.search(result.stderr)
        if unbuilt is None or unbuilt[1] in found:
            return None
        found.add(unbuilt[1])


def _is_on_pypi(package: Package) -> bool:
    """Whether the lock file says the package comes from PyPI's own index."""
    return package.source.removesuffix(BUILT_FROM_SOURCE) == _PYPI_SOURCE


def _facts(
    package: Package, release: pypi.Release | None, unbuilt: set[str] | None
) -> Resolved:
    """Compare the files the lock file pins with those PyPI lists.

    `release` is None when PyPI did not answer, and then what only it knows is
    None too. The date is that of the newest pinned file, as one can be added
    to an old release.
    """
    pinned = [_pinned(entry) for entry in package.hashes]
    listed = [release.get(url) if release else None for _, url in pinned]
    files = [file for file in listed if file is not None]
    complete = bool(pinned) and len(files) == len(pinned)
    verified = complete and all(
        file.sha256 == sha256 for file, (sha256, _) in zip(files, pinned, strict=True)
    )
    if package.source.endswith(BUILT_FROM_SOURCE):
        has_wheel: bool | None = False
    else:
        has_wheel = None if unbuilt is None else package.name not in unbuilt
    return Resolved(
        package,
        released=max(file.uploaded for file in files) if complete else None,
        from_public_registry=_is_on_pypi(package)
        and bool(pinned)
        and all(pypi.is_hosted(url) for _, url in pinned),
        hash_verified=None if release is None else verified,
        has_wheel=has_wheel,
        # Unpacking a wheel runs none of its code; building an sdist does.
        runs_code=None if has_wheel is None else not has_wheel,
        withdrawn=any(file.yanked for file in files),
    )


def _pinned(entry: str) -> tuple[str, str]:
    """Return the SHA-256 and the URL of a file the lock file pins.

    An entry with anything else, such as a second hash, matches no file.
    """
    digest, _, url = entry.partition(" ")
    return digest.removeprefix(_SHA256), url
