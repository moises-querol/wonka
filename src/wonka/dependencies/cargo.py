"""Adds crates to a cargo project, and says what crates.io knows of them.

cargo works on a copy of the base branch's manifests and lock file, in the
toolchain's image and with the isolation of an install. It only resolves, which
compiles nothing and runs no code of a crate.

A manifest, or cargo's configuration, may hold a token in an address, and cargo
may quote it, so nothing cargo prints is repeated or logged but reasons of a
strict form.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping, Sequence, Set
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

from wonka import confined, environment, settings
from wonka.dependencies import crates, semver
from wonka.dependencies.checks import Resolved
from wonka.dependencies.resolution import Request, Resolution
from wonka.dependencies.working_copy import fill
from wonka.lockfiles import rule
from wonka.lockfiles.model import (
    LockFileError,
    Package,
    Reader,
    Table,
    inside,
    join,
    parse_toml,
    places,
    reading,
    shown,
    string,
    table,
    tables,
)
from wonka.lockfiles.rust import CONFIGS, parse_lock
from wonka.toolchain import RUST_LOCK, RUST_MANIFEST, Toolchain, rust_version

# What the resolve leaves to a person: these change where crates come from.
_REDIRECTS = ("paths", "patch", "source", "include")
# A fresh home, as the one an issue's tests share could hold a configuration
# that an agent's code wrote. It is gone with the container.
_VARIABLES = {
    "CARGO_HOME": "/tmp/cargo",  # noqa: S108 - inside the container
    "CARGO_TERM_COLOR": "never",
    "RUSTUP_AUTO_INSTALL": "0",
}
# Only cargo from Rust 1.100 on knows it; the check of the age does not rely on it.
_MIN_AGE = "CARGO_REGISTRY_GLOBAL_MIN_PUBLISH_AGE"
_DEPENDENCIES = "dependencies"
_DEVELOPMENT = "dev-dependencies"
_SECTIONS = (
    _DEPENDENCIES,
    *(_DEVELOPMENT, "dev_dependencies"),
    *("build-dependencies", "build_dependencies"),
)
# What an entry has when its crate does not come from crates.io alone.
_ELSEWHERE = {"git", "path", "registry", "registry-index", "workspace"}
# Where cargo looks for a target that names no file.
_TARGETS = {
    "bin": "src/bin",
    "example": "examples",
    "test": "tests",
    "bench": "benches",
}
_LIBRARY = "src/lib.rs"
_BUILD_SCRIPT = "build.rs"
_SOURCE_SUFFIX = ".rs"
_MAGIC = re.compile(r"[*?\[]")
_PACKAGE_NAME = re.compile(r"[\w][\w-]*")
# The reasons cargo gives that hold only names, versions, and ranges.
_NAMES = r"`[\w.^~<>=|*, \"+-]+`"
_REASONS = re.compile(
    rf"failed to select a version for (?:the requirement )?{_NAMES}"
    rf"|no matching package (?:named )?{_NAMES} found"
    rf"|the package {_NAMES} links to the native library {_NAMES}"
    r"|requires rustc [\d.]+"
    r"|feature `[\w-]+` is required"
    r"|no such (?:sub)?command: `add`"
    r"|lock file version `?\d+`? (?:was found|requires)",
)
_MAX_REASONS = 4
# What a manifest without an edition has, which `cargo add` may write out.
_IMPLIED_EDITION = "2015"
# Tells whether a range can be read, whatever it allows.
_ANY_VERSION = "1.0.0"


class _CargoError(ValueError):
    """cargo found no answer."""


@dataclass(frozen=True)
class _Wanted:
    """What cargo is asked for: a crate, and a range unless the workspace has it."""

    name: str
    range: str
    development: bool

    def __str__(self) -> str:
        return f"{self.name}@{self.range}" if self.range else self.name


@dataclass(frozen=True)
class _Limits:
    """Which versions Wonka prefers: old enough, and for the project's Rust."""

    days: int
    latest: datetime
    rust: str | None

    def newest(self, versions: Sequence[crates.Version]) -> crates.Version | None:
        """Return the newest version to prefer, None when none is old enough."""
        fitting = [
            version
            for version in versions
            if not version.yanked
            and "-" not in version.number
            and self.is_old(version)
            and _takes_rust(version, self.rust)
        ]
        return max(
            fitting, key=lambda item: semver.precedence(item.number), default=None
        )

    def is_old(self, version: crates.Version) -> bool:
        return not self.days or (
            version.published is not None and version.published <= self.latest
        )


