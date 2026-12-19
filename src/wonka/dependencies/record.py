"""The packages an issue waits for or had approved, as its log records them.

An approval is bound to one list: it stands only while the record holds the
same packages, versions, sources, and hashes, and the record drops it whenever
they change or a check fails again.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import TypedDict

from wonka.config import DependencySettings
from wonka.dependencies.checks import (
    Check,
    Checked,
    Exemption,
    Failure,
    Resolved,
    check_packages,
)
from wonka.dependencies.osv import Report
from wonka.dependencies.resolver import digest
from wonka.lockfiles.model import Package, PackageVersion, canonical
from wonka.workspace.log import (
    FINISHED,
    DecisionRecord,
    DependencyRecord,
    ExemptionRecord,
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
            item["withdrawn"],
            item["needs_build"],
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
    """Return every failure a person accepted on the issue."""
    return {
        Exemption(item["package"], Check(item["check"]), item["report"] or "")
        for decision in log.get("decisions", [])
        for item in decision["exemptions"]
    }


def exempted_version(item: ExemptionRecord) -> PackageVersion:
    return PackageVersion(item["ecosystem"], item["name"], item["version"])


def failed(results: Iterable[Checked]) -> list[ExemptionRecord]:
    """Return each failure as the record that would accept it, or already does."""
    return [
        {
            **_version_fields(result.resolved.package.package_version),
            "package": result.resolved.package.digest,
            "check": failure.check.value,
            "report": failure.report.id if failure.report else None,
        }
        for result in results
        for failure in (*result.failures, *result.accepted)
    ]


def refusing(results: Iterable[Checked]) -> list[tuple[PackageVersion, Failure]]:
    """Return every failure nobody accepted, the gravest first."""
    found = [
        (result.resolved.package.package_version, failure)
        for result in results
        for failure in result.failures
    ]
    order = list(Check)
    return sorted(found, key=lambda item: order.index(item[1].check))


def check(
    log: LogFields,
    record: DependencyRecord,
    settings: DependencySettings,
    now: datetime,
    outage: str | None = None,
) -> list[Checked]:
    """Apply every check to the recorded packages, with the issue's exemptions.

    `outage` is why OSV did not answer just now, when the record does not say.
    """
    return check_packages(
        facts(record),
        settings,
        reports(record),
        record["osv_error"] if outage is None else outage,
        exemptions(log),
        now,
    )


def incomplete(record: DependencyRecord) -> bool:
    """Whether a package must be built before the list is known in full."""
    return any(item["needs_build"] for item in record["packages"])


def waits(log: LogFields) -> bool:
    """Whether the issue's packages are not approved, or not for now."""
    record = log.get("dependencies")
    return (
        record is not None
        and bool(record["packages"])
        and ("approved" not in record or "suspended" in record)
        and log.get("status") not in FINISHED
    )


def approved_packages(log: LogFields) -> dict[str, set[Package]]:
    """Return the approved packages, by the file that may hold them."""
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


def approval(log: LogFields) -> DecisionRecord | None:
    """Return the decision that approved the issue's packages, or None."""
    place = log.get("dependencies", {}).get("approved")
    return None if place is None else log.get("decisions", [])[place]


def automatic(log: LogFields) -> bool:
    """Whether the packages are approved, but by no person."""
    found = approval(log)
    return found is not None and found["by"] is None
