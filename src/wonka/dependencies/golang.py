"""Adds modules to a Go project, and says what Go's public services know of them.

Go works on a copy of the base branch's go.mod and go.sum, in the toolchain's
image and with the isolation of an install. It only downloads, which runs no
code of a module, and only through the public proxy.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence, Set
from pathlib import Path

from wonka import confined, environment, settings
from wonka.dependencies import goproxy
from wonka.dependencies.checks import Resolved
from wonka.dependencies.resolution import Request, Resolution
from wonka.dependencies.working_copy import fill
from wonka.lockfiles import rule
from wonka.lockfiles.go import ModFile, parse_mod
from wonka.lockfiles.model import (
    LockFileError,
    Package,
    Reader,
    inside,
    join,
    places,
    reading,
    shown,
)
from wonka.toolchain import GO_WRITABLE_MODULE_CACHE, Toolchain

_MOD = "go.mod"
_SUM = "go.sum"
_WORK = "go.work"
_VENDORED = "vendor/modules.txt"
# Go takes these before its own settings files, and a project has no file that
# sets them; the image's variables are replaced.
_VARIABLES = {
    "GO111MODULE": "on",
    "GOENV": "off",
    "GOFLAGS": f"-mod=mod {GO_WRITABLE_MODULE_CACHE}",
    # Without `direct`, so nothing comes from where a module is developed.
    "GOPROXY": goproxy.PROXY_URL,
    "GOSUMDB": "sum.golang.org",
    # `none` matches no module; an empty one would fall back to GOPRIVATE.
    "GONOPROXY": "none",
    "GONOSUMDB": "none",
    "GOINSECURE": "none",
    "GOVCS": "*:off",
    "GOTOOLCHAIN": "local",
    # Go keeps what it saw of the checksum database there, and the image's own
    # folder is read-only.
    "GOPATH": "/tmp/go",  # noqa: S108 - inside the container
}
# `-d` keeps Go before 1.18 from building what it gets.
_GET = ["go", "get", "-d"]
_DOWNLOAD = ["go", "mod", "download", "all"]
# The modules that hold the packages a pattern needs, one line a package. Read
# only, or Go would look for a module for each import that has none.
_LIST = [
    *("go", "list", "-mod=readonly", "-e", "-deps"),
    *("-f", "{{with .Module}}{{.Path}} {{.Version}}{{end}}"),
]
_LISTED = re.compile(r"(\S+)(?: (v\S+)?)?")
# Each round adds the modules the one before found missing from go.mod.
_MAX_ROUNDS = 5
_EXACT = re.compile(
    r"v(0|[1-9]\d*)(?:\.(?:0|[1-9]\d*)){2}(?:-[0-9A-Za-z.-]+)?(?:\+incompatible)?",
    re.ASCII,
)
# The major version a path ends in, which gopkg.in writes with a dot.
_PATH_MAJOR = re.compile(r"(?:/v([2-9]|[1-9]\d+)|^gopkg\.in/.+\.v(\d+))$", re.ASCII)
# Versions 0 and 1 share a path without a major version.
_LAST_UNMARKED = 1
_TOO_OLD = re.compile(r"requires go >= (\d[\w.]*)", re.ASCII)
_MAX_OUTPUT_CHARS = 2000
_INDIRECT = r"[ \t]*//[ \t]*indirect[ \t]*$"


def specifier(version: str) -> str:
    """Return the requested version, empty for one Wonka may choose."""
    if version and not _EXACT.fullmatch(version):
        raise ValueError(
            f"{shown(version)} is no exact Go module version, such as `v1.2.3`"
        )
    return version


def resolve(
    base: Reader,
    toolchain: Toolchain,
    requests: Sequence[Request],
    folder: Path,
    builds: Set[str],
) -> Resolution:
    """Have Go add the requests to the folder's go.mod, as `Resolver` says.

    `builds` stays unused, as Go builds nothing here.
    """
    place = places(toolchain.folder)[0]
    files = _base_files(base, place)
    before = _parsed(files, place)
    if not before.lists_all:
        raise LockFileError(
            f"{shown(join(place, _MOD))} needs a `go` line of 1.17 or later for Wonka "
            "to add modules, as an earlier one does not list every module."
        )
    wanted = {
        request.name: _version(request, dict(before.require)) for request in requests
    }
    fill(folder, files)
    _add(toolchain, folder, wanted)
    changed = _changed(files, place, folder, wanted)
    after = _parsed({**files, **changed}, place)
    _check_settings(before, after, join(place, _MOD))
    _check_versions(after, wanted)
    packages = dict.fromkeys(
        addition.package
        for addition in rule.additions(
            toolchain, base, lambda path: changed.get(path) or base(path)
        )
    )
    known = goproxy.releases(
        (package.package_version for package in packages if not package.source),
        settings.dependencies().min_age_days,
    )
    return Resolution(
        changed,
        [
            _facts(package, known.get(package.package_version, goproxy.Release()))
            for package in packages
        ],
    )


def _base_files(base: Reader, folder: str) -> dict[str, str]:
    """Return what Go reads of the project, by path from the repository's root."""
    for place in places(folder):
        if base(join(place, _WORK)) is not None:
            raise LockFileError(
                f"Wonka does not add modules to the workspace of "
                f"{shown(join(place, _WORK))}. Add them on the base branch yourself."
            )
    vendored = join(folder, _VENDORED)
    if base(vendored) is not None:
        raise LockFileError(
            f"Wonka does not update the copies that {shown(vendored)} lists. Add the "
            "modules on the base branch yourself."
        )
    files = {}
    for name in (_MOD, _SUM):
        path = join(folder, name)
        if (text := base(path)) is not None:
            files[path] = text
    for target, version in _parsed(files, folder).replace.values():
        if version:
            continue
        project = inside(folder, target)
        if project is None:
            raise LockFileError(
                f"{shown(target)} is outside the repository, so Go cannot read it."
            )
        path = join(project, _MOD)
        if (text := base(path)) is not None:
            files[path] = text
    return files