def specifier(version: str) -> str:
    """Return a requested range as cargo takes it, empty for any version."""
    if version:
        try:
            semver.allows(version, _ANY_VERSION)
        except ValueError as error:
            raise ValueError(
                f"{shown(version)} is no cargo version range, such as `1.2` or "
                "`>=1.2, <2`"
            ) from error
    return version


def resolve(
    base: Reader,
    toolchain: Toolchain,
    requests: Sequence[Request],
    folder: Path,
    builds: Set[str],
) -> Resolution:
    """Have cargo add the requests to the folder's own package, as `Resolver` says.

    `builds` stays unused, as nothing is built to learn what a crate needs.
    """
    place = places(toolchain.folder)[0]
    files = _base_files(base, place)
    manifest = _parsed(files, place)
    if "package" not in manifest:
        raise LockFileError(
            f"{shown(join(place, RUST_MANIFEST))} holds only a workspace, and a plan "
            "cannot say which of its packages needs a crate. Add it on the base "
            "branch yourself."
        )
    days = settings.dependencies().min_age_days
    limits = _Limits(
        days, datetime.now(UTC) - timedelta(days=days), _rust(base, place, manifest)
    )
    try:
        listed = {item.name: crates.versions(item.name) for item in requests}
    except crates.CratesError as error:
        raise ValueError(f"The plan's crates could not be looked up: {error}") from (
            error
        )
    locked = _locked(files[join(place, RUST_LOCK)])
    wanted = [
        _wanted(request, manifest, listed[request.name], locked, limits)
        for request in requests
    ]
    run = _Run(toolchain, place, files, folder, wanted)
    try:
        changed = run.add(listed, limits, locked, limited=bool(days))
    except _CargoError:
        if not days:
            raise
        # Only versions that are too new may fit, which their check then shows.
        changed = run.add(listed, limits, locked, limited=False)
    _check_manifest(manifest, _parsed({**files, **changed}, place), wanted, place)
    packages = dict.fromkeys(
        addition.package
        for addition in rule.additions(
            toolchain, base, lambda path: changed.get(path) or base(path)
        )
    )
    known = crates.releases(
        package.package_version
        for package in packages
        if package.source == crates.SOURCE
    )
    return Resolution(
        changed,
        [
            _facts(package, known.get(package.package_version, crates.Release()))
            for package in packages
        ],
    )


def _parsed(files: Mapping[str, str], place: str) -> Table:
    path = join(place, RUST_MANIFEST)
    with reading(path):
        return parse_toml(files.get(path, ""))


def _locked(lock: str) -> dict[str, set[str]]:
    """Return the versions from crates.io that a lock file has, by name."""
    versions: dict[str, set[str]] = {}
    for package in parse_lock(lock):
        if package.source == crates.SOURCE:
            versions.setdefault(package.name, set()).add(package.version)
    return versions


def _base_files(base: Reader, place: str) -> dict[str, str]:
    """Return what cargo reads of the project, by path from the repository's root.

    Those are the manifests of the folder, of its workspace's packages, and of
    each local dependency, with an empty file where one of them must have code.
    """
    lock = join(place, RUST_LOCK)
    files = {join(place, CONFIGS[0]): _config(base, place)}
    if (text := base(lock)) is None:
        raise LockFileError(f"The base branch has no {shown(lock)}.")
    files[lock] = text
    with reading(lock):
        parse_lock(text)
    waiting, seen = [place], set[str]()
    empty: list[str] = []
    while waiting:
        project = waiting.pop()
        if project in seen:
            continue
        seen.add(project)
        path = join(project, RUST_MANIFEST)
        if (text := base(path)) is None:
            continue
        files[path] = text
        with reading(path):
            data = parse_toml(text)
            local = [*_local(data), *_members(base, project, data)]
            empty += [
                found
                for name in _sources(data)
                if (found := inside(project, name)) is not None
            ]
        for name in local:
            found = inside(project, name)
            if found is None:
                raise LockFileError(
                    f"{shown(name)} is outside the repository, so cargo cannot read it."
                )
            waiting.append(found)
    _check_workspace(base, place, _parsed(files, place))
    return {**dict.fromkeys(empty, ""), **files}


