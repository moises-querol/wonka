"""The package caches of one issue, beside its clone, and their variables.

Each cache belongs to one issue and sits in the issue's folder, beside its
clone, and is mounted at its host path, so it needs no folder of the host's
home. Only an install writes a cache; every later command mounts it read-only.
So a hostile install can only poison its own issue's caches, never another
issue's. Go's build cache is the one cache a later command writes, so each
issue has its own too.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from wonka.settings import workspace_root
from wonka.toolchain import GO, GO_WRITABLE_MODULE_CACHE, NODE, RUST, Toolchain

# The uv cache of one issue, which the install fills.
_UV_CACHE_DIRECTORY = ".uv-cache"
# The Pythons uv downloads, inside that cache, which the clone's `.venv` links to.
_UV_PYTHON_DIRECTORY = "python"
# The Go module cache of one issue, read-only after its install.
_GO_CACHE_DIRECTORY = ".go-cache"
_GO_MODULE_CACHE = "mod"
# The Go build cache of one issue, which Go writes on every build.
_GO_BUILD_CACHE = ".go-build"
# The cargo home of one issue, which holds the registry and git caches its
# install fills, read-only after it.
_CARGO_CACHE_DIRECTORY = ".cargo-cache"
# The npm cache of one issue, which its install fills.
_NPM_CACHE_DIRECTORY = ".npm-cache"
# The caches a pre-change version kept for a whole repository's issues, which
# only `clean` and `store_scale.py` read now, to sweep them.
CACHE_DIRECTORIES = (
    _UV_CACHE_DIRECTORY,
    _GO_CACHE_DIRECTORY,
    _CARGO_CACHE_DIRECTORY,
    _NPM_CACHE_DIRECTORY,
)
# npm stays quiet about its own updates and the registry's audit, which an
# offline command could not reach anyway.
NPM_VARIABLES = {
    "npm_config_update_notifier": "false",
    "npm_config_audit": "false",
    "npm_config_fund": "false",
}


@dataclass(frozen=True)
class Caches:
    """The caches a container mounts, writable or read-only, and their variables."""

    variables: dict[str, str]
    writable: tuple[Path, ...] = ()
    readonly: tuple[Path, ...] = ()


def is_go(toolchain: Toolchain | None) -> bool:
    """Whether the toolchain runs Go, whose image keeps `go` in its own folders."""
    return toolchain is not None and toolchain.name == GO


def is_rust(toolchain: Toolchain | None) -> bool:
    """Whether the toolchain runs Rust, whose image keeps cargo in its own folder."""
    return toolchain is not None and toolchain.name == RUST


def is_node(toolchain: Toolchain | None) -> bool:
    """Whether the toolchain runs Node, whose npm needs its cache and quiet."""
    return toolchain is not None and toolchain.name == NODE


def repository_folder(slug: str) -> Path:
    """Return a repository's folder of the workspace.

    It held the caches of a pre-change version's issues; `clean` reads it only
    to sweep what such a version left there.
    """
    return workspace_root() / slug


def _issue_path(clone: Path, directory: str) -> Path:
    """Return a cache of the issue whose clone is `clone`, without creating it."""
    return clone.parent / directory


def _issue_cache(clone: Path, directory: str) -> Path:
    """Create and return a cache of the issue whose clone is `clone`."""
    cache = _issue_path(clone, directory)
    cache.mkdir(parents=True, exist_ok=True)
    return cache


def _go_caches(clone: Path) -> tuple[Path, Path, dict[str, str]]:
    """Create and return the issue's module cache, its build cache, and the
    variables naming them.

    Go keeps the folders it downloads modules into writable only with
    `-modcacherw`, and a later `clean` cannot empty a read-only one.
    """
    cache = _issue_cache(clone, _GO_CACHE_DIRECTORY)
    module = cache / _GO_MODULE_CACHE
    module.mkdir(parents=True, exist_ok=True)
    build = _issue_cache(clone, _GO_BUILD_CACHE)
    return (
        cache,
        build,
        {
            "GOMODCACHE": str(module),
            "GOCACHE": str(build),
            "GOFLAGS": GO_WRITABLE_MODULE_CACHE,
        },
    )


def _cargo_cache(clone: Path) -> tuple[Path, dict[str, str]]:
    """Create and return the cargo home of one issue.

    It replaces the image's, so cargo's registry and git caches land in it;
    the image's cargo and rustc stay where its PATH finds them.
    """
    cache = _issue_cache(clone, _CARGO_CACHE_DIRECTORY)
    return cache, {"CARGO_HOME": str(cache)}


def _uv_cache(clone: Path) -> tuple[Path, dict[str, str]]:
    """Create and return the uv cache of an install, which may download a Python.

    uv downloads the Python the issue asks for when the image's is not one,
    into the cache, where its tests find it again.
    """
    cache = _issue_cache(clone, _UV_CACHE_DIRECTORY)
    return cache, {
        "UV_CACHE_DIR": str(cache),
        "UV_PYTHON_DOWNLOADS": "automatic",
        "UV_PYTHON_INSTALL_DIR": str(cache / _UV_PYTHON_DIRECTORY),
    }


def uv_pythons(clone: Path) -> Caches:
    """Return the uv cache of one issue to mount read-only for its Pythons, and
    variables.

    The folder is none until the issue's install downloads a Python. A command
    after the install never downloads one, and cannot change the ones there.
    The whole cache is mounted, never a folder an install made inside it, so
    what an install leaves there, such as a link, cannot choose a host folder
    to mount: the container resolves it among its own mounts.
    """
    cache = _issue_path(clone, _UV_CACHE_DIRECTORY)
    pythons = cache / _UV_PYTHON_DIRECTORY
    variables = {
        "UV_PYTHON_DOWNLOADS": "never",
        "UV_PYTHON_INSTALL_DIR": str(pythons),
    }
    return Caches(variables, readonly=(cache,) if os.path.lexists(pythons) else ())


def _npm_cache(clone: Path) -> tuple[Path, dict[str, str]]:
    """Create and return the npm cache of one issue."""
    cache = _issue_cache(clone, _NPM_CACHE_DIRECTORY)
    return cache, {"npm_config_cache": str(cache), **NPM_VARIABLES}


def install_caches(clone: Path, toolchain: Toolchain) -> Caches:
    """Return the caches an install mounts, all writable, and their variables.

    They are the issue's own caches, which no other issue mounts, and the only
    ones it writes.
    """
    if is_go(toolchain):
        cache, build, variables = _go_caches(clone)
        return Caches(variables, writable=(cache, build))
    if is_rust(toolchain):
        cache, variables = _cargo_cache(clone)
    elif is_node(toolchain):
        cache, variables = _npm_cache(clone)
    else:
        cache, variables = _uv_cache(clone)
    return Caches(variables, writable=(cache,))


def command_caches(clone: Path, toolchain: Toolchain) -> Caches:
    """Return the caches a command after the install mounts, and their variables.

    They are the same issue's caches, every one read-only, so no code of the
    issue changes what its own later commands read, and no other issue ever
    reads them. Go builds into the issue's own build cache instead; Rust into
    the clone's `target`, as cargo does.
    """
    if is_go(toolchain):
        cache, build, variables = _go_caches(clone)
        return Caches(variables, writable=(build,), readonly=(cache,))
    if is_rust(toolchain):
        # cargo's configuration there can name programs, which the next install
        # would run with a network, so no code of the clone may write it.
        cache, variables = _cargo_cache(clone)
        return Caches(variables | {"CARGO_NET_OFFLINE": "true"}, readonly=(cache,))
    if is_node(toolchain):
        return Caches(dict(NPM_VARIABLES))
    return uv_pythons(clone)
