"""Go module releases, the only code that knows Go's public services.

The module proxy serves the files and the list of versions. The checksum
database is a log that numbers each version when it is first asked for and never
changes it. The index says when the proxy first saw a version, in the order of
time only. All three receive names and versions of public modules only, and
what they answer is untrusted text.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from statistics import median_low
from typing import NamedTuple, Self, TypeVar
from urllib.parse import quote

import httpx2

from wonka.dependencies.web import WORKERS, ApiError, JsonApi
from wonka.dependencies.working_copy import stamp
from wonka.lockfiles.go import parse_sum, retractions
from wonka.lockfiles.model import PackageVersion

logger = logging.getLogger(__name__)
PROXY_URL = "https://proxy.golang.org"
SUMDB_URL = "https://sum.golang.org"
INDEX_URL = "https://index.golang.org"
INCOMPATIBLE = "+incompatible"
_MISSING = {httpx2.codes.NOT_FOUND, httpx2.codes.GONE}
# The log's number of one version stands for a moment only roughly, as several
# are added at once. The middle one of a few is close enough.
_SAMPLES = 5
# A record's number, then a line each for the module's files and its go.mod.
_RECORD_LINES = 3
_VERSION = re.compile(
    r"v(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+incompatible)?", re.ASCII
)
# A version's numbers, whether it is a release, and the parts of a prerelease.
Precedence = tuple[int, int, int, bool, list[tuple[int, int, str]]]
_Range = tuple[Precedence, Precedence]
A = TypeVar("A")
T = TypeVar("T")


class GoError(ApiError):
    """A service gave no usable answer; the message holds none of its text."""


@dataclass(frozen=True)
class Release:
    """What is known of one version, nothing for one the services do not have.

    `hashes` are those of the checksum database, as `Package.hashes` has them.
    `released` is the date of the version's commit, which its publisher sets,
    but for a version the log took in later than a package must be old: then it
    is a time by which the log had it.
    """

    hashes: frozenset[str] = frozenset()
    released: datetime | None = None
    retracted: bool = False


class _Record(NamedTuple):
    """A version's place in the checksum database, and its hashes."""

    number: int
    hashes: frozenset[str]


# The time of a version's commit and its record, each None without one.
_Known = tuple[datetime | None, _Record | None]


def precedence(version: str) -> Precedence:
    """Return a key that orders versions as Go does, the oldest first."""
    found = _VERSION.fullmatch(version)
    if not found:
        raise ValueError("it names a version that is not one")
    major, minor, patch, before = found.groups()
    parts = [
        (0, int(part), "") if part.isdecimal() else (1, 0, part)
        for part in (before or "").split(".")
    ]
    return int(major), int(minor), int(patch), before is None, parts


def is_prerelease(version: str) -> bool:
    """Whether it is one, as is every version that stands for a mere commit."""
    return "-" in version


def releases(
    versions: Iterable[PackageVersion],
    min_age_days: int,
    transport: httpx2.BaseTransport | None = None,
) -> dict[PackageVersion, Release | None]:
    """Return each version's release, None for one without a usable answer.

    `transport` is for tests.
    """
    wanted = list(dict.fromkeys(versions))
    names = list(dict.fromkeys(version.name for version in wanted))
    with _Services(min_age_days, transport) as services:

        def known(version: PackageVersion) -> _Known:
            return services.committed(version), services.record(version)

        with ThreadPoolExecutor(WORKERS) as pool:
            ranges = dict(
                zip(names, pool.map(_logged(services.retracted), names), strict=True)
            )
            answers = list(pool.map(_logged(known), wanted))

        def release(version: PackageVersion, answer: _Known) -> Release | None:
            retracted = ranges[version.name]
            if retracted is None:
                return None
            commit, record = answer
            if commit is None or record is None:
                return Release()
            return Release(
                record.hashes,
                services.date(commit, record),
                _is_retracted(version.version, retracted),
            )

        found: dict[PackageVersion, Release | None] = {}
        for version, answer in zip(wanted, answers, strict=True):
            found[version] = answer and _logged(partial(release, version))(answer)
        return found


def newest(
    name: str, min_age_days: int, transport: httpx2.BaseTransport | None = None
) -> str:
    """Return the newest release that is old enough, else the newest there is.

    As in Go, a release its publisher took back counts only without another, and
    so does a prerelease, or a commit of a module without any version.
    """
    with _Services(min_age_days, transport) as services:
        candidates = services.candidates(name)
        for version in candidates:
            if services.is_old_enough(PackageVersion("", name, version)):
                return version
        return candidates[0]


def check_reachable(version: PackageVersion) -> None:
    """Raise `GoError` unless each service answers on a version the proxy has."""
    with _Services(1) as services:
        if services.committed(version) is None or services.record(version) is None:
            raise GoError("Go's services do not have a known release.")
        services.first_number()