def _config(base: Reader, place: str) -> str:
    """Return the part of cargo's configuration that a resolve needs.

    That is where other registries are, which the manifests name. All else is
    left out, such as programs that cargo would run and logins.
    """
    registries: dict[str, str] = {}
    for above in reversed(places(place)):
        for name in CONFIGS:
            path = join(above, name)
            with reading(path):
                config = parse_toml(base(path) or "")
                found = [key for key in _REDIRECTS if config.get(key)]
                if "lockfile-path" in table(config, "resolver"):
                    found.append("resolver")
                if not found:
                    own = table(config, "registries")
                    for registry in own:
                        index = string(table(own, registry), "index")
                        # cargo knows where crates.io is.
                        if index and registry != "crates-io":
                            registries[registry] = index
            if found:
                raise LockFileError(
                    f"{shown(path)} sets {' and '.join(found)}, which changes where "
                    "crates come from, so Wonka adds none. Add them on the base "
                    "branch yourself."
                )
    return "".join(
        f"[registries.{_quoted(name)}]\nindex = {_quoted(index)}\n"
        for name, index in registries.items()
    )


def _quoted(text: str) -> str:
    """Write a text for TOML, whose basic strings take JSON's escapes."""
    return json.dumps(text, ensure_ascii=False)


def _check_workspace(base: Reader, place: str, manifest: Table) -> None:
    """Refuse a folder whose lock file cargo would not use.

    cargo takes that of the workspace a folder belongs to, which it looks for
    in the folders above.
    """
    if string(table(manifest, "package"), "workspace"):
        raise LockFileError(
            f"{shown(join(place, RUST_MANIFEST))} belongs to another folder's "
            "workspace, whose lock file cargo uses. Name that folder in the plan."
        )
    if "workspace" in manifest:
        return
    for above in places(place)[1:]:
        path = join(above, RUST_MANIFEST)
        with reading(path):
            data = parse_toml(base(path) or "")
            left_out = [
                inside(above, name)
                for name in _texts(table(data, "workspace"), "exclude")
            ]
        if "workspace" not in data:
            continue
        if any(name in places(place) for name in left_out if name):
            return
        raise LockFileError(
            f"{shown(place)} lies in the workspace of {shown(path)}, whose lock file "
            "cargo uses. Name that folder in the plan, or exclude this one there."
        )


def _texts(data: Table, key: str) -> list[str]:
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"{key} is not a list of text")
    return value


def _members(base: Reader, place: str, manifest: Table) -> Iterator[str]:
    """Return the folders of a workspace's packages, with each pattern resolved."""
    for pattern in _texts(table(manifest, "workspace"), "members"):
        parts = PurePosixPath(pattern).parts
        if "**" in parts:
            raise ValueError("a workspace member with `**` is not supported")
        found = [""]
        for part in parts:
            if _MAGIC.search(part):
                found = [
                    join(folder, name)
                    for folder in found
                    for name in _folders(base, join(place, folder))
                    if fnmatchcase(name, part)
                ]
            else:
                found = [join(folder, part) for folder in found]
        yield from found


def _folders(base: Reader, folder: str) -> list[str]:
    relative = inside("", folder)
    if relative is None:
        return []
    return (base(f"{relative}/") or "").splitlines()


def _tables_of(manifest: Table) -> Iterator[Table]:
    """Return each table of dependencies."""
    targets = table(manifest, "target")
    for holder in (manifest, *(table(targets, name) for name in targets)):
        for section in _SECTIONS:
            yield table(holder, section)
    yield table(table(manifest, "workspace"), _DEPENDENCIES)
    patches = table(manifest, "patch")
    for name in patches:
        yield table(patches, name)
    yield table(manifest, "replace")


def _local(manifest: Table) -> Iterator[str]:
    """Return the folders of the local dependencies a manifest names."""
    for entries in _tables_of(manifest):
        for entry in entries.values():
            if isinstance(entry, dict) and (path := string(entry, "path")):
                yield path


