"""The known reports on packages, from OSV, the only module that knows its API.

It reports, and the caller decides what blocks. OSV receives ecosystems, names,
and versions only. Everything it answers is untrusted: an ID is checked before
it goes into a URL or a message, and a report's text is never kept.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import httpx2

from wonka.config import SEVERITIES, Severity
from wonka.dependencies.cvss import base_score
from wonka.dependencies.web import WORKERS, ApiError, Json, JsonApi
from wonka.lockfiles.model import Package, PackageVersion, shown
from wonka.toolchain import GO, NODE, PYTHON, RUST

OSV_URL = "https://api.osv.dev"
_API = f"{OSV_URL}/v1"
# OSV takes every spelling of a PyPI or crates.io name, and a Go version with
# its `v`, so names and versions go out as the lock file writes them.
_ECOSYSTEMS = {PYTHON: "PyPI", NODE: "npm", GO: "Go", RUST: "crates.io"}
# More queries in one request are refused.
_MAX_QUERIES = 1000
_MAX_PAGES = 100
# The lowest score of each severity in CVSS v3, whose medium is our moderate.
_LOWEST_SCORES: tuple[tuple[Severity, float], ...] = (
    ("critical", 9.0),
    ("high", 7.0),
    ("moderate", 4.0),
)
# OSV names a report `<database>-<entry>`, so each ID has a hyphen.
REPORT_ID = re.compile(r"(?=[^-]+-)[A-Za-z0-9][A-Za-z0-9._:-]{0,99}")
_MALWARE_ID = "MAL-"
_MALWARE_CWE = "CWE-506"


class OsvError(ApiError):
    """OSV could not check every package; the message holds none of its text."""


@dataclass(frozen=True)
class Report:
    """One known problem of a package version, under all the IDs it goes by.

    Records that are aliases of each other are one report: `id` is one of
    theirs, and `aliases` holds every other ID. `severity` is None when unknown.
    """

    package: PackageVersion
    id: str
    aliases: frozenset[str]
    malware: bool
    severity: Severity | None

    @property
    def ids(self) -> frozenset[str]:
        return self.aliases | {self.id}


@dataclass(frozen=True)
class _Record:
    """What is kept of one OSV record.

    `rated` is the severity its database gives it, and `scores` those of its
    CVSS v3 vectors, None for a vector that cannot be read.
    """

    id: str
    ids: frozenset[str]
    malware: bool
    rated: Severity | None
    scores: tuple[Severity | None, ...]


def can_check(package: Package) -> bool:
    """Whether OSV can look the package up: it knows only exact versions."""
    version = package.package_version
    return (
        version.ecosystem in _ECOSYSTEMS
        and all(version)
        and not package.is_build_requirement
    )


def known_reports(
    packages: Iterable[Package], transport: httpx2.BaseTransport | None = None
) -> list[Report]:
    """Return every report OSV has on these exact package versions.

    Raises `OsvError` unless all of them were checked completely, so an empty
    list means that OSV knows of nothing. `transport` is for tests.
    """
    versions = list(dict.fromkeys(package.package_version for package in packages))
    for version in versions:
        if version.ecosystem not in _ECOSYSTEMS or not all(version):
            raise OsvError(
                f"OSV cannot check {shown(version.name) or 'a package with no name'}: "
                "it has no exact version in a public registry."
            )
    with JsonApi("OSV", _API, OsvError, transport) as api:
        osv = _Osv(api)
        found: dict[PackageVersion, set[str]] = {}
        for start in range(0, len(versions), _MAX_QUERIES):
            found |= osv.report_ids(versions[start : start + _MAX_QUERIES])
        wanted = sorted(set().union(*found.values()))
        with ThreadPoolExecutor(WORKERS) as pool:
            fetched = dict(zip(wanted, pool.map(osv.record, wanted), strict=True))
    reports = []
    for version in versions:
        records = [fetched[report_id] for report_id in sorted(found[version])]
        standing = [record for record in records if record is not None]
        reports += [_report(version, group) for group in _groups(standing)]
    return reports


class _Osv:
    """OSV's two requests, and the reading of what they answer."""

    def __init__(self, api: JsonApi) -> None:
        self._api = api

    def report_ids(
        self, versions: list[PackageVersion]
    ) -> dict[PackageVersion, set[str]]:
        """Return the IDs of each version's reports, from every page of them."""
        found: dict[PackageVersion, set[str]] = {version: set() for version in versions}
        pending = [(version, "") for version in versions]
        for _ in range(_MAX_PAGES):
            queries = [_query(version, token) for version, token in pending]
            answer = self._api.request("POST", "/querybatch", {"queries": queries})
            results = self._api.objects(answer, "results")
            if len(results) != len(pending):
                raise self._api.unreadable("it did not answer for every package")
            following = []
            for (version, _), result in zip(pending, results, strict=True):
                found[version] |= {
                    self._id(item) for item in self._api.objects(result, "vulns")
                }
                # A page with a token is not the last, even when it is empty.
                token = result.get("next_page_token") or ""
                if not isinstance(token, str):
                    raise self._api.unreadable("a page token is not text")
                if token:
                    following.append((version, token))
            if not following:
                return found
            pending = following
        raise OsvError(f"OSV's answer did not end after {_MAX_PAGES} pages.")

    def record(self, report_id: str) -> _Record | None:
        """Return one record, or None when its database has withdrawn it."""
        data = self._api.request("GET", f"/vulns/{report_id}")
        if self._id(data) != report_id:
            raise self._api.unreadable(f"it sent another report for {report_id}")
        return None if data.get("withdrawn") else self._record(report_id, data)

    def _id(self, data: Json) -> str:
        value = data.get("id")
        if not isinstance(value, str) or not REPORT_ID.fullmatch(value):
            raise self._api.unreadable("a report has no valid ID")
        return value

    def _record(self, report_id: str, data: Json) -> _Record:
        own = data.get("database_specific") or {}
        if not isinstance(own, dict):
            raise self._api.unreadable(
                f"database_specific of {report_id} is not an object"
            )
        # An alias that is no valid ID still marks malware, but is never shown.
        names = [report_id, *self._api.strings(data, "aliases")]
        rated = own.get("severity")
        return _Record(
            id=report_id,
            ids=frozenset(name for name in names if REPORT_ID.fullmatch(name)),
            malware=any(name.upper().startswith(_MALWARE_ID) for name in names)
            or _MALWARE_CWE in self._api.strings(own, "cwe_ids"),
            rated=_rating(rated) if isinstance(rated, str) else None,
            scores=tuple(self._scores(data)),
        )

    def _scores(self, data: Json) -> Iterator[Severity | None]:
        """Rate each CVSS v3 vector, of the whole record or of one package in it."""
        for holder in (data, *self._api.objects(data, "affected")):
            for entry in self._api.objects(holder, "severity"):
                if entry.get("type") != "CVSS_V3":
                    continue
                try:
                    score = base_score(str(entry.get("score")))
                except ValueError:
                    yield None
                    continue
                yield _level(score)


