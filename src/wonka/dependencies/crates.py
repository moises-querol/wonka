"""Crates on crates.io, the only code that knows its index and its archives.

The index holds a file for each crate, with a line of JSON for each version.
The archives are what cargo unpacks, and are only read here: their manifest
says whether a crate runs code when it is compiled. Both hosts are the ones
crates.io has automated clients use, without a limit on requests. They receive
names and versions only, and what they answer is untrusted.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import posixpath
import tarfile
import zlib
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from io import BytesIO, RawIOBase
from typing import Self
from urllib.parse import quote

import httpx2

from wonka.dependencies.semver import precedence
from wonka.dependencies.web import WORKERS, ApiError, JsonApi, found, logged
from wonka.lockfiles.model import PackageVersion, Table, parse_toml, table

logger = logging.getLogger(__name__)
INDEX_URL = "https://index.crates.io"
ARCHIVES_URL = "https://static.crates.io"
# How a lock file names crates.io, also when cargo asks the index above.
SOURCE = "registry+https://github.com/rust-lang/crates.io-index"
# Names this short have folders of their own in the index.
_SHORT = 3
_PREFIX = 2
_MANIFEST = "Cargo.toml"
_BUILD_SCRIPT = "build.rs"
_PROC_MACRO = "proc-macro"
_MAX_MANIFEST_BYTES = 4 * 1024 * 1024
# The largest crates, bindings to Windows, unpack to some 200 MB.
_MAX_UNPACKED_BYTES = 512 * 1024 * 1024
_MAX_FILES = 100_000


class CratesError(ApiError):
    """crates.io gave no usable answer; the message holds none of its text."""


@dataclass(frozen=True)
class Version:
    """A version of a crate as the index lists it.

    `published` and `rust`, the earliest Rust it takes, are None when not said.
    """

    number: str
    checksum: str
    yanked: bool
    published: datetime | None
    rust: str | None


@dataclass(frozen=True)
class Release:
    """What is known of one version, nothing for one crates.io does not have.

    `checksum` is empty when the archive has another than the index. `runs_code`
    says whether it has a build script or is a procedural macro, None when its
    archive does not say.
    """

    checksum: str = ""
    published: datetime | None = None
    yanked: bool = False
    runs_code: bool | None = None


def releases(
    versions: Iterable[PackageVersion], transport: httpx2.BaseTransport | None = None
) -> dict[PackageVersion, Release | None]:
    """Return each version's release, None for one without a usable answer.

    `transport` is for tests.
    """
    wanted = list(dict.fromkeys(versions))
    names = list(dict.fromkeys(version.name for version in wanted))
    with _Registry(transport) as registry, ThreadPoolExecutor(WORKERS) as pool:
        listed = dict(
            zip(names, pool.map(logged(registry.versions), names), strict=True)
        )

        def release(asked: PackageVersion) -> Release | None:
            own = listed[asked.name]
            if own is None:
                return None
            known = next((item for item in own if item.number == asked.version), None)
            return Release() if known is None else registry.release(asked.name, known)

        return dict(zip(wanted, pool.map(logged(release), wanted), strict=True))


def versions(name: str, transport: httpx2.BaseTransport | None = None) -> list[Version]:
    """Return the versions of a crate; `CratesError` when there are none."""
    with _Registry(transport) as registry:
        listed = registry.versions(name)
    if not listed:
        raise CratesError(f"crates.io has no crate {name}.")
    return listed


def check_reachable(version: PackageVersion) -> None:
    """Raise `CratesError` unless the index and the archives have a version."""
    release = releases([version])[version]
    if release is None or not release.checksum:
        raise CratesError("crates.io does not answer with a known release.")


class _Registry:
    """The index and the archives, for the questions of one check."""

    def __init__(self, transport: httpx2.BaseTransport | None = None) -> None:
        self._index = JsonApi(
            "The index of crates.io", INDEX_URL, CratesError, transport
        )
        self._archives = JsonApi("crates.io", ARCHIVES_URL, CratesError, transport)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self._index.__exit__()
        self._archives.__exit__()

    def versions(self, name: str) -> list[Version]:
        """Return what the index lists under exactly this name."""
        text = found(lambda: self._index.text(index_path(name)))
        if text is None:
            return []
        try:
            entries = [json.loads(line) for line in text.splitlines() if line]
            return [_version(entry) for entry in entries if entry["name"] == name]
        except (ValueError, KeyError, TypeError, RecursionError) as error:
            raise self._index.unreadable("a line is no version") from error

    def release(self, name: str, version: Version) -> Release:
        """Return what the index and the archive say of a version."""
        file = quote(f"{name}-{version.number}.crate", safe="")
        data = found(lambda: self._archives.data(f"/crates/{quote(name)}/{file}"))
        same = data is not None and hashlib.sha256(data).hexdigest() == version.checksum
        return Release(
            version.checksum if same else "",
            version.published,
            version.yanked,
            runs_code(data, f"{name}-{version.number}") if data and same else None,
        )


def index_path(name: str) -> str:
    """Return where the index has a crate, by the rule of cargo's reference."""
    lower = name.lower()
    if len(lower) < _SHORT:
        folder = str(len(lower))
    elif len(lower) == _SHORT:
        folder = f"{_SHORT}/{lower[0]}"
    else:
        folder = f"{lower[:_PREFIX]}/{lower[_PREFIX : 2 * _PREFIX]}"
    return f"/{quote(f'{folder}/{lower}')}"


