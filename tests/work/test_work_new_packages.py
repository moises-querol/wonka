"""Packages that pass every check need no person, who can accept any failure."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fake_dependencies import (
    APPROVED,
    BASE,
    GHSA,
    MUCH_LATER,
    OTHER,
    FakeRegistry,
    approved,
    dependency_settings,
    implements,
    locked,
    outcome,
    replied,
    report,
    says,
    work,
)
from fake_github import FakeGitHub, notices
from helpers import FakeAgentRuns, StoredPlan, read_log, verdict, writes

from wonka.dependencies.checks import Check
from wonka.dependencies.osv import REPORT_ID, Report

MALWARE = "MAL-2026-1"
MUCH_LATER_STILL = "2026-03-01T00:00:00Z"
H11_ENTRY = locked("h11", "0.16.0")


@dataclass(frozen=True)
class Case:
    """Something h11 fails, the name that accepts it, and what that means."""

    name: str
    meaning: str
    facts: dict[str, Any] = field(default_factory=dict)
    entry: str = H11_ENTRY
    reports: tuple[Report, ...] = ()
    outage: bool = False

    def apply(self, registry: FakeRegistry) -> None:
        registry.facts["h11"] = self.facts
        registry.entries["h11"] = self.entry
        registry.reports = list(self.reports)
        registry.outage = self.outage


CASES = [
    Case("too_new", "so new", {"released": datetime.now(UTC)}),
    Case("bad_date", "how old", {"released": None}),
    Case("bad_date", "how old", {"released": datetime.now(UTC) + timedelta(days=999)}),
    Case(
        "no_wheel",
        "runs its build code with a network",
        {"has_wheel": False},
        H11_ENTRY.replace("wheels = [{", "sdist = {").replace("}]", "}"),
    ),
    Case("withdrawn", "took the release back", {"withdrawn": True}),
    Case("unknown_code", "may run code of its own", {"runs_code": None}),
    Case(
        "no_hash",
        "whether the file it installs later is the one that was checked",
        {"hash_verified": False},
        H11_ENTRY.replace(', hash = "sha256:h110.16.0"', ""),
    ),
    Case(
        "other_source",
        "cannot vouch for where",
        {"from_public_registry": False},
        H11_ENTRY.replace("https://pypi.org/simple", "https://other.example/simple"),
    ),
    Case("no_osv", "may have been missed", outage=True),
    Case(GHSA, "comes with the package", reports=(report("h11", "0.16.0", GHSA),)),
    Case(
        MALWARE,
        "its code will run in the sandbox and reach the pull request",
        reports=(report("h11", "0.16.0", MALWARE, malware=True, severity=None),),
    ),
]
every_case = pytest.mark.parametrize("case", CASES, ids=lambda case: case.name)
NO_HASH, MALWARE_CASE = (
    next(case for case in CASES if case.name == name) for name in ("no_hash", MALWARE)
)


def command(github: FakeGitHub) -> str:
    """The command the status comment offers to copy."""
    (found,) = re.findall(r"```text\n(/wonka allow.*)\n```", github.status())
    return found


def asks_for_a_change(github: FakeGitHub, identifier: int = 301) -> None:
    github.on_pull_request = []
    says_there = github.on_issue
    github.on_issue = github.on_pull_request
    says(github, identifier, "Rename it.")
    github.on_issue = says_there


def follow_up(agent_runs: FakeAgentRuns, value: int = 2) -> None:
    agent_runs.script = [writes("feature.py", f"VALUE = {value}\n"), verdict()]


def test_packages_that_pass_every_check_install_in_the_same_run(
    asking: StoredPlan,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    implements(agent_runs)

    assert work() == 0

    assert installs == [BASE, APPROVED]
    log = read_log(asking)
    (decision,) = log["decisions"]
    assert (decision["by"], decision["comment"]) == (None, None)
    assert decision["approved"] is True
    assert decision["exemptions"] == []
    assert len(decision["packages"]) == 2
    assert log["runs"][-1]["outcome"] == "published"
    assert (42, "wk-stuck") not in github.added_labels
    assert notices(github) == []
    on = decision["at"][:10]
    body = github.created[0]["body"]
    assert (
        f"- `h11` `0.16.0` in `uv.lock`: added, approved automatically on {on}, as "
        "every check passed\n" in body
    )
    assert "approved by" not in body
    assert "accepted by" not in body


@every_case
def test_one_failure_holds_the_whole_list_until_a_person_accepts_it(
    asking: StoredPlan,
    registry: FakeRegistry,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    case: Case,
) -> None:
    case.apply(registry)
    assert work() == 0
    shown = github.status()
    assert installs == []
    assert (42, "wk-stuck") in github.added_labels
    assert case.meaning in shown
    assert command(github) == f"/wonka allow {case.name}"
    says(github, 101, command(github))
    implements(agent_runs)

    assert work() == 0

    lock = BASE + locked("httpx", "0.28.1") + case.entry
    assert installs == [BASE, lock]
    assert approved(asking)
    body = github.created[0]["body"]
    assert "approved by `maintainer` on 2026-01-01" in body
    assert case.name in body
    assert "accepted by `maintainer` on 2026-01-01" in body

    asked = len(registry.asked)
    asks_for_a_change(github)
    follow_up(agent_runs)
    assert work() == 0
    assert len(registry.asked) > asked
    assert read_log(asking)["runs"][-1]["trigger"] == "pr_comments"
    assert read_log(asking)["runs"][-1]["outcome"] == "published"
    assert approved(asking)


# The name of a check and the ID of a report are matched apart.
@pytest.mark.parametrize("case", [NO_HASH, MALWARE_CASE], ids=lambda case: case.name)
@pytest.mark.parametrize("words", ["", "evil_word", "malware"])
def test_nothing_but_its_name_accepts_a_failure(
    asking: StoredPlan,
    registry: FakeRegistry,
    installs: list[str],
    github: FakeGitHub,
    case: Case,
    words: str,
) -> None:
    case.apply(registry)
    work()
    says(github, 101, f"/wonka allow {words}")

    work()

    assert outcome(asking) == ("allow", "refused")
    assert "Nothing was approved" in replied(github) or (
        "nothing was approved" in replied(github)
    )
    assert not approved(asking)
    assert installs == []


def test_nobody_without_a_trusted_role_can_accept_a_failure(
    asking: StoredPlan,
    registry: FakeRegistry,
    installs: list[str],
    github: FakeGitHub,
) -> None:
    # Whom Wonka trusts does not depend on which check failed.
    MALWARE_CASE.apply(registry)
    work()
    says(github, 101, command(github), association="NONE", author="stranger")

    work()

    assert "decisions" not in read_log(asking)
    assert installs == []


def test_malware_comes_first_and_stands_out(
    asking: StoredPlan,
    registry: FakeRegistry,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    registry.reports = [
        report("h11", "0.16.0", GHSA),
        report("httpx", "0.28.1", MALWARE, malware=True, severity=None),
    ]
    registry.facts["h11"] = {"hash_verified": None}
    work()

    shown = github.status()
    assert shown.index("> [!CAUTION]\n> **Reported as malware**") < shown.index(
        "**Packages to approve**"
    )
    assert command(github) == f"/wonka allow {MALWARE} no_hash {GHSA}"

    says(github, 101, command(github))
    implements(agent_runs)
    work()

    body = github.created[0]["body"]
    places = [
        body.index(text)
        for text in ("**Reported as malware**", "**No verified hash**", GHSA)
    ]
    assert places == sorted(places)


def test_an_unnamed_failure_still_stops_everything(
    asking: StoredPlan,
    registry: FakeRegistry,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    registry.facts = {"h11": {"hash_verified": None}, "httpx": {"has_wheel": False}}
    work()
    assert command(github) == "/wonka allow no_hash no_wheel"
    says(github, 101, "/wonka allow no_wheel")

    work()

    assert "no_hash" in replied(github)
    assert not approved(asking)
    assert installs == []
    assert "**Accepted on this issue:**\n\n- `httpx` `0.28.1`: `no_wheel`" in (
        github.status()
    )
    assert command(github) == "/wonka allow no_hash"


def test_a_name_accepts_only_the_packages_that_fail_the_check(
    asking: StoredPlan, registry: FakeRegistry, github: FakeGitHub
) -> None:
    registry.facts["h11"] = {"has_wheel": False}
    work()
    says(github, 101, "/wonka allow no_wheel")

    work()

    (decision,) = read_log(asking)["decisions"]
    assert [item["name"] for item in decision["exemptions"]] == ["h11"]


def test_what_a_person_accepted_lets_wonka_approve_the_rest_later(
    asking: StoredPlan,
    registry: FakeRegistry,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    registry.facts["h11"] = {"has_wheel": False}
    registry.reports = [report("httpx", "0.28.1", GHSA)]
    work()
    says(github, 101, "/wonka allow no_wheel")
    work()
    registry.reports = []
    implements(agent_runs)

    assert work() == 0

    assert installs == [BASE, APPROVED]
    body = github.created[0]["body"]
    assert "as every check passed or a person had accepted it" in body
    assert "`no_wheel` on `h11` `0.16.0`: accepted by `maintainer`" in body


@pytest.mark.parametrize(
    ("before", "after"),
    [("other.example", "evil.example"), ("sha256:h110.16.0", "sha256:replaced")],
)
def test_what_a_person_accepted_covers_only_the_files_they_saw(
    asking: StoredPlan,
    registry: FakeRegistry,
    installs: list[str],
    github: FakeGitHub,
    push_to_origin: Callable[..., None],
    before: str,
    after: str,
) -> None:
    entry = H11_ENTRY.replace("pypi.org", "other.example")
    registry.entries["h11"] = entry
    registry.facts["h11"] = {"from_public_registry": False}
    work()
    says(github, 101, "/wonka allow other_source")
    registry.entries["h11"] = entry.replace(before, after)
    push_to_origin("uv.lock", BASE + locked("old", "1.0"))

    work()

    assert outcome(asking) == ("allow", "done")
    assert not approved(asking)
    assert installs == []
    assert command(github) == "/wonka allow other_source"


def test_osv_not_answering_is_no_pass_and_is_tried_again(
    asking: StoredPlan,
    registry: FakeRegistry,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    registry.outage = True
    work()
    assert installs == []
    assert "Wonka asks OSV again at its next run" in github.status()

    registry.outage = False
    implements(agent_runs)
    assert work() == 0

    assert installs == [BASE, APPROVED]


def test_a_registry_that_did_not_answer_is_asked_again(
    asking: StoredPlan,
    registry: FakeRegistry,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    registry.facts["h11"] = {"released": None, "hash_verified": None}
    work()
    assert command(github) == "/wonka allow no_hash bad_date"
    registry.facts = {}
    implements(agent_runs)

    assert work() == 0

    assert len(registry.resolved) == 2
    assert installs == [BASE, APPROVED]


def test_an_old_answer_of_osv_approves_nothing_during_an_outage(
    asking: StoredPlan,
    registry: FakeRegistry,
    installs: list[str],
    github: FakeGitHub,
) -> None:
    registry.facts["h11"] = {"released": datetime.now(UTC)}
    work()
    dependency_settings("min_age_days = 0")
    registry.outage = True

    assert work() == 0

    assert not approved(asking)
    assert installs == []
    assert "approves the list itself if every check still passes" in github.status()


def published(agent_runs: FakeAgentRuns) -> None:
    implements(agent_runs)
    assert work() == 0


@pytest.mark.parametrize("malware", [False, True])
def test_a_new_report_takes_an_automatic_approval_back(
    asking: StoredPlan,
    registry: FakeRegistry,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
    malware: bool,
) -> None:
    published(agent_runs)
    before = len(installs)
    registry.reports = [report("h11", "0.16.0", GHSA, malware=malware)]
    asks_for_a_change(github)

    assert work() == 1

    assert "approved packages are now refused: h11 0.16.0" in capsys.readouterr().err
    assert len(installs) == before
    assert not approved(asking)
    assert command(github) == f"/wonka allow {GHSA}"
    assert work() == 0
    assert len(installs) == before

    says(github, 102, command(github), at=MUCH_LATER_STILL)
    follow_up(agent_runs)
    assert work() == 0
    assert "approved by `maintainer` on 2026-03-01" in github.bodies[7]


def test_accepting_a_vulnerability_does_not_accept_malware_later(
    asking: StoredPlan,
    registry: FakeRegistry,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    registry.reports = [report("h11", "0.16.0", GHSA)]
    work()
    says(github, 101, command(github))
    published(agent_runs)
    registry.reports = [report("h11", "0.16.0", GHSA, malware=True)]
    asks_for_a_change(github)

    assert work() == 1

    assert not approved(asking)
    assert "[!CAUTION]" in github.status()


def test_another_report_still_stops_an_install_after_an_exemption(
    asking: StoredPlan,
    registry: FakeRegistry,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    registry.outage = True
    work()
    says(github, 101, "/wonka allow no_osv")
    published(agent_runs)
    registry.outage = False
    registry.reports = [report("h11", "0.16.0", OTHER)]
    asks_for_a_change(github)

    assert work() == 1

    assert not approved(asking)
    assert command(github) == f"/wonka allow {OTHER}"


@pytest.mark.parametrize("answers", [True, False])
def test_an_outage_before_a_later_install_only_suspends_the_approval(
    waiting: StoredPlan,
    registry: FakeRegistry,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    answers: bool,
) -> None:
    work()
    says(github, 101, "/wonka allow")
    published(agent_runs)
    github.now = MUCH_LATER
    registry.outage = True
    asks_for_a_change(github)

    assert work() == 1

    assert command(github) == "/wonka allow no_osv"
    assert work() == 0
    if answers:
        registry.outage = False
    else:
        says(github, 102, command(github), at=MUCH_LATER_STILL)
    follow_up(agent_runs)
    assert work() == 0
    assert read_log(waiting)["runs"][-1]["outcome"] == "published"
    assert approved(waiting)
    assert len(read_log(waiting)["decisions"]) == (1 if answers else 2)


def test_a_list_that_waited_is_approved_once_the_setting_is_auto(
    waiting: StoredPlan,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    work()
    assert installs == []
    dependency_settings('new_packages = "auto"')
    implements(agent_runs)

    assert work() == 0

    assert installs == [BASE, APPROVED]
    assert "approved automatically" in github.created[0]["body"]


def test_asking_a_person_ends_an_automatic_approval_but_not_theirs(
    asking: StoredPlan,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    published(agent_runs)
    before = len(installs)
    dependency_settings('new_packages = "ask"')
    github.now = MUCH_LATER
    asks_for_a_change(github)

    assert work() == 0

    assert len(installs) == before
    assert command(github) == "/wonka allow"
    says(github, 102, "/wonka allow", at=MUCH_LATER_STILL)
    follow_up(agent_runs)
    assert work() == 0
    assert "approved by `maintainer` on 2026-03-01" in github.bodies[7]
    dependency_settings('new_packages = "auto"')
    dependency_settings('new_packages = "ask"')
    asks_for_a_change(github, 302)
    follow_up(agent_runs, 3)
    assert work() == 0
    assert approved(asking)


def test_an_automatic_approval_lets_an_agent_change_nothing_else(
    asking: StoredPlan,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # The person's approval in test_work_dependencies meets the other changes.
    lock = APPROVED.replace("pypi.org", "evil.example", 1)
    implements(agent_runs, writes("uv.lock", lock))
    work()
    before = len(installs)
    asks_for_a_change(github)
    capsys.readouterr()

    assert work() == 1

    error = capsys.readouterr().err
    assert "was not approved for the issue" in error
    assert "in uv.lock (another source)" in error
    assert len(installs) == before


def test_a_failure_that_was_not_shown_cannot_be_accepted(
    asking: StoredPlan, registry: FakeRegistry, github: FakeGitHub
) -> None:
    """A stricter setting between the list and the command widens nothing."""
    registry.facts = {
        "h11": {"released": datetime.now(UTC)},
        "httpx": {"released": datetime.now(UTC) - timedelta(days=20)},
    }
    work()
    says(github, 101, "/wonka allow too_new")
    dependency_settings("min_age_days = 30")

    work()

    assert not approved(asking)
    (decision,) = read_log(asking)["decisions"]
    assert [item["name"] for item in decision["exemptions"]] == ["h11"]


def test_no_report_id_can_be_mistaken_for_a_word() -> None:
    words = set(Check) - {Check.MALWARE, Check.VULNERABILITY}

    assert words
    assert not [word for word in words if REPORT_ID.fullmatch(word)]
