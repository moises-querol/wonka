"""What `uv sync --frozen` fetches: `uv.lock`, and what builds its own projects.

uv builds a project of the repository, such as an editable root, in an isolated
environment, whose build requirements it resolves anew: `uv.lock` does not
hold them, so they count as packages here.
"""

from __future__ import annotations

import re
from typing import Any

from wonka.lockfiles.model import (
    BUILD_REQUIREMENT,
    Inputs,
    Package,
    Reader,
    Table,
    canonical,
    inside,
    join,
    parse_toml,
    places,
    reading,
    string,
    table,
    tables,
)
from wonka.toolchain import PYTHON

LOCKS = ("uv.lock",)
_PROJECT = "pyproject.toml"
_CONFIG = "uv.toml"
# The sources a package can have: in the repository, or from elsewhere.
_LOCAL = ("editable", "virtual", "directory")
_SOURCES = (*_LOCAL, "registry", "git", "url", "path")
# Ends the source of a package that the lock file has no wheel of.
BUILT_FROM_SOURCE = " built from source"
# What uv builds a project without a [build-system] with.
_DEFAULT_BUILD = ["setuptools>=40.8.0"]
# The settings an install from a lock file does not read, or that only name
# parts of it. `sources` counts with the build requirement it redirects.
_HARMLESS = frozenset(
    {
        "build-backend",
        "conflicts",
        "constraint-dependencies",
        "default-groups",
        "dependency-groups",
        "dev-dependencies",
        "environments",
        "exclude-dependencies",
        "managed",
        "override-dependencies",
        "package",
        "required-environments",
        "required-version",
        "sources",
        "workspace",
    }
)
_REQUIREMENT = re.compile(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)(.*)", re.DOTALL)


def read(read_file: Reader, folder: str) -> Inputs:
    """Return what a Python folder's install fetches."""
    inputs = Inputs()
    sources: Table = {}
    for place in reversed(places(folder)):
        config = join(place, _CONFIG)
        with reading(config):
            inputs.set(config, _settings(parse_toml(read_file(config) or "")))
        sources |= _project(read_file, place, inputs)[1]
    for place in places(folder):
        lock = join(place, "uv.lock")
        text = read_file(lock)
        if text is None:
            continue
        with reading(lock):
            data = parse_toml(text)
            packages, projects = parse_lock(data)
            inputs.set(lock, table(data, "manifest").get("build-constraints"))
        inputs.add(lock, *packages)
        for path, built in projects:
            project = inside(place, path)
            if project is None:  # `parse_lock` cannot know the repository's root.
                inputs.add(lock, Package(PYTHON, path, "", "outside the repository"))
                continue
            requires, own = _project(read_file, project, inputs)
            if built:
                inputs.add(lock, *build_requirements(requires, sources | own))
    return inputs


def parse_lock(data: Table) -> tuple[set[Package], set[tuple[str, bool]]]:
    """Return the packages of a `uv.lock`, and the paths of the local projects.

    Each path comes with whether uv builds the project to install it.
    """
    packages: set[Package] = set()
    projects: set[tuple[str, bool]] = set()
    # uv still reads the key's first name.
    for entry in (*tables(data, "package"), *tables(data, "distribution")):
        name = string(entry, "name", required=True)
        source = table(entry, "source")
        kinds = [kind for kind in _SOURCES if kind in source]
        if len(kinds) != 1:
            raise ValueError(f"the source of {name} is not one uv writes")
        if kinds[0] in _LOCAL:
            path = string(source, kinds[0], required=True)
            projects.add((path, kinds[0] != "virtual"))
            continue
        wheels = tables(entry, "wheels")
        sdist = table(entry, "sdist")
        where = canonical(source)
        if sdist and not wheels:
            # uv then runs the package's build, with requirements of its own.
            where += BUILT_FROM_SOURCE
        files = [*wheels, *([sdist] if sdist else [])]
        hashes = frozenset(_file(file) for file in files)
        version = string(entry, "version")
        packages.add(Package(PYTHON, name, version, where, hashes))
    return packages, projects


def _file(file: Table) -> str:
    """Describe one file of a package: its hash, if it has one, and its place."""
    where = [string(file, key) for key in ("url", "path", "filename")]
    digest = string(file, "hash") or "no hash"
    compressed = string(table(file, "zstd"), "hash")
    return " ".join(filter(None, (digest, compressed, *where)))


def _project(read_file: Reader, folder: str, inputs: Inputs) -> tuple[list[str], Table]:
    """Return a project's build requirements and sources, noting its settings."""
    file = join(folder, _PROJECT)
    with reading(file):
        data = parse_toml(read_file(file) or "")
        uv = table(table(data, "tool"), "uv")
        inputs.set(file, _settings(uv))
        requires: Any = _DEFAULT_BUILD
        if "build-system" in data:
            requires = table(data, "build-system").get("requires", _DEFAULT_BUILD)
        if not isinstance(requires, list) or not all(
            isinstance(item, str) for item in requires
        ):
            raise ValueError("build-system.requires is not a list of strings")
        sources = table(uv, "sources")
        return requires, {normal(name): sources[name] for name in sources}


def _settings(uv: Table) -> Table:
    return {key: value for key, value in uv.items() if key not in _HARMLESS}


def build_requirements(requires: list[str], sources: Table) -> set[Package]:
    """Return the build requirements as packages, with the source uv gives each."""
    packages = set()
    for requirement in requires:
        found = _REQUIREMENT.fullmatch(requirement)
        name, rest = (found[1], found[2]) if found else (requirement, "")
        rest = "".join(rest.split())
        version, where = ("", rest) if "@" in rest else (rest, "")
        redirect = sources.get(normal(name))
        if redirect is not None:
            where += canonical(redirect)
        packages.add(
            Package(PYTHON, normal(name), version, f"{BUILD_REQUIREMENT} {where}")
        )
    return packages


def normal(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()