def _sources(manifest: Table) -> Iterator[str]:
    """Return the files of code without which cargo refuses a manifest."""
    if "package" not in manifest:
        return
    yield _LIBRARY
    package = table(manifest, "package")
    if package.get("links") and "build" not in package:
        yield _BUILD_SCRIPT
    found = [(table(manifest, "lib"), "")]
    for kind, folder in _TARGETS.items():
        found += [(target, folder) for target in tables(manifest, kind)]
    for target, folder in found:
        path, name = string(target, "path"), string(target, "name")
        if path.endswith(_SOURCE_SUFFIX):
            yield path
        elif not path and folder and name:
            yield f"{folder}/{name}{_SOURCE_SUFFIX}"


def _rust(base: Reader, place: str, manifest: Table) -> str | None:
    """Return the earliest Rust the project takes, else the one it is built with."""
    package = table(manifest, "package")
    declared = package.get("rust-version")
    if isinstance(declared, dict):
        shared = table(table(manifest, "workspace"), "package")
        declared = shared.get("rust-version")
    if isinstance(declared, str):
        return declared
    return rust_version(lambda name: base(join(place, name)))


def _takes_rust(version: crates.Version, rust: str | None) -> bool:
    if version.rust is None or rust is None:
        return True
    try:
        own = [int(part) for part in rust.split(".")]
        needed = [int(part) for part in version.rust.split(".")]
    except ValueError:
        return True
    return needed[: len(own)] <= own


def _wanted(
    request: Request,
    manifest: Table,
    listed: Sequence[crates.Version],
    locked: Mapping[str, Set[str]],
    limits: _Limits,
) -> _Wanted:
    """Return what to ask cargo for, with a range that Wonka chose if need be."""
    name = request.name
    runs = name in table(manifest, _DEPENDENCIES)
    # A crate that runs already would gain a second entry for development.
    development = request.development and not runs
    entry = table(manifest, _DEVELOPMENT if development else _DEPENDENCIES).get(name)
    if isinstance(entry, dict) and (other := sorted(_ELSEWHERE & set(entry))):
        raise ValueError(
            f"{shown(name)} is there already, with a {other[0]} entry that Wonka does "
            "not change. Change it on the base branch yourself."
        )
    shared = table(table(manifest, "workspace"), _DEPENDENCIES)
    if request.version or (name in shared and entry is None):
        return _Wanted(name, request.version, development)
    own = sorted(locked.get(name, ()), key=semver.precedence)
    if own and entry is None:
        # Another crate brought it, so that version is the one to share.
        return _Wanted(name, _plain(own[-1]), development)
    newest = limits.newest(listed) or max(
        listed,
        key=lambda item: (
            not item.yanked,
            "-" not in item.number,
            _takes_rust(item, limits.rust),
            semver.precedence(item.number),
        ),
    )
    chosen = max([newest.number, *own], key=semver.precedence)
    return _Wanted(name, _plain(chosen), development)


def _plain(version: str) -> str:
    """Return a version without its build metadata, which no range has."""
    return version.partition("+")[0]