def _query(version: PackageVersion, token: str) -> Json:
    query: Json = {
        "package": {
            "ecosystem": _ECOSYSTEMS[version.ecosystem],
            "name": version.name,
        },
        "version": version.version,
    }
    return query | ({"page_token": token} if token else {})


def _rating(text: str) -> Severity | None:
    levels: dict[str, Severity] = {level: level for level in SEVERITIES}
    return levels.get(text.lower())


def _level(score: float) -> Severity:
    """Rate a CVSS v3 score."""
    for severity, lowest in _LOWEST_SCORES:
        if score >= lowest:
            return severity
    return "low"


def _groups(records: list[_Record]) -> list[list[_Record]]:
    """Put records that share an ID together, also through a third one.

    Aliases count both ways, although a record may be missing from its alias.
    """
    groups: list[tuple[set[str], list[_Record]]] = []
    for record in records:
        ids, members = set(record.ids), [record]
        apart = []
        for group in groups:
            if ids.isdisjoint(group[0]):
                apart.append(group)
            else:
                ids |= group[0]
                members = group[1] + members
        groups = [*apart, (ids, members)]
    return [members for _, members in groups]


def _report(package: PackageVersion, records: list[_Record]) -> Report:
    malware = any(record.malware for record in records)
    # GitHub's reports are the ones most people know, after a malware marker.
    chosen = min(
        (record.id for record in records),
        key=lambda name: (
            not name.startswith(_MALWARE_ID),
            not name.startswith("GHSA-"),
            name,
        ),
    )
    ids = frozenset().union(*(record.ids for record in records))
    return Report(package, chosen, ids - {chosen}, malware, _severity(records))


def _severity(records: list[_Record]) -> Severity | None:
    """Return the highest severity a database gives, or else a CVSS v3 score does."""
    levels: list[Severity | None] = [
        record.rated for record in records if record.rated is not None
    ] or [level for record in records for level in record.scores]
    known = [level for level in levels if level is not None]
    # A vector nobody can read may be the highest one.
    if not known or len(known) < len(levels):
        return None
    return SEVERITIES[max(map(SEVERITIES.index, known))]
