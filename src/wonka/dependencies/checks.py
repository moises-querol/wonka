"""What fails for a new or updated package: pure checks over facts others fetch.

Each language's resolver supplies a package's registry facts, and
`wonka.dependencies.osv` its reports. A missing fact fails its check. A person
may accept any failure by its name, and nothing else does.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence, Set
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import NamedTuple

from wonka.config import SEVERITIES, DependencySettings
from wonka.dependencies.osv import Report, can_check
from wonka.lockfiles.model import Package
from wonka.toolchain import PYTHON


class Check(StrEnum):
    """What a package can fail, the gravest first.

    Each but the two kinds of report is the word a person accepts it by; a
    report goes by its ID. Every report ID holds a hyphen and no word does, so
    neither can be mistaken for the other.
    """

    MALWARE = "malware"
    HASH = "no_hash"
    SOURCE = "other_source"
    CODE = "unknown_code"
    BUILD = "needs_build"
    WHEEL = "no_wheel"
    DATE = "bad_date"
    AGE = "too_new"
    WITHDRAWN = "withdrawn"
    OSV = "no_osv"
    VULNERABILITY = "vulnerability"


@dataclass(frozen=True)
class Resolved:
    """A package a resolver chose, with its registry's facts, None when unknown.

    `released` is the registry's own date. `from_public_registry` is False too
    for a Go module that a `replace` line swaps. `hash_verified` says that the
    lock file pins a hash of every file, for Go one that the public checksum
    database confirms. `has_wheel` matters for Python only. `runs_code` says
    whether installing or building the package runs code of its own.
    `withdrawn` says its publisher took the release back, as when one is yanked.
    `needs_build` says what it needs is unknown until it is built, so the list of
    packages is not complete.
    """

    package: Package
    released: datetime | None = None
    from_public_registry: bool | None = None
    hash_verified: bool | None = None
    has_wheel: bool | None = None
    runs_code: bool | None = None
    withdrawn: bool = False
    needs_build: bool = False


class Exemption(NamedTuple):
    """One failure a person accepts, for one exact package.

    `package` is its `Package.digest`, so a copy from another source or with
    other files needs another exemption. `report_id` is the report's for malware
    and vulnerabilities, else empty.
    """

    package: str
    check: Check
    report_id: str = ""


@dataclass(frozen=True)
class Failure:
    """A check a package fails, and the report behind it, if one is."""

    check: Check
    reason: str
    report: Report | None = None

    @property
    def name(self) -> str:
        """What a person writes to accept it."""
        return self.report.id if self.report else self.check.value


@dataclass(frozen=True)
class Checked:
    """A package's failures, those a person accepted apart, and all its reports."""

    resolved: Resolved
    failures: tuple[Failure, ...]
    accepted: tuple[Failure, ...]
    reports: tuple[Report, ...]


def check_packages(
    packages: Iterable[Resolved],
    settings: DependencySettings,
    reports: Sequence[Report],
    osv_error: str | None,
    exemptions: Set[Exemption],
    now: datetime,
) -> list[Checked]:
    """Apply every check to each package, in the order given.

    `reports` is what `known_reports` last returned for these same packages.
    `osv_error` says why it gave no answer now, which fails every package
    without hiding what the reports say. `now` has a time zone.
    """
    checked = []
    for resolved in packages:
        version = resolved.package.package_version
        own = tuple(report for report in reports if report.package == version)
        found = [
            *_fact_failures(resolved, settings, now),
            *_osv_failures(resolved.package, osv_error),
            *_report_failures(own, settings),
        ]
        mine = {item for item in exemptions if item.package == resolved.package.digest}
        accepted = tuple(item for item in found if _accepts(mine, item))
        refused = tuple(item for item in found if item not in accepted)
        checked.append(Checked(resolved, refused, accepted, own))
    return checked


def _accepts(exemptions: Set[Exemption], failure: Failure) -> bool:
    """Whether a person accepted this failure: a report under any of its IDs.

    One accepted as a vulnerability counts no more once it marks malware.
    """
    ids = failure.report.ids if failure.report else {""}
    return any(
        item.check is failure.check and item.report_id in ids for item in exemptions
    )


def _fact_failures(
    resolved: Resolved, settings: DependencySettings, now: datetime
) -> Iterator[Failure]:
    package = resolved.package
    dated = _date_failure(resolved.released, settings.min_age_days, now)
    if dated:
        yield dated
    if resolved.from_public_registry is not True:
        yield Failure(Check.SOURCE, "It is not known to come from the public registry.")
    if package.is_build_requirement:
        yield Failure(
            Check.HASH,
            "It is a build requirement: no lock file pins its version or its files, "
            "so each build picks them anew.",
        )
    elif resolved.hash_verified is not True or not package.hashes:
        yield Failure(Check.HASH, "The lock file has no verified hash of it.")
    if resolved.needs_build:
        yield Failure(
            Check.BUILD,
            "Only building it tells which packages it needs, so this list may lack "
            "some.",
        )
    if package.ecosystem == PYTHON and resolved.has_wheel is not True:
        yield Failure(
            Check.WHEEL, "It is not known to have a wheel that fits the sandbox."
        )
    if resolved.withdrawn:
        yield Failure(Check.WITHDRAWN, "Its publisher withdrew this release.")
    if resolved.runs_code is None:
        yield Failure(Check.CODE, "It is not known whether it runs code of its own.")


def _date_failure(
    released: datetime | None, days: int, now: datetime
) -> Failure | None:
    if released is None or released.utcoffset() is None:
        return Failure(Check.DATE, "Its release date is not known.")
    # Two dates in one zone subtract by wall clock, which a clock change skews.
    age = now.astimezone(UTC) - released.astimezone(UTC)
    if age.total_seconds() < 0:
        return Failure(Check.DATE, "Its release date is in the future.")
    if age.days < days:
        unit = "day" if days == 1 else "days"
        return Failure(Check.AGE, f"It was released less than {days} {unit} ago.")
    return None


def _osv_failures(package: Package, error: str | None) -> Iterator[Failure]:
    if not can_check(package):
        yield Failure(
            Check.OSV, "OSV cannot check it, since it has no exact public version."
        )
    elif error is not None:
        yield Failure(Check.OSV, error or "OSV gave no answer.")


def _report_failures(
    reports: Iterable[Report], settings: DependencySettings
) -> Iterator[Failure]:
    lowest = SEVERITIES.index(settings.refuse_severity)
    for report in reports:
        if report.malware:
            yield Failure(Check.MALWARE, f"{report.id} marks it as malware.", report)
        elif report.severity is None or SEVERITIES.index(report.severity) >= lowest:
            severity = report.severity or "unknown"
            reason = f"{report.id} reports a vulnerability of {severity} severity."
            yield Failure(Check.VULNERABILITY, reason, report)
