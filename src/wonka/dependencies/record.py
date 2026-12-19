"""The packages an issue waits for or was allowed, as its log records them.

An approval is bound to one list: it stands only while the record holds the
same packages, versions, sources, and hashes, and the record drops it whenever
they change or a check fails again.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TypedDict

from wonka.config import DependencySettings
from wonka.dependencies.checks import (
    Check,
    Checked,
    Exemption,
    Resolved,
    check_packages,
)
from wonka.dependencies.osv import OsvError, Report
from wonka.dependencies.resolver import digest
from wonka.lockfiles.model import Package, PackageVersion, canonical
from wonka.workspace.log import (
    FINISHED,
    DependencyRecord,
    LogFields,
    PackageRecord,
    ReportRecord,
)


class _VersionFields(TypedDict):
    ecosystem: str
    name: str
    version: str


def package(record: PackageRecord) -> Package:
    return Package(
        record["ecosystem"],
        record["name"],
        record["version"],
        record["source"],
        frozenset(record["hashes"]),
    )


def facts(record: DependencyRecord) -> list[Resolved]:
    """Return each package once with its registry's facts, in the list's order."""
    found: dict[Package, Resolved] = {}
    for item in record["packages"]:
        released = item["released"]
        resolved = Resolved(
            package(item),
            datetime.fromisoformat(released) if released else None,
            item["from_public_registry"],
            item["hash_verified"],
            item["has_wheel"],
            item["runs_code"],
        )
        found.setdefault(resolved.package, resolved)
    return list(found.values())


def report_records(reports: Iterable[Report]) -> list[ReportRecord]:
    return [
        {
            **_version_fields(report.package),
            "id": report.id,
            "aliases": sorted(report.aliases),
            "malware": report.malware,
            "severity": report.severity,
        }
        for report in reports
    ]


def _version_fields(version: PackageVersion) -> _VersionFields:
    return {
        "ecosystem": version.ecosystem,
        "name": version.name,
        "version": version.version,
    }


def reports(record: DependencyRecord) -> list[Report]:
    return [
        Report(
            PackageVersion(item["ecosystem"], item["name"], item["version"]),
            item["id"],
            frozenset(item["aliases"]),
            item["malware"],
            item["severity"],
        )
        for item in record["reports"]
    ]


def exemptions(log: LogFields) -> set[Exemption]:
    """Return every report a person exempted on the issue."""
    return {
        Exemption(
            PackageVersion(item["ecosystem"], item["name"], item["version"]),
            item["report"],
        )
        for allow in log.get("allows", [])
        for item in allow["exemptions"]
    }


def check(
    log: LogFields,
    record: DependencyRecord,
    settings: DependencySettings,
    now: datetime,
) -> list[Checked]:
    """Apply every check to the recorded packages, with the issue's exemptions."""
    error = record["osv_error"]
    known: Sequence[Report] | OsvError = (
        reports(record) if error is None else OsvError(error)
    )
    return check_packages(facts(record), settings, known, exemptions(log), now)


def waits(log: LogFields) -> bool:
    """Whether a person has yet to approve the issue's packages."""
    record = log.get("dependencies")
    return (
        record is not None
        and bool(record["packages"])
        and "approved" not in record
        and log.get("status") not in FINISHED
    )


def approved_packages(log: LogFields) -> dict[str, set[Package]]:
    """Return the packages a person approved, by the file that may hold them."""
    record = log.get("dependencies")
    found: dict[str, set[Package]] = {}
    if record is not None and "approved" in record:
        for item in record["packages"]:
            found.setdefault(item["file"], set()).add(package(item))
    return found


def same_packages(one: DependencyRecord, other: DependencyRecord) -> bool:
    """Whether two records list the same packages, so one approval covers both."""
    return _identities(one) == _identities(other)


def _identities(record: DependencyRecord) -> set[tuple[str, Package]]:
    return {(item["file"], package(item)) for item in record["packages"]}


def list_key(record: DependencyRecord) -> str:
    """Identify what a person must have seen to approve the packages.

    It leaves out the text of an OSV error, which may differ each time.
    """
    return digest(
        canonical(
            [record["packages"], record["reports"], record["osv_error"] is not None]
        )
    )


def refusing_reports(results: Iterable[Checked]) -> list[Report]:
    """Return the vulnerability reports a person would have to exempt."""
    return [
        failure.report
        for result in results
        for failure in result.failures
        if failure.check is Check.VULNERABILITY and failure.report is not None
    ]


def blocked(results: Iterable[Checked]) -> bool:
    """Whether a check fails that no exemption can pass."""
    return any(
        failure.check is not Check.VULNERABILITY
        for result in results
        for failure in result.failures
    )


@dataclass(frozen=True)
class Approver:
    by: str
    at: str


def approver(log: LogFields) -> Approver | None:
    """Return who approved the issue's packages, and when, or None."""
    comment = log.get("dependencies", {}).get("approved")
    return next(
        (
            Approver(allow["by"], allow["at"])
            for allow in reversed(log.get("allows", []))
            if allow["comment"] == comment and allow["approved"]
        ),
        None,
    )