def _version(entry: Table) -> Version:
    """Read a line of the index; anything amiss raises."""
    number, checksum, yanked = entry["vers"], entry["cksum"], entry["yanked"]
    published, rust = entry.get("pubtime"), entry.get("rust_version")
    if not isinstance(checksum, str) or not isinstance(yanked, bool):
        raise TypeError("a checksum or mark has another type")
    precedence(number)
    time = None if published is None else datetime.fromisoformat(published)
    if time is not None and time.utcoffset() is None:
        raise ValueError("a time has no zone")
    return Version(
        number, checksum, yanked, time, rust if isinstance(rust, str) else None
    )


def runs_code(archive: bytes, folder: str) -> bool | None:
    """Whether compiling a crate runs code of it, None when that is unclear.

    A build script runs before it is compiled, and a procedural macro in the
    compiler.
    """
    try:
        manifest, has_script = _unpack(archive, folder)
        if manifest is None:
            return None
        data = parse_toml(manifest)
        # Crates from before 2015 may have the older name.
        package = table(data, "package") or table(data, "project")
        library = table(data, "lib")
        kinds = library.get("crate-type", library.get("crate_type", []))
        build = package.get("build")
        if build is None:
            build = has_script
        return bool(
            build
            or library.get(_PROC_MACRO)
            or library.get("proc_macro")
            or _PROC_MACRO in kinds
        )
    except (
        *(OSError, EOFError, zlib.error, tarfile.TarError),
        *(ValueError, TypeError, RecursionError, OverflowError),
    ) as error:
        logger.warning(
            "dependencies: an archive cannot be read (%s)", type(error).__name__
        )
        return None


def _unpack(archive: bytes, folder: str) -> tuple[str | None, bool]:
    """Return a crate's manifest, and whether a build script lies beside it.

    Nothing is written. Two manifests are none, as only one is what cargo reads.
    """
    manifests: list[str | None] = []
    has_script = False
    stream = _Limited(gzip.GzipFile(fileobj=BytesIO(archive)))
    with tarfile.open(fileobj=stream, mode="r|") as files:
        for count, member in enumerate(files):
            if count >= _MAX_FILES:
                raise ValueError("it holds too many files")
            name = posixpath.normpath(member.name)
            if name == f"{folder}/{_BUILD_SCRIPT}":
                has_script = True
            elif name == f"{folder}/{_MANIFEST}":
                content = files.extractfile(member) if member.isreg() else None
                if content is None or member.size > _MAX_MANIFEST_BYTES:
                    manifests.append(None)
                else:
                    manifests.append(content.read().decode("utf-8"))
    return manifests[0] if len(manifests) == 1 else None, has_script


class _Limited(RawIOBase):
    """Unpacked bytes, an error once there are too many."""

    def __init__(self, stream: gzip.GzipFile) -> None:
        self._stream = stream
        self._left = _MAX_UNPACKED_BYTES

    def read(self, size: int = -1) -> bytes:
        data = self._stream.read(size)
        self._left -= len(data)
        if self._left < 0:
            raise ValueError("it unpacks to too much")
        return data
