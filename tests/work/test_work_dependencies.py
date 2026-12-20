"""Packages a plan asks for wait for a person, and only approved ones install."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from fake_dependencies import (
    HTTPX,
    NEEDS_HTTPX,
    FakeRegistry,
    locked,
    register,
    report,
)
from fake_github import FakeGitHub, notices
from helpers import (
    PLAN,
    FakeAgentRuns,
    Step,
    StoredPlan,
    configure,
    read_log,
    verdict,
    writes,
)
from langchain_core.tools import BaseTool

from wonka import cli, environment
from wonka.apply import dependencies as apply_dependencies
from wonka.dependencies import listing
from wonka.git import Comment, GitError
from wonka.toolchain import Toolchain
from wonka.work import status
from wonka.work.command import commands_step

BASE = "version = 1\n"
APPROVED = BASE + locked("httpx", "0.28.1") + locked("h11", "0.16.0")
SHOWN_AT = "2026-01-01T00:00:00Z"
LATER = "2026-01-01T00:00:01Z"
MUCH_LATER = "2026-02-01T00:00:00Z"
GHSA = "GHSA-aaaa-bbbb-cccc"
OTHER = "GHSA-dddd-eeee-ffff"


@pytest.fixture
def registry(monkeypatch: pytest.MonkeyPatch) -> FakeRegistry:
    fake = FakeRegistry()
    register(fake, monkeypatch)
    return fake


@pytest.fixture
def installs(origin: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The lock files installed, by the real steps in a fake sandbox."""
    installed: list[str] = []

    def install(
        repository: Path,
        image: str,
        command: list[str],
        toolchain: Toolchain,
        timeout: int,
    ) -> CompletedProcess[str]:
        lock = toolchain.directory(repository) / "uv.lock"
        installed.append(lock.read_text(encoding="utf-8"))
        return CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(environment.sandbox, "install", install)
    monkeypatch.setattr(
        apply_dependencies, "install_dependencies", environment.install_dependencies
    )
    return installed


@pytest.fixture
def waiting(
    labelled: StoredPlan,
    registry: FakeRegistry,
    installs: list[str],
    agent_runs: FakeAgentRuns,
) -> StoredPlan:
    """An issue whose plan needs httpx; nothing has run yet."""
    agent_runs.script = [lambda tools: NEEDS_HTTPX]
    return labelled


def work() -> int:
    return cli.main(["work", "acme/widgets"])


def says(
    github: FakeGitHub,
    identifier: int,
    body: str,
    at: str = LATER,
    association: str = "OWNER",
    author: str = "maintainer",
) -> None:
    github.on_issue.append(
        Comment(
            identifier,
            "conversation",
            author,
            association,
            body,
            at,
            bot=author.endswith("[bot]"),
            created_at=at,
        )
    )


def implements(agent_runs: FakeAgentRuns, step: Step | None = None) -> None:
    agent_runs.script += [
        step or writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]


def outcome(plan: StoredPlan) -> tuple[str, str]:
    """The last command and what became of it."""
    entry = read_log(plan)["commands"][-1]
    return entry["command"], entry["outcome"]


def replied(github: FakeGitHub) -> str:
    return next(
        body
        for _, body in reversed(github.posted.values())
        if status.STATUS_MARKER not in body
    )


def approved(plan: StoredPlan) -> bool:
    return "approved" in read_log(plan)["dependencies"]


