"""Adds packages to an npm project, and says what the registry knows of them.

npm works on a copy of the base branch's manifests, in the toolchain's image and
with the isolation of an install. It only writes the lock file: it unpacks no
package into the project and runs no script of one.

An `.npmrc` may hold a token, and npm may quote its settings, so nothing npm
prints is repeated or logged but names and ranges of a strict form.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence, Set
from datetime import UTC, datetime, timedelta
from pathlib import Path

from wonka import confined, environment, settings
from wonka.dependencies import npm
from wonka.dependencies.checks import Resolved
from wonka.dependencies.resolution import Request, Resolution
from wonka.dependencies.working_copy import fill, stamp
from wonka.lockfiles import rule
from wonka.lockfiles.model import (
    LockFileError,
    Package,
    Reader,
    inside,
    join,
    parse_json,
    places,
    reading,
    shown,
    table,
)
from wonka.lockfiles.node import CONFIG, SHRINKWRAP, install_scripts, parse_lock
from wonka.lockfiles.node import settings as npm_settings
from wonka.toolchain import NODE_LOCK, NODE_PACKAGE, Toolchain

# What npm reads in a folder or one above it.
_READ = (NODE_PACKAGE, NODE_LOCK, CONFIG)
_LOCK_VERSIONS = (1, 2, 3)
# A project with one of these limits the age of packages itself.
_CUTOFF_SETTINGS = {"before", "min-release-age"}
# Where a request goes, by the section of package.json, the first that has the
# package already. npm would move a package that runs to the development ones.
_KEPT = {"optionalDependencies": "--save-optional", "dependencies": "--save-prod"}
_SAVE = {False: "--save-prod", True: "--save-dev"}
# A range as https://docs.npmjs.com/cli/configuring-npm/package-json has it.
# npm takes anything else for a tag, an alias, or an address.
_EXACT = r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?"
_CLAUSE = rf"(?:(?:[~^=]|[<>]=?) ?)?(?:{_EXACT}|\d+(?:\.(?:\d+|[xX*])){{0,2}})"
_CLAUSES = rf"{_CLAUSE}(?: {_CLAUSE})*"
_RANGE = re.compile(rf"{_CLAUSES}(?: ?\|\| ?{_CLAUSES})*|[xX*]")
_EXACTLY = re.compile(rf"=? ?({_EXACT})")
# Lock files hold SHA-1 for old releases; on its own it proves nothing.
_STRONG = "sha512-"
# npm writes `npm ERR!` before version 10, then `npm error`.
_LINE = r"^npm (?:ERR!|error) +"
_NAME = r"(?:@[\w.-]+/)?[\w.-]+"
_ERROR_CODE = re.compile(rf"{_LINE}code ([A-Z][A-Z0-9_]*)$", re.MULTILINE)
_PEER = re.compile(
    rf'{_LINE}(peer(?:Optional)? {_NAME}@"[\w.^~<>=|* +-]+" '
    rf"from {_NAME}@[\w.+-]+)$",
    re.MULTILINE,
)
_MAX_PEERS = 3
_REASONS = {
    "E404": "the registry has no such package or version",
    "ETARGET": "no release fits the range",
    "ENOVERSIONS": "no release fits the range",
    "ERESOLVE": "the packages need versions of another that do not go together",
    "EBADPLATFORM": "a package does not run on the sandbox's platform",
    "E401": "the registry asks for a login, which Wonka does not give it",
    "E403": "the registry asks for a login, which Wonka does not give it",
}


class _NpmError(ValueError):
    """npm found no answer."""


def specifier(version: str) -> str:
    """Return a requested range as npm takes it, empty for any version."""
    if version and not _RANGE.fullmatch(version):
        raise ValueError(
            f"{shown(version)} is no npm version range, such as `^1.2` or `>=1.2 <2`"
        )
    exact = _EXACTLY.fullmatch(version)
    return exact[1] if exact else version


def resolve(
    base: Reader,
    toolchain: Toolchain,
    requests: Sequence[Request],
    folder: Path,
    builds: Set[str],
) -> Resolution:
    """Have npm add the requests to the folder's own project, as `Resolver` says.

    npm prefers versions old enough to pass the check of their age. When that
    leaves it no answer, it may choose newer ones, which the check then shows.
    `builds` stays unused: the registry says what each package needs.
    """
    files = _base_files(base, toolchain.folder)
    cutoff = _cutoff(files, toolchain.folder)
    try:
        changed = _add(files, toolchain, requests, folder, cutoff)
    except _NpmError:
        if not cutoff:
            raise
        changed = _add(files, toolchain, requests, folder, ())
    packages = dict.fromkeys(
        addition.package
        for addition in rule.additions(
            toolchain, base, lambda path: changed.get(path) or base(path)
        )
    )
    scripts: dict[Package, bool] = {}
    for path, text in changed.items():
        if path.endswith(NODE_LOCK):
            scripts |= install_scripts(text)
    # The names of packages from elsewhere, such as private ones, stay here.
    known = npm.releases(
        package.package_version for package in packages if npm.is_hosted(package.source)
    )
    return Resolution(
        changed,
        [
            _facts(
                package,
                known.get(package.package_version, npm.Release()),
                scripts.get(package),
            )
            for package in packages
        ],
    )


def _base_files(base: Reader, folder: str) -> dict[str, str]:
    """Return what npm reads of the project, by path from the repository's root.

    The lock file names the other projects of a workspace, so they need no
    search.
    """
    files: dict[str, str] = {}

    def add(path: str) -> None:
        if (text := base(path)) is not None:
            files[path] = text

    for place in places(folder):
        for name in _READ:
            add(join(place, name))
        shrinkwrap = join(place, SHRINKWRAP)
        if base(shrinkwrap) is not None:
            raise LockFileError(
                f"Wonka does not change {shown(shrinkwrap)}, which npm uses instead "
                f"of {NODE_LOCK}. Add the packages on the base branch yourself."
            )
        lock = join(place, NODE_LOCK)
        with reading(lock):
            local = parse_lock(files[lock])[1] if lock in files else ()
        for path in local:
            project = inside(place, path)
            if project is None:
                raise LockFileError(
                    f"{shown(path)} is outside the repository, so npm cannot read it."
                )
            add(join(project, NODE_PACKAGE))
    return files


def _cutoff(files: Mapping[str, str], folder: str) -> tuple[str, ...]:
    """Return the option that has npm choose only versions that are old enough.

    npm keeps a locked package that is newer. A project with a limit of its
    own keeps that.
    """
    days = settings.dependencies().min_age_days
    own = {
        name.lower()
        for place in places(folder)
        for name in npm_settings(files.get(join(place, CONFIG), ""))
    }
    if not days or own & _CUTOFF_SETTINGS:
        return ()
    return ("--before", stamp(datetime.now(UTC) - timedelta(days=days)))


def _add(
    files: Mapping[str, str],
    toolchain: Toolchain,
    requests: Sequence[Request],
    folder: Path,
    cutoff: Sequence[str],
) -> dict[str, str]:
    """Run npm on a fresh copy of the files, and return the ones it changed."""
    fill(folder, files)
    options = [
        # A log of npm's own would keep the settings it read in the issue's cache.
        *("--package-lock-only", "--ignore-scripts", "--logs-max=0", "--save"),
        *_lock_version(files, toolchain.folder),
        *cutoff,
    ]
    for flags, wanted in _groups(files, toolchain.folder, requests).items():
        # Nothing after `--` can be an option.
        command = ["npm", "install", *options, *flags, "--", *wanted]
        result = environment.resolve_packages(
            folder, toolchain, command, settings.command_timeout(), private=True
        )
        if result.returncode:
            raise _NpmError(_explain(result.stderr, wanted))
    changed = {}
    for path, text in files.items():
        new = confined.read_text(folder, path)
        if new is None:
            raise _NpmError(f"npm left no {shown(path)}.")
        if new != text:
            changed[path] = new
    return changed


def _lock_version(files: Mapping[str, str], folder: str) -> list[str]:
    """Keep the version of the lock file, which npm would raise from the first."""
    for place in places(folder):
        lock = join(place, NODE_LOCK)
        if lock in files:
            version = parse_json(files[lock]).get("lockfileVersion")
            return (
                [f"--lockfile-version={version}"] if version in _LOCK_VERSIONS else []
            )
    return []


def _groups(
    files: Mapping[str, str], folder: str, requests: Sequence[Request]
) -> dict[tuple[str, ...], list[str]]:
    """Return the packages to add by the options that say how to save them."""
    path = join(places(folder)[0], NODE_PACKAGE)
    with reading(path):
        manifest = parse_json(files.get(path, "{}"))
        kept = {
            name: flag
            for section, flag in reversed(_KEPT.items())
            for name in table(manifest, section)
        }
    groups: dict[tuple[str, ...], list[str]] = {}
    for request in sorted(requests, key=lambda item: item.development):
        wanted = specifier(request.version)
        flags = [kept.get(request.name, _SAVE[request.development])]
        if _EXACTLY.fullmatch(wanted):
            # npm would write a range that also takes later versions.
            flags.append("--save-exact")
        package = f"{request.name}@{wanted}" if wanted else request.name
        groups.setdefault(tuple(flags), []).append(package)
    return groups


def _explain(output: str, wanted: Sequence[str]) -> str:
    """Say why npm found no answer, without repeating what it printed."""
    found = _ERROR_CODE.search(output)
    code = found[1] if found else "an error without a code"
    reason = f": {_REASONS[code]}" if code in _REASONS else ""
    peers = list(dict.fromkeys(_PEER.findall(output)))[:_MAX_PEERS]
    needs = f" ({'; '.join(f'`{peer}`' for peer in peers)})" if peers else ""
    asked = ", ".join(f"`{shown(package)}`" for package in wanted)
    return (
        f"npm could not add {asked}, and stopped with "
        f"{code}{reason}{needs}. Comment `/wonka plan <guidance>` to change what the "
        "plan asks for. Wonka shows no more of what npm said, as it may hold the "
        f"project's {CONFIG}."
    )


def _facts(
    package: Package, release: npm.Release | None, script: bool | None
) -> Resolved:
    """Compare what the lock file pins with what the registry lists.

    `release` is None when the registry did not answer. `script` is what the
    lock file says of install scripts, None when it says nothing.
    """
    pinned = {entry for integrity in package.hashes for entry in integrity.split()}
    if release is None:
        verified, published, declared = None, None, None
    else:
        strong = any(entry.startswith(_STRONG) for entry in pinned)
        verified = strong and pinned <= release.integrity
        published, declared = release.published, release.runs_code
    return Resolved(
        package,
        released=published,
        from_public_registry=npm.is_hosted(package.source)
        and (release is None or package.source == release.tarball),
        hash_verified=verified,
        runs_code=_either(script, declared),
        withdrawn=release is not None and release.unpublished,
    )


def _either(locked: bool | None, declared: bool | None) -> bool | None:
    """Join what the lock file and the registry say of install scripts.

    npm runs a script that either names, so only two that say no mean no.
    """
    if locked or declared:
        return True
    return False if locked is False and declared is False else None