@dataclass(frozen=True)
class _Run:
    """cargo on copies of one project."""

    toolchain: Toolchain
    place: str
    files: Mapping[str, str]
    folder: Path
    wanted: Sequence[_Wanted]

    def add(
        self,
        listed: Mapping[str, Sequence[crates.Version]],
        limits: _Limits,
        locked: Mapping[str, Set[str]],
        *,
        limited: bool,
    ) -> dict[str, str]:
        """Add the crates to a fresh copy, and return the files that changed."""
        fill(self.folder, self.files)
        variables = dict(_VARIABLES)
        if limited:
            variables[_MIN_AGE] = f"{limits.days} days"
        package = string(table(_parsed(self.files, self.place), "package"), "name")
        if not _PACKAGE_NAME.fullmatch(package):
            raise ValueError(f"{shown(self._path(RUST_MANIFEST))} names no package.")
        for development in (False, True):
            names = [
                str(item) for item in self.wanted if item.development is development
            ]
            if names:
                flags = [f"--package={package}", *(["--dev"] if development else [])]
                self._must(["cargo", "add", *flags, *names], variables)
        # Locks what is new and nothing else, should `cargo add` not have.
        self._must(["cargo", "update", "--workspace"], variables)
        if limits.days:
            self._lower(listed, limits, locked, variables)
        changed = {}
        for name in (RUST_MANIFEST, RUST_LOCK):
            path = self._path(name)
            text = self._text(name)
            if text != self.files[path]:
                changed[path] = text
        return changed

    def _lower(
        self,
        listed: Mapping[str, Sequence[crates.Version]],
        limits: _Limits,
        locked: Mapping[str, Set[str]],
        variables: Mapping[str, str],
    ) -> None:
        """Move a requested crate that is too new to its newest older version.

        cargo before Rust 1.100 takes the newest. A version that does not go
        with the other crates leaves the lock file as it is.
        """
        for item in self.wanted:
            if not item.range:
                continue
            now = _locked(self._text(RUST_LOCK)).get(item.name, set())
            fitting = [
                version
                for version in listed[item.name]
                if semver.allows(item.range, version.number)
            ]
            chosen = limits.newest(fitting)
            for version in fitting:
                if (
                    chosen is not None
                    and version.number in now - locked.get(item.name, set())
                    and not limits.is_old(version)
                ):
                    spec = f"{item.name}@{version.number}"
                    precise = f"--precise={chosen.number}"
                    self._cargo(["cargo", "update", precise, spec], variables)

    def _path(self, name: str) -> str:
        return join(self.place, name)

    def _text(self, name: str) -> str:
        text = confined.read_text(self.folder, self._path(name))
        if text is None:
            raise ValueError(f"cargo left no {shown(self._path(name))}.")
        return text

    def _must(self, command: list[str], variables: Mapping[str, str]) -> None:
        error = self._cargo(command, variables)
        if error is not None:
            raise _CargoError(_explain(error, self.wanted))

    def _cargo(self, command: list[str], variables: Mapping[str, str]) -> str | None:
        """Run cargo, and return what it printed if it failed."""
        result = environment.resolve_packages(
            self.folder,
            self.toolchain,
            command,
            settings.command_timeout(),
            private=True,
            variables=variables,
        )
        return result.stderr if result.returncode else None


def _explain(output: str, wanted: Sequence[_Wanted]) -> str:
    """Say why cargo found no answer, without repeating all it printed."""
    asked = ", ".join(f"`{shown(str(item))}`" for item in wanted)
    reasons = list(dict.fromkeys(_REASONS.findall(output)))[:_MAX_REASONS]
    said = f": {'; '.join(reasons)}" if reasons else ""
    return (
        f"cargo could not add {asked}{said}. Comment `/wonka plan <guidance>` to "
        "change what the plan asks for. Wonka shows no more of what cargo said, as it "
        "may hold an address with a login."
    )


def _check_manifest(
    before: Table, after: Table, wanted: Sequence[_Wanted], place: str
) -> None:
    """Refuse any change of the manifest but to its dependencies."""
    path = shown(join(place, RUST_MANIFEST))
    if _others(before) != _others(after):
        raise ValueError(f"cargo changed more of {path} than its dependencies.")
    for item in wanted:
        section = _DEVELOPMENT if item.development else _DEPENDENCIES
        if item.name not in table(after, section):
            raise ValueError(f"cargo did not add {shown(item.name)} to {path}.")


def _others(manifest: Table) -> Table:
    """Return all but the dependencies, with the edition that cargo writes out."""
    others = {
        key: value
        for key, value in manifest.items()
        if key not in (_DEPENDENCIES, _DEVELOPMENT)
    }
    return others | {
        "package": {"edition": _IMPLIED_EDITION} | table(manifest, "package")
    }


def _facts(package: Package, release: crates.Release | None) -> Resolved:
    """Compare the checksum the lock file has with that of the crate's archive.

    `release` is None when crates.io did not answer.
    """
    public = package.source == crates.SOURCE
    if release is None:
        return Resolved(package, from_public_registry=public)
    return Resolved(
        package,
        released=release.published,
        from_public_registry=public and release != crates.Release(),
        hash_verified=package.hashes == {release.checksum} and bool(release.checksum),
        runs_code=release.runs_code,
        withdrawn=release.yanked,
    )