def _parsed(files: Mapping[str, str], folder: str) -> ModFile:
    path = join(folder, _MOD)
    with reading(path):
        return parse_mod(files.get(path, ""))


def _version(request: Request, required: Mapping[str, str]) -> str:
    """Return the version to ask for: the plan's, or the newest old enough.

    The latter never replaces a newer one that is there.
    """
    name, version = request.name, request.version
    if version:
        _check_major(name, version)
        return version
    try:
        newest = goproxy.newest(name, settings.dependencies().min_age_days)
    except goproxy.GoError as error:
        raise ValueError(f"No version of {shown(name)} could be chosen: {error}") from (
            error
        )
    return max(newest, required.get(name, newest), key=goproxy.precedence)


def _check_major(name: str, version: str) -> None:
    """Refuse a version whose major one the path does not fit, as Go would."""
    found = _PATH_MAJOR.search(name)
    major = goproxy.precedence(version)[0]
    if found:
        fits = int(found[1] or found[2]) == major or (found[2] == "1" and not major)
    else:
        fits = major <= _LAST_UNMARKED or version.endswith(goproxy.INCOMPATIBLE)
    if not fits:
        raise ValueError(
            f"The module path {shown(name)} does not fit {shown(version)}. From v2 on "
            "a path ends in the major version, such as `/v2`; a version without a "
            f"go.mod ends in `{goproxy.INCOMPATIBLE}` instead."
        )


def _add(toolchain: Toolchain, folder: Path, wanted: Mapping[str, str]) -> None:
    """Have Go add the modules, with the hashes of all their packages need.

    `go get` lists only what a module's own root package needs, so an agent
    that imports another one would change go.mod. What each package needs is
    therefore listed too.
    """
    patterns = [f"{name}/..." for name in wanted]
    adding = wanted
    for _ in range(_MAX_ROUNDS):
        _go(toolchain, folder, [*_GET, *_asked(adding)], wanted)
        _go(toolchain, folder, _DOWNLOAD, wanted)
        listed = _go(toolchain, folder, [*_LIST, *patterns], wanted)
        place = places(toolchain.folder)[0]
        path = join(place, _MOD)
        now = _parsed({path: confined.read_text(folder, path) or ""}, place)
        required = {name for name, _ in now.require}
        adding = {
            name: version
            for name, version in _listed(listed)
            if version and name not in required
        }
        if not adding:
            return
    raise ValueError(
        f"Go found no stable list of what {_label(wanted)} needs, so nothing was added."
    )


def _asked(wanted: Mapping[str, str]) -> list[str]:
    return [f"{name}@{version}" for name, version in sorted(wanted.items())]


