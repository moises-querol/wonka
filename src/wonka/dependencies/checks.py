"""What refuses a new or updated package: pure checks over facts others fetch.

Each language's resolver supplies a package's registry facts, and
`wonka.dependencies.osv` its reports. A missing fact fails its check.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence, Set
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import NamedTuple

from wonka.config import SEVERITIES, DependencySettings
from wonka.dependencies.osv import OsvError, Report
from wonka.lockfiles.model import Package, PackageVersion
from wonka.toolchain import PYTHON


class Check(StrEnum):
    """What a package is checked for."""

    AGE = "release age"
    SOURCE = "public registry"
    HASH = "hash"
    WHEEL = "wheel"
    CODE = "code of its own"
    OSV = "OSV"
    MALWARE = "malware"
    VULNERABILITY = "vulnerability"


@dataclass(frozen=True)
class Resolved:
    """A package a resolver chose, with its registry's facts, None when unknown.

    `released` is the registry's own date. `from_public_registry` is False too
    for a Go module that a `replace` line swaps. `hash_verified` says that the
    lock file pins a hash of every file, for Go one that the public checksum
    database confirms. `has_wheel` matters for Python only. `runs_code` says
    whether installing or building the package runs code of its own.
    """

    package: Package
    released: datetime | None = None
    from_public_registry: bool | None = None
    hash_verified: bool | None = None
    has_wheel: bool | None = None
    runs_code: bool | None = None


class Exemption(NamedTuple):
    """One vulnerability report a person accepts, for one package version."""

    package: PackageVersion
    report_id: str


@dataclass(frozen=True)
class Failure:
    """A check that refuses a package, and the report behind it, if one is."""

    check: Check
    reason: str
    report: Report | None = None


@dataclass(frozen=True)
class Checked:
    """A package's failed checks, none when it passes, and all its reports."""

    resolved: Resolved
    failures: tuple[Failure, ...]
    reports: tuple[Report, ...]


def check_packages(
    packages: Iterable[Resolved],
    settings: DependencySettings,
    reports: Sequence[Report] | OsvError,
    exemptions: Set[Exemption],
    now: datetime,
) -> list[Checked]:
    """Apply every check to each package, in the order given.

    `reports` is what `known_reports` returned for these same packages, or the
    error it raised, which fails every package. `now` has a time zone.
    """
    checked = []
    for resolved in packages:
        version = resolved.package.package_version
        failures = list(_fact_failures(resolved, settings, now))
        own: tuple[Report, ...] = ()
        if isinstance(reports, OsvError):
            failures.append(Failure(Check.OSV, str(reports) or "OSV gave no answer."))
        else:
            own = tuple(report for report in reports if report.package == version)
            exempt = {item.report_id for item in exemptions if item.package == version}
            failures += _report_failures(own, settings, exempt)
        checked.append(Checked(resolved, tuple(failures), own))
    return checked


def _fact_failures(
    resolved: Resolved, settings: DependencySettings, now: datetime
) -> Iterator[Failure]:
    too_new = _too_new(resolved.released, settings.min_age_days, now)
    if too_new:
        yield Failure(Check.AGE, too_new)
    if resolved.from_public_registry is not True:
        yield Failure(Check.SOURCE, "It is not known to come from the public registry.")
    if resolved.hash_verified is not True or not resolved.package.hashes:
        yield Failure(Check.HASH, "The lock file has no verified hash of it.")
    if resolved.package.ecosystem == PYTHON and resolved.has_wheel is not True:
        yield Failure(Check.WHEEL, "It is not known to have a wheel.")
    if resolved.runs_code is None:
        yield Failure(Check.CODE, "It is not known whether it runs code of its own.")


def _too_new(released: datetime | None, days: int, now: datetime) -> str | None:
    """Say why a release date fails, or return None when it is old enough."""
    if released is None or released.utcoffset() is None:
        return "Its release date is not known."
    # Two dates in one zone subtract by wall clock, which a clock change skews.
    age = now.astimezone(UTC) - released.astimezone(UTC)
    if age.total_seconds() < 0:
        return "Its release date is in the future."
    if age.days < days:
        return f"It was released less than {days} day{'' if days == 1 else 's'} ago."
    return None


def _report_failures(
    reports: Iterable[Report], settings: DependencySettings, exempt: Set[str]
) -> Iterator[Failure]:
    lowest = SEVERITIES.index(settings.refuse_severity)
    for report in reports:
        if report.malware:
            yield Failure(Check.MALWARE, f"{report.id} marks it as malware.", report)
        elif report.ids.isdisjoint(exempt) and (
            report.severity is None or SEVERITIES.index(report.severity) >= lowest
        ):
            severity = report.severity or "unknown"
            reason = f"{report.id} reports a vulnerability of {severity} severity."
            yield Failure(Check.VULNERABILITY, reason, report)
