"""The files of releases on PyPI, the only module that knows its API.

PyPI receives names and versions only. Of what it answers, which is untrusted,
only each file's address, hash, upload time, and withdrawal are kept.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import quote, urlsplit

import httpx2

from wonka.dependencies.web import WORKERS, ApiError, Json, JsonApi
from wonka.lockfiles.model import PackageVersion

logger = logging.getLogger(__name__)
PYPI_URL = "https://pypi.org"
# The index as uv names it in a lock file, unless the project sets another.
INDEX = f"{PYPI_URL}/simple"
_API = f"{PYPI_URL}/pypi"
_FILE_HOST = "files.pythonhosted.org"
_SHA256 = re.compile(r"[0-9a-f]{64}")


class PypiError(ApiError):
    """PyPI gave no usable answer; the message holds none of its text."""


@dataclass(frozen=True)
class File:
    """One file of a release. `yanked` says its publisher withdrew it."""

    sha256: str
    uploaded: datetime
    yanked: bool


# A release's files by URL, none for one PyPI does not have.
Release = Mapping[str, File]


def is_hosted(url: str) -> bool:
    """Whether a file's URL is on the host PyPI serves its files from."""
    try:
        parts = urlsplit(url)
        return (parts.scheme, parts.netloc) == ("https", _FILE_HOST)
    except ValueError:
        return False


def releases(
    versions: Iterable[PackageVersion], transport: httpx2.BaseTransport | None = None
) -> dict[PackageVersion, Release | None]:
    """Return each version's files, None for one PyPI gave no usable answer on.

    `transport` is for tests.
    """
    wanted = list(dict.fromkeys(versions))
    with JsonApi("PyPI", _API, PypiError, transport) as api:

        def fetch(version: PackageVersion) -> Release | None:
            try:
                return _release(api, version)
            except PypiError as error:
                logger.warning("dependencies: %s", error)
                return None

        with ThreadPoolExecutor(WORKERS) as pool:
            return dict(zip(wanted, pool.map(fetch, wanted), strict=True))


def check_reachable(version: PackageVersion) -> None:
    """Raise `PypiError` unless PyPI says which files a version has."""
    with JsonApi("PyPI", _API, PypiError) as api:
        if not _release(api, version):
            raise api.unreadable("it lists no file of a known release")


def _release(api: JsonApi, version: PackageVersion) -> Release:
    path = f"/{quote(version.name, safe='')}/{quote(version.version, safe='')}/json"
    try:
        answer = api.request("GET", path)
    except PypiError as error:
        if error.status == httpx2.codes.NOT_FOUND:
            return {}
        raise
    return dict(_file(api, item) for item in api.objects(answer, "urls"))


def _file(api: JsonApi, item: Json) -> tuple[str, File]:
    url, digests, yanked = item.get("url"), item.get("digests"), item.get("yanked")
    sha256 = digests.get("sha256") if isinstance(digests, dict) else None
    if not isinstance(url, str) or not isinstance(yanked, bool):
        raise api.unreadable("a file has no address or does not say if it is yanked")
    if not isinstance(sha256, str) or not _SHA256.fullmatch(sha256):
        raise api.unreadable("a file has no SHA-256")
    try:
        uploaded = datetime.fromisoformat(str(item.get("upload_time_iso_8601")))
    except ValueError as error:
        raise api.unreadable("a file has no upload time") from error
    return url, File(sha256, uploaded, yanked)
