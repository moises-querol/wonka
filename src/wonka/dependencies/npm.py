"""Releases in the npm registry, the only module that knows its API.

The registry receives names and versions only. Of what it answers, which is
untrusted, only a release's hashes, address, time, and whether it runs scripts
are kept.
"""

from __future__ import annotations

import binascii
import logging
from base64 import b64encode
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import quote

import httpx2

from wonka.dependencies.web import WORKERS, ApiError, Json, JsonApi
from wonka.lockfiles.model import PackageVersion

logger = logging.getLogger(__name__)
NPM_URL = "https://registry.npmjs.org"
_TIMES = "time"
# Only the document of a whole package holds the times, with the manifest of
# every version: 78 MB for renovate in 2026. Few are held in memory at once.
_MAX_DOCUMENT_BYTES = 128 * 1024 * 1024
_DOCUMENT_WORKERS = 2
# The scripts npm runs when it installs a package.
_INSTALL_SCRIPTS = ("preinstall", "install", "postinstall")


class NpmError(ApiError):
    """The registry gave no usable answer; the message holds none of its text."""


@dataclass(frozen=True)
class Release:
    """What the registry says of one version, nothing for one it does not have.

    `integrity` holds its hashes as a lock file writes them. `runs_code` is
    what its publisher declared, None when that is unclear. `unpublished` says
    the registry had the version once.
    """

    integrity: frozenset[str] = frozenset()
    tarball: str = ""
    published: datetime | None = None
    runs_code: bool | None = None
    unpublished: bool = False


def is_hosted(url: str) -> bool:
    """Whether a package's address is in the registry."""
    return url.startswith(f"{NPM_URL}/")


def releases(
    versions: Iterable[PackageVersion], transport: httpx2.BaseTransport | None = None
) -> dict[PackageVersion, Release | None]:
    """Return each version's release, None for one without a usable answer.

    `transport` is for tests.
    """
    wanted = list(dict.fromkeys(versions))
    names = list(dict.fromkeys(version.name for version in wanted))
    with JsonApi(
        "npm", NPM_URL, NpmError, transport, max_bytes=_MAX_DOCUMENT_BYTES
    ) as api:

        def times(name: str) -> dict[str, datetime] | None:
            try:
                return _times(api, name)
            except NpmError as error:
                logger.warning("dependencies: %s", error)
                return None

        def release(version: PackageVersion) -> Release | None:
            known = published[version.name]
            try:
                return None if known is None else _release(api, version, known)
            except NpmError as error:
                logger.warning("dependencies: %s", error)
                return None

        with ThreadPoolExecutor(_DOCUMENT_WORKERS) as pool:
            published = dict(zip(names, pool.map(times, names), strict=True))
        with ThreadPoolExecutor(WORKERS) as pool:
            return dict(zip(wanted, pool.map(release, wanted), strict=True))


def check_reachable(version: PackageVersion) -> None:
    """Raise `NpmError` unless the registry has a version."""
    with JsonApi("npm", NPM_URL, NpmError) as api:
        if _manifest(api, version) is None:
            raise api.unreadable("it does not have a known release")


def _manifest(api: JsonApi, version: PackageVersion) -> Json | None:
    return _found(
        api, f"/{quote(version.name, safe='')}/{quote(version.version, safe='')}"
    )


def _found(api: JsonApi, path: str, keep: Any = None) -> Json | None:
    try:
        return api.request("GET", path, keep=keep)
    except NpmError as error:
        if error.status == httpx2.codes.NOT_FOUND:
            return None
        raise


def _times(api: JsonApi, name: str) -> dict[str, datetime]:
    document = _found(api, f"/{quote(name, safe='')}", _only_times)
    if document is None:
        return {}
    listed = document.get(_TIMES)
    if not isinstance(listed, dict):
        raise api.unreadable("it does not say when versions were published")
    times = {}
    for version, time in listed.items():
        try:
            times[version] = datetime.fromisoformat(time)
        except (ValueError, TypeError):
            # Such as an object on a package that was taken back as a whole.
            continue
    return times


def _only_times(pairs: list[tuple[str, Any]]) -> Json:
    """Drop all but the times as the document is read, to spare the memory.

    A publisher can put a `time` in a version's manifest too. That one stays
    below `versions`, which keeps nothing here.
    """
    found = dict(pairs)
    if _TIMES in found:
        return {_TIMES: found[_TIMES]}
    texts = all(isinstance(value, str) for value in found.values())
    return found if texts else {}


def _release(
    api: JsonApi, version: PackageVersion, times: dict[str, datetime]
) -> Release:
    manifest = _manifest(api, version)
    if manifest is None:
        return Release(unpublished=version.version in times)
    files = manifest.get("dist")
    if not isinstance(files, dict) or not isinstance(files.get("tarball"), str):
        raise api.unreadable("a version has no address")
    return Release(
        _integrity(api, files),
        files["tarball"],
        times.get(version.version),
        _runs_code(manifest),
    )


def _integrity(api: JsonApi, files: Json) -> frozenset[str]:
    """Return every hash of a tarball, old ones being listed in hexadecimal."""
    integrity, sha1 = files.get("integrity", ""), files.get("shasum", "")
    if not isinstance(integrity, str) or not isinstance(sha1, str):
        raise api.unreadable("a version's hash is not text")
    found = set(integrity.split())
    if sha1:
        try:
            found.add(f"sha1-{b64encode(binascii.unhexlify(sha1)).decode('ascii')}")
        except ValueError as error:
            raise api.unreadable("a version's hash is not hexadecimal") from error
    return frozenset(found)


def _runs_code(manifest: Json) -> bool | None:
    """Whether npm runs code when it installs the version.

    `gypfile` marks one with a `binding.gyp`, which npm builds without a script.
    """
    scripts = manifest.get("scripts") or {}
    if not isinstance(scripts, dict):
        return None
    return (
        any(scripts.get(name) for name in _INSTALL_SCRIPTS)
        or bool(manifest.get("gypfile"))
        or bool(manifest.get("hasInstallScript"))
    )