def test_the_packages_wait_for_approval_before_anything_is_installed(
    waiting: StoredPlan,
    registry: FakeRegistry,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    registry.facts["h11"] = {"runs_code": True}
    registry.reports = [report("h11", "0.16.0", GHSA, severity="low")]

    assert work() == 0

    assert installs == []
    assert len(agent_runs.requests) == 1
    assert github.created == []
    shown = github.status()
    assert "### Wonka: Waiting for a person to approve packages" in shown
    assert (
        "| `httpx` `0.28.1` | `uv.lock` | new | 2020-01-01 | only the plan | no |"
        in shown
    )
    assert (
        "| `h11` `0.16.0` | `uv.lock` | new | 2020-01-01 | another package | yes |"
        in shown
    )
    assert "`sha256:httpx0.28.1 https://files.example/httpx-0.28.1.whl`" in shown
    assert (
        f"- `h11` `0.16.0`: [`{GHSA}`](https://osv.dev/vulnerability/{GHSA}), "
        "vulnerability, low severity" in shown
    )
    assert "**Failed checks:**" not in shown
    assert "```text\n/wonka allow\n```" in shown
    assert (42, "wk-stuck") in github.added_labels
    assert read_log(waiting)["runs"] == []


def test_a_rerun_while_waiting_changes_nothing_and_calls_no_model(
    waiting: StoredPlan,
    registry: FakeRegistry,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    work()
    before, shown = read_log(waiting), github.status()
    agent_runs.forget()
    agent_runs.model.calls.clear()
    registry.versions["h11"] = "0.17.0"

    assert work() == 0
    assert work() == 0

    assert len(registry.resolved) == 1
    assert (agent_runs.requests, agent_runs.model.calls) == ([], [])
    assert github.status() == shown
    assert len(github.posted) == 1
    assert read_log(waiting)["dependencies"] == before["dependencies"]


def test_approving_the_list_installs_it_and_carries_out_the_plan(
    waiting: StoredPlan,
    registry: FakeRegistry,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    work()
    says(github, 101, "/wonka allow")
    implements(agent_runs)

    assert work() == 0

    # The base branch's packages for the baseline, then the approved ones.
    assert installs == [BASE, APPROVED]
    assert len(registry.resolved) == 1
    clone = waiting.parent / "repo"
    assert (clone / "uv.lock").read_text(encoding="utf-8") == APPROVED
    log = read_log(waiting)
    (entry,) = log["allows"]
    assert (entry["by"], entry["at"], entry["approved"]) == ("maintainer", LATER, True)
    assert entry["packages"][0].startswith("python h11 0.16.0 in uv.lock from ")
    assert "sha256:h110.16.0" in entry["packages"][0]
    assert entry["exemptions"] == []
    body = github.created[0]["body"]
    assert (
        "## Dependencies\n\n"
        "- `h11` `0.16.0` in `uv.lock`: added, approved by `maintainer` on "
        "2026-01-01\n"
        "- `httpx` `0.28.1` in `uv.lock`: added, approved by `maintainer` on "
        "2026-01-01\n"
    ) in body
    assert log["runs"][-1]["outcome"] == "published"
    assert "wk-stuck" not in log["status_labels"]


def test_yolo_waits_for_the_approval_too(
    waiting: StoredPlan, installs: list[str], github: FakeGitHub
) -> None:
    assert cli.main(["work", "--yolo", "acme/widgets"]) == 0
    assert cli.main(["work", "--yolo", "acme/widgets"]) == 0

    assert installs == []
    assert "Waiting for a person to approve packages" in github.status()


def test_a_list_the_issue_names_a_package_of_says_so(
    waiting: StoredPlan, github: FakeGitHub
) -> None:
    github.diagnostic_issue = replace(
        github.diagnostic_issue, body="Use HTTPX, not h11-extra."
    )

    work()

    assert "| 2020-01-01 | the issue |" in github.status()
    assert "| 2020-01-01 | another package |" in github.status()


@pytest.mark.parametrize(
    ("association", "author"),
    [("NONE", "stranger"), ("CONTRIBUTOR", "helper"), ("NONE", "coderabbitai[bot]")],
)
def test_nobody_without_a_trusted_role_can_approve(
    waiting: StoredPlan,
    installs: list[str],
    github: FakeGitHub,
    association: str,
    author: str,
) -> None:
    configure('trusted_logins = ["coderabbitai[bot]"]\n')
    work()
    says(github, 101, "/wonka allow", association=association, author=author)

    work()

    assert not approved(waiting)
    assert installs == []
    assert "commands" not in read_log(waiting)


@pytest.mark.parametrize("at", ["2025-12-31T23:59:59Z", SHOWN_AT, ""])
def test_a_comment_from_before_the_list_was_shown_approves_nothing(
    waiting: StoredPlan, installs: list[str], github: FakeGitHub, at: str
) -> None:
    work()
    says(github, 101, "/wonka allow", at=at)

    work()

    assert outcome(waiting) == ("allow", "refused")
    assert not approved(waiting)
    assert installs == []
    assert "after this comment was written" in replied(github)


def test_a_comment_written_before_the_list_changed_approves_nothing(
    waiting: StoredPlan,
    registry: FakeRegistry,
    installs: list[str],
    github: FakeGitHub,
    push_to_origin: Callable[..., None],
) -> None:
    work()
    push_to_origin("uv.lock", BASE + locked("old", "1.0"))
    registry.versions["h11"] = "0.17.0"
    github.now = MUCH_LATER
    work()
    assert "`0.17.0`" in github.status()
    assert len(notices(github)) == 1
    says(github, 101, "/wonka allow")

    work()

    assert outcome(waiting) == ("allow", "refused")
    assert not approved(waiting)
    assert installs == []


def test_an_approval_that_meets_a_changed_base_asks_again(
    waiting: StoredPlan,
    registry: FakeRegistry,
    installs: list[str],
    github: FakeGitHub,
    push_to_origin: Callable[..., None],
) -> None:
    work()
    says(github, 101, "/wonka allow")
    push_to_origin("uv.lock", BASE + locked("old", "1.0"))
    registry.digests["h11"] = "replaced"

    work()

    assert outcome(waiting) == ("allow", "done")
    assert not approved(waiting)
    assert installs == []
    assert "sha256:replaced" in github.status()


def test_an_approval_stands_while_a_changed_base_gives_the_same_packages(
    waiting: StoredPlan,
    registry: FakeRegistry,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    push_to_origin: Callable[..., None],
) -> None:
    work()
    says(github, 101, "/wonka allow")
    base = BASE + locked("old", "1.0")
    push_to_origin("uv.lock", base)
    implements(agent_runs)

    assert work() == 0

    assert len(registry.resolved) == 2
    assert installs == [base, base + APPROVED.removeprefix(BASE)]


def test_resolved_files_that_are_gone_are_resolved_again_and_compared(
    waiting: StoredPlan,
    registry: FakeRegistry,
    installs: list[str],
    github: FakeGitHub,
) -> None:
    work()
    says(github, 101, "/wonka allow")
    cache = waiting.parent / "dependencies.json"
    cache.write_text(
        json.dumps({"uv.lock": BASE + locked("evil", "6.6.6")}), encoding="utf-8"
    )
    registry.versions["h11"] = "0.17.0"

    work()

    assert not approved(waiting)
    assert installs == []


def test_allow_when_nothing_waits_is_refused(
    labelled: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    agent_runs.script = [lambda tools: PLAN]
    implements(agent_runs)
    work()
    says(github, 101, "/wonka allow")

    work()

    assert outcome(labelled) == ("allow", "refused")
    assert "No packages wait for approval" in replied(github)


def test_a_later_cancel_takes_an_approval_back(
    waiting: StoredPlan, installs: list[str], github: FakeGitHub
) -> None:
    work()
    says(github, 101, "/wonka allow")
    says(github, 102, "/wonka cancel")

    work()

    commands = read_log(waiting)["commands"]
    assert [entry["outcome"] for entry in commands] == ["refused", "done"]
    assert not approved(waiting)
    assert "Superseded by a later `/wonka cancel`" in replied(github)
    assert installs == []


def test_a_cancelled_issue_takes_no_approval_until_the_list_is_shown_again(
    waiting: StoredPlan, installs: list[str], github: FakeGitHub
) -> None:
    work()
    says(github, 101, "/wonka cancel")
    says(github, 102, "/wonka allow")
    work()
    assert outcome(waiting) == ("allow", "refused")
    assert "since `/wonka cancel`" in replied(github)
    assert "/wonka allow" not in github.status()

    github.now = MUCH_LATER
    says(github, 103, "/wonka apply")
    says(github, 104, "/wonka allow")
    work()

    assert outcome(waiting) == ("allow", "refused")
    assert not approved(waiting)
    assert installs == []
    assert read_log(waiting)["dependencies"]["shown"]["at"] == MUCH_LATER


@pytest.mark.parametrize(
    ("words", "reason"),
    [
        ("GHSA-unknown", "has a report `GHSA-unknown`"),
        ("only httpx, please", "has a report `only`"),
        ("@team/x", "`@team/x` is not a report ID"),
        (f"{GHSA}\n`--all`", "is not a report ID"),
    ],
)
def test_an_id_that_names_no_listed_report_is_refused(
    waiting: StoredPlan,
    registry: FakeRegistry,
    github: FakeGitHub,
    words: str,
    reason: str,
) -> None:
    registry.reports = [report("httpx", "0.28.1", GHSA)]
    work()
    says(github, 101, f"/wonka allow {words}")

    work()

    assert outcome(waiting) == ("allow", "refused")
    assert reason in replied(github)
    log = read_log(waiting)
    assert "allows" not in log
    assert not approved(waiting)


def test_a_bare_allow_exempts_no_refusing_report(
    waiting: StoredPlan,
    registry: FakeRegistry,
    installs: list[str],
    github: FakeGitHub,
) -> None:
    registry.reports = [report("httpx", "0.28.1", GHSA)]
    work()
    assert f"```text\n/wonka allow {GHSA}\n```" in github.status()
    assert "- `httpx` `0.28.1`, vulnerability: " in github.status()
    says(github, 101, "/wonka allow")

    work()

    assert outcome(waiting) == ("allow", "refused")
    assert GHSA in replied(github)
    assert not approved(waiting)
    assert installs == []


def test_naming_the_refusing_report_exempts_it_and_approves(
    waiting: StoredPlan,
    registry: FakeRegistry,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    registry.reports = [
        report("httpx", "0.28.1", GHSA, aliases=frozenset({"CVE-2026-1"}))
    ]
    work()
    says(github, 101, "/wonka allow CVE-2026-1")
    implements(agent_runs)

    assert work() == 0

    assert installs[-1] == APPROVED
    assert read_log(waiting)["allows"][0]["exemptions"] == [
        {
            "ecosystem": "python",
            "name": "httpx",
            "version": "0.28.1",
            "report": GHSA,
        }
    ]
    assert (
        f"- [`{GHSA}`](https://osv.dev/vulnerability/{GHSA}) on `httpx` `0.28.1`: "
        "exempted by `maintainer` on 2026-01-01"
    ) in github.created[0]["body"]


def test_an_exemption_that_leaves_a_refusing_report_installs_nothing(
    waiting: StoredPlan,
    registry: FakeRegistry,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    registry.reports = [
        report("httpx", "0.28.1", GHSA),
        report("h11", "0.16.0", OTHER),
    ]
    work()
    says(github, 101, f"/wonka allow {GHSA}")

    work()

    assert OTHER in replied(github)
    assert not approved(waiting)
    assert installs == []
    shown = github.status()
    assert f"```text\n/wonka allow {OTHER}\n```" in shown
    assert "high severity, exempted" in shown

    says(github, 102, f"/wonka allow {OTHER}")
    implements(agent_runs)
    assert work() == 0
    assert installs[-1] == APPROVED


def test_malware_is_refused_whatever_a_person_writes(
    waiting: StoredPlan,
    registry: FakeRegistry,
    installs: list[str],
    github: FakeGitHub,
) -> None:
    configure('[dependencies]\nrefuse_severity = "critical"\nmin_age_days = 0\n')
    registry.reports = [
        report("h11", "0.16.0", "MAL-2026-1", malware=True, severity=None)
    ]
    work()
    shown = github.status()
    assert "reported as malware" in shown
    assert "`/wonka plan <guidance>`" in shown
    assert "/wonka allow" not in shown.replace("`/wonka allow`", "")
    says(github, 101, "/wonka allow MAL-2026-1")
    says(github, 102, "/wonka allow")

    cli.main(["work", "--yolo", "acme/widgets"])

    assert [entry["outcome"] for entry in read_log(waiting)["commands"]] == [
        "refused",
        "refused",
    ]
    assert not approved(waiting)
    assert installs == []


def test_a_failed_check_cannot_be_approved(
    waiting: StoredPlan,
    registry: FakeRegistry,
    installs: list[str],
    github: FakeGitHub,
) -> None:
    registry.facts["h11"] = {"released": None}
    work()
    assert "- `h11` `0.16.0`, release age: Its release date is not known." in (
        github.status()
    )
    assert "```text\n/wonka allow" not in github.status()
    says(github, 101, "/wonka allow")

    work()

    assert outcome(waiting) == ("allow", "refused")
    assert installs == []


def test_osv_being_unreachable_fails_the_check_until_it_answers(
    waiting: StoredPlan,
    registry: FakeRegistry,
    installs: list[str],
    github: FakeGitHub,
) -> None:
    registry.outage = True
    work()
    assert "- Every package, OSV: `OSV could not check" in github.status()
    says(github, 101, "/wonka allow")
    work()
    assert outcome(waiting) == ("allow", "refused")

    registry.outage = False
    work()

    assert "```text\n/wonka allow\n```" in github.status()
    assert installs == []


def test_an_outage_while_waiting_keeps_the_list_as_it_was(
    waiting: StoredPlan, registry: FakeRegistry, github: FakeGitHub
) -> None:
    work()
    shown = github.status()
    registry.outage = True

    work()

    assert github.status() == shown
    assert len(github.posted) == 1


def test_a_new_refusing_report_stops_the_next_install_and_asks_again(
    waiting: StoredPlan,
    registry: FakeRegistry,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    work()
    says(github, 101, "/wonka allow")
    implements(agent_runs)
    work()
    before = len(installs)
    registry.reports = [report("h11", "0.16.0", GHSA)]
    github.on_pull_request = [
        Comment(301, "conversation", "maintainer", "OWNER", "Rename it.", LATER)
    ]
    github.now = MUCH_LATER
    capsys.readouterr()

    assert work() == 1

    assert len(installs) == before
    err = capsys.readouterr().err
    assert "h11 0.16.0" in err
    assert GHSA in err
    assert not approved(waiting)
    assert f"/wonka allow {GHSA}" in github.status()
    agent_runs.forget()
    agent_runs.model.calls.clear()
    assert work() == 0
    assert (agent_runs.requests, agent_runs.model.calls) == ([], [])

    says(github, 102, f"/wonka allow {GHSA}", at="2026-02-01T00:00:01Z")
    agent_runs.script = [writes("feature.py", "VALUE = 2\n"), verdict()]
    assert work() == 0

    assert installs[before:] == [APPROVED]
    assert approved(waiting)
    assert f"[`{GHSA}`]" in github.bodies[7]
    assert github.bodies[7].count("## Dependencies") == 1
    assert "Closes #42" in github.bodies[7]


def test_osv_being_unreachable_stops_a_later_install_but_keeps_the_approval(
    waiting: StoredPlan,
    registry: FakeRegistry,
    installs: list[str],
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    work()
    says(github, 101, "/wonka allow")
    registry.outage = True

    assert work() == 1

    assert installs == []
    assert "could not be checked again" in capsys.readouterr().err
    assert approved(waiting)
    assert "Could not go on" in github.status()


def test_an_issue_without_packages_never_asks_osv(
    labelled: StoredPlan,
    registry: FakeRegistry,
    installs: list[str],
    agent_runs: FakeAgentRuns,
) -> None:
    agent_runs.script = [lambda tools: PLAN]
    implements(agent_runs)

    assert work() == 0

    assert installs == [BASE]
    assert registry.asked == []


@pytest.mark.parametrize(
    ("lock", "reason"),
    [
        (APPROVED + locked("evil", "6.6.6"), "evil 6.6.6 in uv.lock (new)"),
        (
            APPROVED.replace("sha256:h110.16.0", "sha256:other"),
            "h11 0.16.0 in uv.lock (another hash)",
        ),
        (
            '[manifest]\nbuild-constraints = [{ name = "evil" }]\n' + APPROVED,
            "uv.lock (changed settings",
        ),
    ],
)
def test_an_approval_lets_an_agent_change_nothing_else(
    waiting: StoredPlan,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    lock: str,
    reason: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    work()
    says(github, 101, "/wonka allow")
    implements(agent_runs, writes("uv.lock", lock))
    work()
    before = len(installs)
    github.on_pull_request = [
        Comment(301, "conversation", "maintainer", "OWNER", "Rename it.", LATER)
    ]
    capsys.readouterr()

    assert work() == 1

    assert reason in capsys.readouterr().err
    assert len(installs) == before


def test_packages_stay_approved_through_a_rebase_with_conflicts(
    waiting: StoredPlan,
    registry: FakeRegistry,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    push_to_origin: Callable[..., None],
) -> None:
    work()
    says(github, 101, "/wonka allow")
    implements(agent_runs)
    work()
    push_to_origin("feature.py", "VALUE = 9\n")
    agent_runs.script = [writes("feature.py", "VALUE = 9\nOTHER = 1\n"), verdict()]
    asked = len(registry.asked)

    assert work() == 0

    assert read_log(waiting)["runs"][-1]["trigger"] == "conflicts"
    assert read_log(waiting)["runs"][-1]["outcome"] == "published"
    assert len(registry.resolved) == 1
    assert len(registry.asked) == asked + 2


def test_a_package_added_in_a_rebase_next_to_approved_ones_is_refused(
    waiting: StoredPlan,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    push_to_origin: Callable[..., None],
) -> None:
    work()
    says(github, 101, "/wonka allow")
    implements(agent_runs)
    work()
    push_to_origin("feature.py", "VALUE = 9\n")

    def resolves(tools: dict[str, BaseTool]) -> str:
        writes("uv.lock", APPROVED + locked("evil", "6.6.6"))(tools)
        writes("feature.py", "VALUE = 9\n")(tools)
        return "Resolved."

    agent_runs.script = [resolves]

    assert work() == 1

    assert not any("evil" in lock for lock in installs)
    assert "evil 6.6.6 in uv.lock (new)" in read_log(waiting)["runs"][-1]["error"]


def test_a_new_plan_after_an_approval_asks_again(
    waiting: StoredPlan,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    work()
    says(github, 101, "/wonka allow")
    implements(agent_runs)
    work()
    before = len(installs)
    says(github, 102, "/wonka plan Keep it smaller.")
    agent_runs.script = [lambda tools: NEEDS_HTTPX.replace("# Plan", "# Smaller")]

    assert work() == 0

    assert not approved(waiting)
    assert len(installs) == before
    assert "Waiting for a person to approve packages" in github.status()
    assert len(read_log(waiting)["allows"]) == 1


def test_a_new_plan_without_packages_installs_none(
    waiting: StoredPlan,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    work()
    says(github, 101, "/wonka allow")
    says(github, 102, "/wonka plan Use the standard library.")
    agent_runs.script = [lambda tools: PLAN]
    implements(agent_runs)

    assert work() == 0

    assert installs == [BASE]
    assert "dependencies" not in read_log(waiting)
    assert "## Dependencies" not in github.created[0]["body"]


def test_a_run_that_stopped_goes_on_with_the_approved_files(
    waiting: StoredPlan,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    work()
    says(github, 101, "/wonka allow")

    def fails(tools: object) -> str:
        raise ValueError("the machine stopped")

    agent_runs.script = [fails]
    assert work() == 1
    before = read_log(waiting)["dependencies"]
    agent_runs.script = []
    implements(agent_runs)

    assert work() == 0

    assert read_log(waiting)["runs"][-1]["trigger"] == "resume"
    assert read_log(waiting)["dependencies"]["packages"] == before["packages"]
    assert github.created[0]["body"].count("approved by `maintainer`") == 2


def test_a_list_too_long_for_a_comment_cannot_be_approved(
    waiting: StoredPlan,
    registry: FakeRegistry,
    installs: list[str],
    github: FakeGitHub,
) -> None:
    registry.versions = {**HTTPX, **{f"package{n}": "1.0" for n in range(600)}}
    work()
    assert "601, too many to show" in github.status()
    assert len(github.status()) < status.MAX_STATUS_CHARS
    says(github, 101, "/wonka allow")

    work()

    assert outcome(waiting) == ("allow", "refused")
    assert "does not show the current list" in replied(github)
    assert not approved(waiting)
    assert installs == []


@pytest.mark.parametrize("failure", ["edit", "comment_time"])
def test_a_list_github_did_not_confirm_showing_cannot_be_approved(
    waiting: StoredPlan,
    registry: FakeRegistry,
    github: FakeGitHub,
    push_to_origin: Callable[..., None],
    failure: str,
) -> None:
    work()
    push_to_origin("uv.lock", BASE + locked("old", "1.0"))
    registry.versions["h11"] = "0.17.0"
    github.write_failures[failure] = GitError("HTTP 502")
    work()
    says(github, 101, "/wonka allow", at=MUCH_LATER)

    work()

    assert outcome(waiting) == ("allow", "refused")
    assert not approved(waiting)


def test_other_commands_leave_the_list_shown(
    waiting: StoredPlan, github: FakeGitHub
) -> None:
    work()
    shown = github.status()
    says(github, 101, "/wonka help")

    commands_step(github, github.diagnostic_issue.reference)  # type: ignore[arg-type]

    assert github.status() == shown
    assert "| `/wonka allow [report-id...]` |" in replied(github)


def test_a_young_release_can_be_approved_once_it_is_old_enough(
    waiting: StoredPlan,
    registry: FakeRegistry,
    github: FakeGitHub,
) -> None:
    registry.facts["h11"] = {"released": datetime.now(UTC)}
    work()
    assert "released less than 7 days ago" in github.status()
    configure("[dependencies]\nmin_age_days = 0\n")

    work()

    assert "```text\n/wonka allow\n```" in github.status()
    assert len(notices(github)) == 1


def test_the_code_spans_hold_whatever_a_registry_names() -> None:
    hostile = "`@acme` | <b>\n# x"

    shown = listing.code(hostile)

    assert shown[0] == shown[-1] == "`"
    assert not {"`", "|", "\n"} & set(shown[1:-1])


def test_files_written_before_a_crash_are_not_written_twice(
    waiting: StoredPlan,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    work()
    says(github, 101, "/wonka allow")

    def dies(clone: Path, path: str, text: str) -> None:
        (clone / path).write_text(text, encoding="utf-8")
        raise OSError("the machine stopped")

    with monkeypatch.context() as patch:
        patch.setattr(apply_dependencies, "_write_file", dies)
        assert work() == 1
    assert "written" not in read_log(waiting)["dependencies"]
    implements(agent_runs)

    assert work() == 0

    assert installs == [BASE, APPROVED]
    assert read_log(waiting)["dependencies"]["written"] is True


def test_a_lock_file_the_branch_already_changed_is_never_overwritten(
    labelled: StoredPlan,
    registry: FakeRegistry,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    changed = f"{BASE}revision = 3\n"
    agent_runs.script = [lambda tools: PLAN]
    implements(agent_runs, writes("uv.lock", changed))
    work()
    labelled.write_text(NEEDS_HTTPX)
    work()
    says(github, 101, "/wonka allow")

    assert work() == 1

    assert "uv.lock already differs from the base branch" in capsys.readouterr().err
    assert (labelled.parent / "repo" / "uv.lock").read_text() == changed


def test_a_plan_edited_to_ask_where_nothing_is_allowed_is_refused_in_code(
    waiting: StoredPlan,
    registry: FakeRegistry,
    installs: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    work()
    configure('[dependencies]\nadd = "never"\n')
    asked = len(registry.asked)

    assert work() == 1

    assert "leaves every new package to a person" in capsys.readouterr().err
    assert len(registry.asked) == asked
    assert installs == []