class _Services:
    """The three services, for the questions of one check."""

    def __init__(
        self, min_age_days: int, transport: httpx2.BaseTransport | None = None
    ) -> None:
        self._proxy = JsonApi("Go's module proxy", PROXY_URL, GoError, transport)
        self._sums = JsonApi("Go's checksum database", SUMDB_URL, GoError, transport)
        self._index = JsonApi("Go's module index", INDEX_URL, GoError, transport)
        self._days = min_age_days
        self._start = datetime.now(UTC) - timedelta(days=min_age_days)
        # The log's number at the start of each day since then.
        self._numbers: dict[int, int] = {}

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        for api in (self._proxy, self._sums, self._index):
            api.__exit__()

    def committed(self, version: PackageVersion) -> datetime | None:
        """Return the time of a version's commit, None when the proxy has none."""
        path = f"/{_escape(version.name)}/@v/{_escape(version.version)}.info"
        data = _found(lambda: self._proxy.request("GET", path))
        if data is None:
            return None
        try:
            time = datetime.fromisoformat(data["Time"])
        except (KeyError, ValueError, TypeError) as error:
            raise self._proxy.unreadable("it has no time") from error
        if time.utcoffset() is None:
            raise self._proxy.unreadable("its time has no zone")
        return time

    def record(self, version: PackageVersion) -> _Record | None:
        """Return a version's record, None when the database has none."""
        path = f"/lookup/{_escape(version.name)}@{_escape(version.version)}"
        text = _found(lambda: self._sums.text(path))
        if text is None:
            return None
        number, *lines = text.split("\n")[:_RECORD_LINES]
        try:
            hashes = parse_sum("\n".join(lines))[version.name, version.version]
            return _Record(int(number), frozenset(hashes))
        except (KeyError, ValueError) as error:
            raise self._sums.unreadable("it holds no record of the version") from error

    def retracted(self, name: str) -> list[_Range]:
        """Return the ranges the newest version's go.mod takes back."""
        versions = self._versions(name)
        latest = versions[0] if versions else self._latest(name)
        if latest is None:
            return []
        try:
            return [
                (precedence(low), precedence(high))
                for low, high in retractions(self._mod(name, latest))
            ]
        except ValueError as error:
            raise self._proxy.unreadable("a go.mod in it is not valid") from error

    def candidates(self, name: str) -> list[str]:
        """Return the versions to choose from, the newest first."""
        versions = self._versions(name)
        if not versions:
            latest = self._latest(name)
            if latest is None:
                raise GoError(f"Go's module proxy has no module {name}.")
            return [latest]
        ranges = self.retracted(name)
        kept = [item for item in versions if not _is_retracted(item, ranges)]
        return kept or versions

    def date(self, commit: datetime, record: _Record) -> datetime:
        """Return the date of a version, as `Release` says."""
        if not self._days or record.number < self.first_number():
            return commit
        low, high = 0, self._days
        while high - low > 1:
            middle = (low + high) // 2
            if record.number < self._number(middle):
                high = middle
            else:
                low = middle
        return max(commit, self._start + timedelta(days=high))

    def is_old_enough(self, version: PackageVersion) -> bool:
        commit = self.committed(version)
        if commit is None or commit > self._start:
            return False
        if not self._days:
            return True
        record = self.record(version)
        return record is not None and record.number < self.first_number()

    def first_number(self) -> int:
        """Return the log's number when the time that is too new began."""
        return self._number(0)

    def _number(self, day: int) -> int:
        if day not in self._numbers:
            since = stamp(self._start + timedelta(days=day))
            text = self._index.text(f"/index?since={since}&limit={_SAMPLES}")
            numbers = []
            for line in text.splitlines():
                record = self.record(self._indexed(line))
                if record is not None:
                    numbers.append(record.number)
            if not numbers:
                raise self._index.unreadable("it names no version")
            self._numbers[day] = median_low(numbers)
        return self._numbers[day]

    def _indexed(self, line: str) -> PackageVersion:
        try:
            entry = json.loads(line)
            name, version = entry["Path"], entry["Version"]
        except (ValueError, TypeError, KeyError, RecursionError) as error:
            raise self._index.unreadable("a line names no version") from error
        if not isinstance(name, str) or not isinstance(version, str):
            raise self._index.unreadable("a line names no version")
        return PackageVersion("", name, version)

    def _versions(self, name: str) -> list[str]:
        """Return the listed versions Go would choose from, the newest first."""
        text = _found(lambda: self._proxy.text(f"/{_escape(name)}/@v/list")) or ""
        try:
            ordered = sorted(set(text.split()), key=precedence, reverse=True)
        except ValueError as error:
            raise self._proxy.unreadable("it lists no versions") from error
        own = [item for item in ordered if not item.endswith(INCOMPATIBLE)]
        if own and len(own) < len(ordered) and self._has_mod(name, own[0]):
            ordered = own
        return [item for item in ordered if not is_prerelease(item)] or ordered

    def _latest(self, name: str) -> str | None:
        data = _found(lambda: self._proxy.request("GET", f"/{_escape(name)}/@latest"))
        version = data and data.get("Version")
        if version is None:
            return None
        if not isinstance(version, str) or not _VERSION.fullmatch(version):
            raise self._proxy.unreadable("it names no version")
        return version

    def _has_mod(self, name: str, version: str) -> bool:
        """Whether a version has a go.mod, for which the proxy else writes one."""
        return self._mod(name, version) != f"module {name}\n"

    def _mod(self, name: str, version: str) -> str:
        return self._proxy.text(f"/{_escape(name)}/@v/{_escape(version)}.mod")


def _logged(ask: Callable[[A], T]) -> Callable[[A], T | None]:
    """Turn a question that gets no usable answer into None, and log why."""

    def answer(about: A) -> T | None:
        try:
            return ask(about)
        except GoError as error:
            logger.warning("dependencies: %s", error)
            return None

    return answer


def _found(ask: Callable[[], T]) -> T | None:
    try:
        return ask()
    except GoError as error:
        if error.status in _MISSING:
            return None
        raise


def _escape(text: str) -> str:
    """Write a path or version as the services take it, without capitals."""
    escaped = re.sub(r"[A-Z]", lambda found: f"!{found[0].lower()}", text)
    return quote(escaped, safe="/!+~")


def _is_retracted(version: str, ranges: Sequence[_Range]) -> bool:
    place = precedence(version)
    return any(low <= place <= high for low, high in ranges)