def _label(wanted: Mapping[str, str]) -> str:
    return ", ".join(f"`{shown(item)}`" for item in _asked(wanted))


def _go(
    toolchain: Toolchain, folder: Path, command: list[str], wanted: Mapping[str, str]
) -> str:
    result = environment.resolve_packages(
        folder, toolchain, command, settings.command_timeout(), variables=_VARIABLES
    )
    if not result.returncode:
        return result.stdout
    if needed := _TOO_OLD.search(result.stderr):
        raise ValueError(_too_old(wanted, needed[1], toolchain))
    raise ValueError(
        f"Go could not add {_label(wanted)}. Wonka takes only modules that "
        f"{goproxy.PROXY_URL} serves and {goproxy.SUMDB_URL} verifies. Go said: "
        f"{result.stderr[-_MAX_OUTPUT_CHARS:].strip()}"
    )


def _too_old(wanted: Mapping[str, str], needed: str, toolchain: Toolchain) -> str:
    path = join(places(toolchain.folder)[0], _MOD)
    return (
        f"{_label(wanted)} cannot be added, as it or a module it needs asks for Go "
        f"{shown(needed)}, later than {shown(path)} does. "
        "Raise its `go` line on the base branch yourself, or comment `/wonka plan "
        "<guidance>` to ask for an earlier version."
    )


def _listed(output: str) -> list[tuple[str, str]]:
    """Return the modules `go list` names; the project's own has no version."""
    found = []
    for line in filter(None, map(str.strip, output.splitlines())):
        match = _LISTED.fullmatch(line)
        if match is None:
            raise ValueError("What `go list` printed cannot be read.")
        found.append((match[1], match[2] or ""))
    return found


def _changed(
    files: Mapping[str, str],
    place: str,
    folder: Path,
    wanted: Mapping[str, str],
) -> dict[str, str]:
    """Return the go.mod and go.sum Go left, if they differ."""
    changed = {}
    for name in (_MOD, _SUM):
        path = join(place, name)
        text = confined.read_text(folder, path)
        if text is None:
            if path in files:
                raise ValueError(f"Go left no {shown(path)}.")
            continue
        if name == _MOD:
            text = _direct(text, wanted)
        if text != files.get(path):
            changed[path] = text
    return changed


def _direct(text: str, names: Mapping[str, str]) -> str:
    """Unmark the modules a plan asks for, which no code imports yet."""
    for name in names:
        line = rf'^([ \t]*(?:require[ \t]+)?"?{re.escape(name)}"?[ \t]+[^\s/]+)'
        text = re.sub(f"{line}{_INDIRECT}", r"\1", text, flags=re.MULTILINE)
    return text


def _check_settings(before: ModFile, after: ModFile, path: str) -> None:
    """Refuse any change of go.mod but to the modules it requires."""
    if (before.go, before.toolchain) != (after.go, after.toolchain):
        needed = after.toolchain or f"go{after.go}"
        raise ValueError(
            f"The modules need {shown(needed)}, which {shown(path)} does not ask "
            "for. Raise its `go` line on the base branch yourself, or comment "
            "`/wonka plan <guidance>` to ask for an earlier version."
        )
    if (before.replace, before.exclude) != (after.replace, after.exclude):
        raise ValueError(f"Go changed the replace or exclude lines of {shown(path)}.")


def _check_versions(after: ModFile, wanted: Mapping[str, str]) -> None:
    required = dict(after.require)
    for name, version in wanted.items():
        if name not in required:
            raise ValueError(
                f"{shown(name)} is no module's own path. The plan must name the module "
                "that has the package."
            )
        if required[name] != version:
            raise ValueError(
                f"Go chose {shown(required[name])} of {shown(name)}, not "
                f"{shown(version)}."
            )


def _facts(package: Package, release: goproxy.Release | None) -> Resolved:
    """Compare the hashes go.sum has with those of the checksum database.

    `release` is None when a service did not answer. Go has no hooks that run
    when a module is downloaded or built, and cgo only compiles what it has.
    """
    files = any(entry.startswith("zip ") for entry in package.hashes)
    return Resolved(
        package,
        released=release.released if release else None,
        from_public_registry=not package.source
        and (release is None or release.released is not None),
        hash_verified=(
            None if release is None else files and package.hashes <= release.hashes
        ),
        runs_code=False,
        withdrawn=release is not None and release.retracted,
    )
