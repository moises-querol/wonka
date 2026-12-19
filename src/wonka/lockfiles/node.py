"""What `npm ci` fetches: `package-lock.json`, or `npm-shrinkwrap.json` before it.

`npm ci` compares `package.json` with the lock file by version only, so a
dependency there that names a URL, a git repository, or another package is
fetched even though the lock file names something else. Those count as
packages too.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

from wonka.lockfiles.model import (
    Inputs,
    Package,
    Reader,
    Table,
    canonical,
    inside,
    join,
    parse_json,
    places,
    reading,
    string,
    table,
)
from wonka.toolchain import NODE, NODE_LOCK, NODE_PACKAGE

SHRINKWRAP = "npm-shrinkwrap.json"
LOCKS = (NODE_LOCK, SHRINKWRAP)
CONFIG = ".npmrc"
_MODULES = "node_modules"
_BUNDLED = "bundled in its parent"
# The only lock file version that leaves out an empty list of packages.
_OLDEST_LOCK_VERSION = 1
_DEPENDENCIES = (
    "dependencies",
    "devDependencies",
    "optionalDependencies",
    "peerDependencies",
)
# A version range or a tag of the registry, or an override's `$name` reference.
_PLAIN = re.compile(r"[\w.*^~<>=| +-]*|\$.+", re.ASCII)


def read(read_file: Reader, folder: str) -> Inputs:
    """Return what a Node folder's install fetches."""
    inputs = Inputs()
    for place in places(folder):
        config = join(place, CONFIG)
        inputs.set(config, _config(read_file(config) or ""))
        projects = {place}
        for name in LOCKS:
            lock = join(place, name)
            text = read_file(lock)
            if text is None:
                continue
            with reading(lock):
                packages, local = parse_lock(text)
            inputs.add(lock, *packages)
            for path in local:
                project = inside(place, path)
                if project is None:
                    inputs.add(lock, Package(NODE, path, "", "outside the repository"))
                else:
                    projects.add(project)
        for project in projects:
            manifest = join(project, NODE_PACKAGE)
            text = read_file(manifest)
            if text is not None:
                with reading(manifest):
                    inputs.add(manifest, *parse_manifest(text, project))
    return inputs


def _config(text: str) -> list[str]:
    """Return the settings of an .npmrc in order, without comments and spacing."""
    lines = (line.strip() for line in text.splitlines())
    return [
        "=".join(part.strip() for part in line.split("=", 1))
        for line in lines
        if line and line[0] not in "#;"
    ]


def settings(text: str) -> list[str]:
    """Return the names of the settings of an .npmrc, which hold no secret."""
    return [line.partition("=")[0] for line in _config(text)]


def parse_lock(text: str) -> tuple[set[Package], set[str]]:
    """Return the packages of a lock file, and the paths of the local projects.

    Version 1 lists packages under `dependencies`, 3 under `packages`, and 2
    under both, of which npm 6 reads the first and later ones the second.
    """
    data = parse_json(text)
    listed = "packages" in data or "dependencies" in data
    if not listed and data.get("lockfileVersion") != _OLDEST_LOCK_VERSION:
        raise ValueError("it has neither packages nor dependencies")
    packages: set[Package] = set()
    projects: set[str] = set()
    locations = table(data, "packages")
    for location in locations:
        if not location:
            continue
        entry = table(locations, location)
        path, found, name = location.rpartition(f"{_MODULES}/")
        fetched = bool(found) or "resolved" in entry or "integrity" in entry
        if entry.get("link"):
            projects.add(string(entry, "resolved", required=True))
        elif fetched:
            packages.add(_package(string(entry, "name") or name, entry, "inBundle"))
        else:
            projects.add(path + name)
    _add_dependencies(table(data, "dependencies"), packages, projects)
    return packages, projects


def install_scripts(text: str) -> dict[Package, bool]:
    """Return whether each package has an install script, as the lock file says.

    One of version 1 does not say, so its packages are missing.
    """
    found: dict[Package, bool] = {}
    locations = table(parse_json(text), "packages")
    for location in locations:
        entry = table(locations, location)
        _, fetched, name = location.rpartition(f"{_MODULES}/")
        if fetched and not entry.get("link"):
            package = _package(string(entry, "name") or name, entry, "inBundle")
            marked = bool(entry.get("hasInstallScript"))
            found[package] = found.get(package, False) or marked
    return found


def _add_dependencies(
    dependencies: Table, packages: set[Package], projects: set[str]
) -> None:
    """Add what a version 1 table of dependencies, and those nested in it, hold."""
    for name in dependencies:
        entry = table(dependencies, name)
        path = _local_path(string(entry, "version"))
        if path is not None and not {"resolved", "integrity"} & set(entry):
            projects.add(path)
        else:
            packages.add(_package(name, entry, "bundled"))
        _add_dependencies(table(entry, "dependencies"), packages, projects)


def _package(name: str, entry: Table, bundled: str) -> Package:
    version = string(entry, "version")
    source = string(entry, "resolved")
    if ":" in version or "/" in version:
        # Version 1 puts a URL, a git repository, or an alias there.
        version, source = "", f"{version} {source}"
    if not source and entry.get(bundled):
        source = _BUNDLED
    integrity = " ".join(sorted(string(entry, "integrity").split()))
    hashes = frozenset({integrity} if integrity else ())
    return Package(NODE, name, version, source, hashes)


def parse_manifest(text: str, folder: str) -> set[Package]:
    """Return the dependencies of a package.json that npm fetches from elsewhere.

    Those are the ones that are neither a version of that name in the registry
    nor a path in the repository.
    """
    data = parse_json(text)
    specs = [
        pair
        for section in (*_DEPENDENCIES, "overrides")
        for pair in _specs(table(data, section))
    ]
    return {
        Package(NODE, name, "", f"{NODE_PACKAGE} {canonical(spec)}")
        for name, spec in specs
        if not (isinstance(spec, str) and _is_plain(spec, folder))
    }


def _specs(dependencies: Table) -> Iterator[tuple[str, Any]]:
    """Return each name and what it asks for, with the nested overrides."""
    for name, spec in dependencies.items():
        if isinstance(spec, dict):
            yield from _specs(spec)
        else:
            yield name, spec


def _is_plain(spec: str, folder: str) -> bool:
    if _PLAIN.fullmatch(spec):
        return not spec.startswith("..") or inside(folder, spec) is not None
    path = _local_path(spec)
    return path is not None and inside(folder, path) is not None


def _local_path(spec: str) -> str | None:
    """Return the path a `file:` or relative dependency names, or None."""
    # npm decodes a `%`, which could hide a way out of the repository.
    if "%" in spec or not spec.startswith(("file:", "./", "../")):
        return None
    return spec.removeprefix("file:")
