"""The package caches the issues running a repository's code share, and their variables.

Each cache belongs to the repository whose code the issue runs, which may not
be the issue's own: it sits in that repository's folder of the workspace,
beside its issues' folders, and is mounted at its host path, so it needs no
folder of the host's home. Only an install writes a shared cache; every later
command mounts it read-only. Go's build cache is the one cache a later command
writes, so each issue has its own, beside its clone.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from wonka.settings import workspace_root
from wonka.toolchain import GO, NODE, RUST, Toolchain

# The uv cache of a repository, shared by its issues inside the workspace.
_UV_CACHE_DIRECTORY = ".uv-cache"
# The Pythons uv downloads, inside that cache, which the clones' `.venv` link to.
_UV_PYTHON_DIRECTORY = "python"
# The Go module cache, shared the same way and read-only after install.
_GO_CACHE_DIRECTORY = ".go-cache"
_GO_MODULE_CACHE = "mod"
# The Go build cache of one issue, in its folder beside the clone: Go writes it
# on every build, so no other issue may read it.
_GO_BUILD_CACHE = ".go-build"
# The cargo home of a repository, which holds the registry and git caches its
# install fills, shared the same way and read-only after install.
_CARGO_CACHE_DIRECTORY = ".cargo-cache"
# The npm cache of a repository, shared the same way.
_NPM_CACHE_DIRECTORY = ".npm-cache"
# Every cache a repository's issues share, which go once no issue uses them.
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
    """Return a repository's folder of the workspace, which holds its caches."""
    return workspace_root() / slug


def _folder(toolchain: Toolchain, directory: str) -> Path:
    """Return a cache of the repository whose code the toolchain runs.

    Raises ValueError for a toolchain `resolve` did not make, which names none.
    """
    if not toolchain.slug:
        raise ValueError(
            f"The {toolchain.name} toolchain of folder {toolchain.folder} names no "
            "repository, so its caches have no folder."
        )
    return repository_folder(toolchain.slug) / directory


def _shared(toolchain: Toolchain, directory: str) -> Path:
    """Create and return a cache of the repository whose code the toolchain runs."""
    cache = _folder(toolchain, directory)
    cache.mkdir(parents=True, exist_ok=True)
    return cache


def _go_build(clone: Path) -> Path:
    """Create and return the Go build cache of one issue, beside its clone."""
    build = clone.parent / _GO_BUILD_CACHE
    build.mkdir(parents=True, exist_ok=True)
    return build


def _go_caches(clone: Path, toolchain: Toolchain) -> tuple[Path, Path, dict[str, str]]:
    """Create and return the shared module cache, the issue's build cache, and
    the variables naming them."""
    cache = _shared(toolchain, _GO_CACHE_DIRECTORY)
    module = cache / _GO_MODULE_CACHE
    module.mkdir(parents=True, exist_ok=True)
    build = _go_build(clone)
    return cache, build, {"GOMODCACHE": str(module), "GOCACHE": str(build)}


def _cargo_cache(toolchain: Toolchain) -> tuple[Path, dict[str, str]]:
    """Create and return the cargo home a repository's issues share.

    It replaces the image's, so cargo's registry and git caches land in it;
    the image's cargo and rustc stay where its PATH finds them.
    """
    cache = _shared(toolchain, _CARGO_CACHE_DIRECTORY)
    return cache, {"CARGO_HOME": str(cache)}


def _uv_cache(toolchain: Toolchain) -> tuple[Path, dict[str, str]]:
    """Create and return the uv cache of an install, which may download a Python.

    uv downloads the Python the repository asks for when the image's is not
    one, into the cache, where the tests find it again.
    """
    cache = _shared(toolchain, _UV_CACHE_DIRECTORY)
    return cache, {
        "UV_CACHE_DIR": str(cache),
        "UV_PYTHON_DOWNLOADS": "automatic",
        "UV_PYTHON_INSTALL_DIR": str(cache / _UV_PYTHON_DIRECTORY),
    }


def uv_pythons(toolchain: Toolchain) -> Caches:
    """Return the uv cache to mount read-only for its Pythons, and variables.

    The folders are none until an install downloads a Python. A command after
    the install never downloads one, and cannot change the ones there. The
    whole cache is mounted, never a folder an install made inside it, so what
    an install leaves there, such as a link, cannot choose a host folder to
    mount: the container resolves it among its own mounts.
    """
    cache = _folder(toolchain, _UV_CACHE_DIRECTORY)
    pythons = cache / _UV_PYTHON_DIRECTORY
    variables = {
        "UV_PYTHON_DOWNLOADS": "never",
        "UV_PYTHON_INSTALL_DIR": str(pythons),
    }
    return Caches(variables, readonly=(cache,) if os.path.lexists(pythons) else ())


def _npm_cache(toolchain: Toolchain) -> tuple[Path, dict[str, str]]:
    """Create and return the npm cache a repository's issues share."""
    cache = _shared(toolchain, _NPM_CACHE_DIRECTORY)
    return cache, {"npm_config_cache": str(cache), **NPM_VARIABLES}


def install_caches(clone: Path, toolchain: Toolchain) -> Caches:
    """Return the caches an install mounts, all writable, and their variables."""
    if is_go(toolchain):
        cache, build, variables = _go_caches(clone, toolchain)
        return Caches(variables, writable=(cache, build))
    if is_rust(toolchain):
        cache, variables = _cargo_cache(toolchain)
    elif is_node(toolchain):
        cache, variables = _npm_cache(toolchain)
    else:
        cache, variables = _uv_cache(toolchain)
    return Caches(variables, writable=(cache,))


def command_caches(clone: Path, toolchain: Toolchain) -> Caches:
    """Return the caches a command after the install mounts, and their variables.

    Every shared cache is read-only, so no issue's code changes what another
    issue's commands read. Go builds into the issue's own cache instead; Rust
    into the clone's `target`, as cargo does.
    """
    if is_go(toolchain):
        cache, build, variables = _go_caches(clone, toolchain)
        return Caches(variables, writable=(build,), readonly=(cache,))
    if is_rust(toolchain):
        # cargo's configuration there can name programs, which the next install
        # would run with a network, so no code of the clone may write it.
        cache, variables = _cargo_cache(toolchain)
        return Caches(variables | {"CARGO_NET_OFFLINE": "true"}, readonly=(cache,))
    if is_node(toolchain):
        return Caches(dict(NPM_VARIABLES))
    return uv_pythons(toolchain)
