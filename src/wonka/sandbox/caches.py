"""The package caches a repository's issues share, and the variables naming them.

Each cache sits next to the repository's issue folders in the workspace and
is mounted at its host path, so it needs no folder of the host's home. An
install fills it; its tests then read what it holds.
"""

from __future__ import annotations

import os
from pathlib import Path

from wonka.toolchain import GO, NODE, RUST, Toolchain

# The uv cache of a repository, shared by its issues inside the workspace.
_UV_CACHE_DIRECTORY = ".uv-cache"
# The Pythons uv downloads, inside that cache, which the clones' `.venv` link to.
_UV_PYTHON_DIRECTORY = "python"
# The Go module and build caches, shared the same way and writable after install.
_GO_CACHE_DIRECTORY = ".go-cache"
_GO_MODULE_CACHE = "mod"
_GO_BUILD_CACHE = "build"
# The cargo home of a repository, which holds the registry and git caches its
# install fills, shared the same way and read-only after install.
_CARGO_CACHE_DIRECTORY = ".cargo-cache"
# The npm cache of a repository, shared the same way.
_NPM_CACHE_DIRECTORY = ".npm-cache"
# Every cache a repository's issues share, which go with its last clone.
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


def is_go(toolchain: Toolchain | None) -> bool:
    """Whether the toolchain runs Go, whose image keeps `go` in its own folders."""
    return toolchain is not None and toolchain.name == GO


def is_rust(toolchain: Toolchain | None) -> bool:
    """Whether the toolchain runs Rust, whose image keeps cargo in its own folder."""
    return toolchain is not None and toolchain.name == RUST


def is_node(toolchain: Toolchain | None) -> bool:
    """Whether the toolchain runs Node, whose npm needs its cache and quiet."""
    return toolchain is not None and toolchain.name == NODE


def _folder(repository: Path, directory: str) -> Path:
    """Return a repository's cache, next to its issues' folders."""
    return repository.parent.parent / directory


def _shared(repository: Path, directory: str) -> Path:
    """Create and return a repository's cache, next to its issues' folders."""
    cache = _folder(repository, directory)
    cache.mkdir(parents=True, exist_ok=True)
    return cache


def go_cache(repository: Path) -> tuple[Path, dict[str, str]]:
    """Create and return the Go caches a repository's issues share."""
    cache = _shared(repository, _GO_CACHE_DIRECTORY)
    module = cache / _GO_MODULE_CACHE
    build = cache / _GO_BUILD_CACHE
    module.mkdir(parents=True, exist_ok=True)
    build.mkdir(parents=True, exist_ok=True)
    return cache, {"GOMODCACHE": str(module), "GOCACHE": str(build)}


def cargo_cache(repository: Path) -> tuple[Path, dict[str, str]]:
    """Create and return the cargo home a repository's issues share.

    It replaces the image's, so cargo's registry and git caches land in it;
    the image's cargo and rustc stay where its PATH finds them.
    """
    cache = _shared(repository, _CARGO_CACHE_DIRECTORY)
    return cache, {"CARGO_HOME": str(cache)}


def _uv_cache(repository: Path) -> tuple[Path, dict[str, str]]:
    """Create and return the uv cache of an install, which may download a Python.

    uv downloads the Python the repository asks for when the image's is not
    one, into the cache, where the tests find it again.
    """
    cache = _shared(repository, _UV_CACHE_DIRECTORY)
    return cache, {
        "UV_CACHE_DIR": str(cache),
        "UV_PYTHON_DOWNLOADS": "automatic",
        "UV_PYTHON_INSTALL_DIR": str(cache / _UV_PYTHON_DIRECTORY),
    }


def uv_pythons(repository: Path) -> tuple[tuple[Path, ...], dict[str, str]]:
    """Return the uv cache to mount read-only for its Pythons, and variables.

    The folders are none until an install downloads a Python. A command after
    the install never downloads one, and cannot change the ones there. The
    whole cache is mounted, never a folder an install made inside it, so what
    an install leaves there, such as a link, cannot choose a host folder to
    mount: the container resolves it among its own mounts.
    """
    cache = _folder(repository, _UV_CACHE_DIRECTORY)
    pythons = cache / _UV_PYTHON_DIRECTORY
    variables = {
        "UV_PYTHON_DOWNLOADS": "never",
        "UV_PYTHON_INSTALL_DIR": str(pythons),
    }
    return ((cache,) if os.path.lexists(pythons) else ()), variables


def _npm_cache(repository: Path) -> tuple[Path, dict[str, str]]:
    """Create and return the npm cache a repository's issues share."""
    cache = _shared(repository, _NPM_CACHE_DIRECTORY)
    return cache, {"npm_config_cache": str(cache), **NPM_VARIABLES}


def install_cache(
    repository: Path, toolchain: Toolchain | None
) -> tuple[Path, dict[str, str]]:
    """Return the cache folder to mount for an install, and its variables."""
    if is_go(toolchain):
        return go_cache(repository)
    if is_rust(toolchain):
        return cargo_cache(repository)
    if is_node(toolchain):
        return _npm_cache(repository)
    return _uv_cache(repository)
