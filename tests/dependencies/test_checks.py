"""What refuses a new package, from its registry facts and its reports."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest

from wonka.config import SEVERITIES, DependencySettings, Severity
from wonka.dependencies.checks import (
    Check,
    Checked,
    Exemption,
    Resolved,
    check_packages,
)
from wonka.dependencies.osv import Report
from wonka.lockfiles.model import BUILD_REQUIREMENT, Package
from wonka.toolchain import GO, NODE, PYTHON, RUST

NOW = datetime(2026, 12, 19, 12, tzinfo=UTC)
LODASH = Package(NODE, "lodash", "4.17.21", hashes=frozenset({"sha512-a"}))
DEFAULTS = DependencySettings()
GOOD = Resolved(
    LODASH,
    released=NOW - timedelta(days=30),
    from_public_registry=True,
    hash_verified=True,
    runs_code=False,
)


def report(
    name: str = "GHSA-a",
    severity: Severity | None = "high",
    *,
    aliases: Sequence[str] = (),
    malware: bool = False,
    package: Package = LODASH,
) -> Report:
    return Report(package.package_version, name, frozenset(aliases), malware, severity)


def check(
    resolved: Resolved = GOOD,
    *reports: Report,
    settings: DependencySettings = DEFAULTS,
    exempt: Sequence[tuple[Check, str]] = (),
) -> Checked:
    exemptions = {Exemption(resolved.package.digest, *item) for item in exempt}
    (checked,) = check_packages([resolved], settings, reports, None, exemptions, NOW)
    return checked


def failed(checked: Checked) -> list[Check]:
    return [failure.check for failure in checked.failures]


@pytest.mark.parametrize("ecosystem", [NODE, GO, RUST, PYTHON])
def test_a_package_that_meets_every_check_passes(ecosystem: str) -> None:
    package = replace(LODASH, ecosystem=ecosystem)
    wheel = True if ecosystem == PYTHON else None

    checked = check(replace(GOOD, package=package, has_wheel=wheel))

    assert checked.failures == ()
    assert checked.reports == ()


def test_a_package_that_runs_code_passes_and_says_so() -> None:
    checked = check(replace(GOOD, runs_code=True))

    assert checked.failures == ()
    assert checked.resolved.runs_code


@pytest.mark.parametrize(
    ("facts", "expected"),
    [
        ({"released": None}, Check.DATE),
        ({"from_public_registry": None}, Check.SOURCE),
        ({"from_public_registry": False}, Check.SOURCE),
        ({"hash_verified": None}, Check.HASH),
        ({"hash_verified": False}, Check.HASH),
        ({"package": replace(LODASH, hashes=frozenset())}, Check.HASH),
        ({"package": replace(LODASH, ecosystem=PYTHON)}, Check.WHEEL),
        (
            {"package": replace(LODASH, ecosystem=PYTHON), "has_wheel": False},
            Check.WHEEL,
        ),
        ({"runs_code": None}, Check.CODE),
        ({"withdrawn": True}, Check.WITHDRAWN),
    ],
)
def test_a_failed_or_unknown_fact_fails_its_check(
    facts: dict[str, Any], expected: Check
) -> None:
    assert failed(check(replace(GOOD, **facts))) == [expected]


def test_a_package_with_no_facts_fails_every_one() -> None:
    bare = Resolved(Package(PYTHON, "django", "3.2"))

    assert failed(check(bare)) == [
        Check.DATE,
        Check.SOURCE,
        Check.HASH,
        Check.WHEEL,
        Check.CODE,
    ]


@pytest.mark.parametrize(
    ("released", "days", "reason"),
    [
        (NOW - timedelta(days=7), 7, None),
        (NOW - timedelta(days=7) + timedelta(seconds=1), 7, "less than 7 days"),
        (NOW - timedelta(hours=1), 1, "less than 1 day ago"),
        (NOW, 0, None),
        (NOW + timedelta(seconds=1), 0, "in the future"),
        (NOW + timedelta(days=30), 7, "in the future"),
        # 13:59 at +02:00 is 11:59 UTC, a minute ago.
        (
            datetime(2026, 12, 19, 13, 59, tzinfo=timezone(timedelta(hours=2))),
            0,
            None,
        ),
        (datetime(2020, 1, 1), 0, "not known"),
        (NOW - timedelta(days=30), 10**12, "less than"),
    ],
)
def test_release_age(released: datetime, days: int, reason: str | None) -> None:
    checked = check(
        replace(GOOD, released=released),
        settings=DependencySettings(min_age_days=days),
    )

    if reason is None:
        assert checked.failures == ()
    else:
        (failure,) = checked.failures
        young = reason.startswith("less than")
        assert failure.check is (Check.AGE if young else Check.DATE)
        assert reason in failure.reason


@pytest.mark.parametrize(
    ("lowest", "refused"),
    [
        ("low", ["low", "moderate", "high", "critical"]),
        ("moderate", ["moderate", "high", "critical"]),
        ("high", ["high", "critical"]),
        ("critical", ["critical"]),
    ],
)
def test_refuse_severity_refuses_from_that_level_and_lists_the_rest(
    lowest: Severity, refused: list[str]
) -> None:
    reports = [report(f"GHSA-{level}", level) for level in SEVERITIES]
    unknown = report("GO-1", None)

    checked = check(
        GOOD,
        *reports,
        unknown,
        settings=DependencySettings(refuse_severity=lowest),
    )

    assert checked.reports == (*reports, unknown)
    assert {failure.check for failure in checked.failures} == {Check.VULNERABILITY}
    assert [failure.report.id for failure in checked.failures if failure.report] == [
        *(f"GHSA-{level}" for level in refused),
        "GO-1",
    ]


@pytest.mark.parametrize("severity", ["critical", None])
@pytest.mark.parametrize("named", ["GHSA-a", "CVE-1"])
def test_an_exemption_covers_a_report_under_any_of_its_ids(
    severity: Severity | None, named: str
) -> None:
    known = report(severity=severity, aliases=["CVE-1"])

    checked = check(GOOD, known, exempt=[(Check.VULNERABILITY, named)])

    assert checked.failures == ()
    assert checked.reports == (known,)


def test_an_exemption_leaves_another_refusing_report() -> None:
    other = report("GHSA-b")

    checked = check(
        GOOD, report("GHSA-a"), other, exempt=[(Check.VULNERABILITY, "GHSA-a")]
    )

    assert [failure.report for failure in checked.failures] == [other]


@pytest.mark.parametrize(
    "package",
    [
        replace(LODASH, version="4.17.20"),
        replace(LODASH, name="lodash-es"),
        replace(LODASH, ecosystem=PYTHON),
        replace(LODASH, source="elsewhere"),
        replace(LODASH, hashes=frozenset({"sha512-b"})),
    ],
)
def test_an_exemption_is_for_one_exact_package(package: Package) -> None:
    exemptions = {Exemption(package.digest, Check.VULNERABILITY, "GHSA-a")}

    (checked,) = check_packages(
        [GOOD], DependencySettings(), [report()], None, exemptions, NOW
    )

    assert failed(checked) == [Check.VULNERABILITY]


def test_an_exemption_lifts_no_other_check() -> None:
    checked = check(
        replace(GOOD, released=NOW), report(), exempt=[(Check.VULNERABILITY, "GHSA-a")]
    )

    assert failed(checked) == [Check.AGE]


@pytest.mark.parametrize("severity", ["low", None])
def test_only_its_own_exemption_accepts_malware(severity: Severity | None) -> None:
    malware = report("MAL-1", severity, aliases=["GHSA-a"], malware=True)
    lenient = DependencySettings(refuse_severity="critical")

    refused = check(
        GOOD, malware, settings=lenient, exempt=[(Check.VULNERABILITY, "GHSA-a")]
    )
    accepted = check(GOOD, malware, settings=lenient, exempt=[(Check.MALWARE, "MAL-1")])

    assert [failure.report for failure in refused.failures] == [malware]
    assert failed(refused) == [Check.MALWARE]
    assert accepted.failures == ()
    assert [failure.check for failure in accepted.accepted] == [Check.MALWARE]


@pytest.mark.parametrize("word", list(Check))
def test_an_exemption_accepts_its_own_check_alone(word: Check) -> None:
    bad = Resolved(replace(LODASH, ecosystem=PYTHON, hashes=frozenset()))
    everything = {Check.HASH, Check.SOURCE, Check.CODE, Check.WHEEL, Check.DATE}

    checked = check(bad, exempt=[(word, "")])

    assert set(failed(checked)) == everything - {word}


def test_a_build_requirement_is_known_to_nobody() -> None:
    package = Package(PYTHON, "setuptools", ">=40", f"{BUILD_REQUIREMENT} ")

    checked = check(replace(GOOD, package=package, has_wheel=True))

    assert failed(checked) == [Check.HASH, Check.OSV]


def test_reports_count_only_for_their_own_package_version() -> None:
    older = replace(LODASH, version="4.17.20")

    checked = check(GOOD, report(package=older))

    assert checked.failures == ()
    assert checked.reports == ()


def test_without_osvs_answer_every_package_fails_that_check_too() -> None:
    other = replace(GOOD, package=replace(LODASH, name="react"))

    checked = check_packages(
        [GOOD, replace(other, released=None)],
        DependencySettings(),
        [report()],
        "OSV could not check the packages: it answered 503.",
        set(),
        NOW,
    )

    assert [failed(each) for each in checked] == [
        [Check.OSV, Check.VULNERABILITY],
        [Check.DATE, Check.OSV],
    ]
    assert "it answered 503" in checked[0].failures[0].reason


def test_an_osv_error_without_a_message_still_names_osv() -> None:
    (checked,) = check_packages([GOOD], DependencySettings(), [], "", set(), NOW)

    assert "OSV" in checked.failures[0].reason
