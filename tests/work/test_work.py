from __future__ import annotations

import json
import os
import subprocess
import threading
from datetime import UTC, datetime
from pathlib import Path
from subprocess import CompletedProcess
from typing import cast

import pytest
from helpers import (
    PLAN,
    PULL_REQUEST_URL,
    SMALLER_PLAN,
    FakeAgentRuns,
    FakeGitHub,
    FakePodman,
    configure,
    container,
    failed,
    fenced,
    git,
    notices,
    printed,
    publish_first,
    read_log,
    spent,
    spent_error,
    steps,
    verdict,
    writes,
)
from langchain_core.exceptions import ModelAuthenticationError
from langchain_core.tools import BaseTool

from wonka import cli, settings
from wonka.apply import work as apply_work
from wonka.git import (
    Check,
    Comment,
    GitError,
    GitHub,
    IssueReference,
    LabelledIssue,
    PullRequest,
)
from wonka.work import command as work_command
from wonka.work import credit as work_credit
from wonka.workspace import IssueWorkspace, Log, daily_tokens_spent, repository_places

ISSUE = IssueReference("acme", "widgets", 42)


@pytest.fixture(autouse=True)
def fake_github(github: FakeGitHub) -> FakeGitHub:
    """Keep every work CLI test independent of the developer's GitHub login."""
    return github


@pytest.fixture
def labelled(
    planned_issue: str,
    github: FakeGitHub,
    suite_results: list[CompletedProcess[str]],
    tmp_path: Path,
) -> Path:
    """Issue 42 carries the label; return where its plan goes.

    `work` implements a plan right away, as it did before plan approval. The
    config file ends in `[github]`, so a test adds its settings without the
    header.
    """
    configure("[github]\n")
    github.labelled = [LabelledIssue(ISSUE)]
    github.issue_labels[42] = {"wonka"}
    return tmp_path / "workspace" / "acme" / "widgets" / "42" / "plan.md"


def test_no_selection_names_both_settings(
    github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["work"]) == 1

    error = capsys.readouterr().err
    assert "[github] repositories" in error
    assert "[github] org" in error
    assert github.listed == []
    assert github.searched == []


def test_work_removes_a_leftover_container_before_it_lists_issues(
    fake_podman: FakePodman,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[toolchains.python]\nimage = "wonka-python"\n')
    fake_podman.containers = [container("abc", "acme/widgets/42")]

    assert cli.main(["work", "acme/widgets"]) == 0

    assert len(fake_podman.listings) == 1
    assert fake_podman.removed == ["abc"]
    assert "Removed leftover container abc of issue acme/widgets/42" in printed(
        capsys.readouterr().out
    )


def test_work_starts_when_podman_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def missing(arguments: list[str], **kwargs: object) -> object:
        raise FileNotFoundError(arguments[0])

    monkeypatch.setattr(subprocess, "run", missing)

    assert cli.main(["work", "acme/widgets"]) == 0


def test_explicit_repository_precedes_both_settings(github: FakeGitHub) -> None:
    configure('[github]\nrepositories = ["other/gadgets"]\norg = "acme"\n')

    assert cli.main(["work", "acme/widgets"]) == 0

    assert github.listed == [("acme/widgets", "wonka")]
    assert github.searched == []


def test_repositories_precede_the_organisation_in_their_order(
    github: FakeGitHub,
) -> None:
    configure(
        '[github]\nrepositories = ["other/gadgets", "acme/widgets"]\norg = "acme"\n'
    )

    assert cli.main(["work"]) == 0

    assert github.listed == [("other/gadgets", "wonka"), ("acme/widgets", "wonka")]
    assert github.searched == []


def test_a_malformed_repositories_entry_stops_before_any_repository_work(
    github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    configure('[github]\nrepositories = ["acme/widgets", "not-a-repository"]\n')

    with pytest.raises(SystemExit, match="2"):
        cli.main(["work"])

    error = capsys.readouterr().err
    assert "[github] repositories has 'not-a-repository'" in error
    assert github.listed == []


def test_no_issue_in_any_selected_repository_prints_one_message(
    github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    configure('[github]\nrepositories = ["acme/widgets", "other/gadgets"]\n')
    github.labelled = []

    assert cli.main(["work"]) == 0

    assert printed(capsys.readouterr().out) == ["No open issues labelled 'wonka'."]


def test_organisation_search_groups_sorts_and_keeps_blockers_lazy(
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(work_command, "_work_on", lambda github, reference: 0)
    configure('[github]\norg = "acme"\n')
    older = IssueReference("acme", "widgets", 8)
    same_time_lower = IssueReference("acme", "widgets", 2)
    github.labelled = [
        LabelledIssue(ISSUE, created_at="2026-10-15T00:00:00Z"),
        LabelledIssue(IssueReference("acme", "gadgets", 5)),
        LabelledIssue(older, created_at="2026-10-14T00:00:00Z"),
        LabelledIssue(same_time_lower, created_at="2026-10-14T00:00:00Z"),
    ]

    assert cli.main(["work"]) == 0

    assert github.searched == [("acme", "wonka")]
    assert github.listed == []
    assert github.blocking_lookups == []
    assert printed(capsys.readouterr().out) == [
        f"Issue {IssueReference('acme', 'gadgets', 5).url}",
        f"Issue {same_time_lower.url}",
        f"Issue {older.url}",
        f"Issue {ISSUE.url}",
    ]


def test_repository_listing_failure_does_not_stop_later_work(
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(work_command, "_work_on", lambda github, reference: 0)
    configure('[github]\nrepositories = ["acme/broken", "acme/widgets"]\n')
    github.listing_errors["acme/broken"] = GitError("listing failed")
    github.by_repository["acme/widgets"] = [LabelledIssue(ISSUE)]

    assert cli.main(["work"]) == 1

    output = capsys.readouterr()
    assert "listing failed" in output.err
    assert github.listed == [("acme/broken", "wonka"), ("acme/widgets", "wonka")]
    assert printed(output.out) == [f"Issue {ISSUE.url}"]


def test_organisation_search_failure_is_reported(
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\norg = "acme"\n')
    github.search_error = GitError("search failed")

    assert cli.main(["work"]) == 1

    output = capsys.readouterr()
    assert "search failed" in output.err
    assert "No open issues" not in output.out


def test_each_selected_repository_keeps_its_workspace_and_lessons(
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    configure('[github]\nrepositories = ["acme/widgets", "other/gadgets"]\n')
    github.by_repository = {
        "acme/widgets": [LabelledIssue(ISSUE)],
        "other/gadgets": [LabelledIssue(IssueReference("other", "gadgets", 9))],
    }
    seen: list[tuple[IssueReference, Path]] = []
    monkeypatch.setattr(
        work_command,
        "_work_on",
        lambda github, reference: (
            seen.append((reference, work_command.workspace_root())) or 0
        ),
    )

    assert cli.main(["work"]) == 0

    assert [reference for reference, _root in seen] == [
        ISSUE,
        IssueReference("other", "gadgets", 9),
    ]
    for owner, name, number in (("acme", "widgets", 42), ("other", "gadgets", 9)):
        slug = f"{owner}/{name}"
        workspace = work_command.IssueWorkspace.for_issue(
            tmp_path / "workspace", IssueReference(owner, name, number)
        )
        assert workspace.root == tmp_path / "workspace" / Path(slug) / str(number)
        assert workspace.lessons(slug) == (
            tmp_path / "workspace" / Path(slug) / "lessons"
        )


def test_work_plans_and_implements_a_new_issue(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    agent_runs.script = [
        lambda tools: PLAN,
        writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(["work", "acme/widgets"]) == 0

    assert github.listed == [("acme/widgets", "wonka")]
    assert github.blocking_lookups == []
    assert labelled.read_text(encoding="utf-8") == PLAN
    assert read_log(labelled)["status"] == "pr_open"
    assert printed(capsys.readouterr().out) == [
        f"Issue {ISSUE.url}",
        PULL_REQUEST_URL,
    ]


def test_a_repository_over_its_daily_budget_waits_until_the_next_day(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("[budget]\nmax_tokens_per_repository_per_day = 100\n")
    github.labelled = [LabelledIssue(ISSUE)]
    github.issue_labels[ISSUE.number] = {"wonka"}
    budget = IssueWorkspace.for_issue(tmp_path / "workspace", ISSUE).budget(
        "acme/widgets"
    )
    today = datetime.now(UTC).date().isoformat()
    budget.write_text(json.dumps({"day": today, "tokens": 100}), encoding="utf-8")

    assert cli.main(["work", "acme/widgets"]) == 0

    assert agent_runs.requests == []
    waiting = [
        line for line in printed(capsys.readouterr().out) if line.startswith("Waiting:")
    ]
    assert len(waiting) == 1
    assert "acme/widgets" in waiting[0]
    assert "max_tokens_per_repository_per_day" in waiting[0]

    budget.write_text(
        json.dumps({"day": "2000-01-01", "tokens": 100}), encoding="utf-8"
    )
    agent_runs.script = [writes("feature.py"), verdict(), lambda tools: "Clean."]

    assert cli.main(["work", "acme/widgets"]) == 0

    assert len(agent_runs.requests) == 3
    assert len(github.created) == 1


def test_serve_steps_wait_for_the_daily_budget_too(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("[budget]\nmax_tokens_per_repository_per_day = 100\n")
    budget = IssueWorkspace.for_issue(tmp_path / "workspace", ISSUE).budget(
        "acme/widgets"
    )
    budget.parent.mkdir(parents=True, exist_ok=True)
    today = datetime.now(UTC).date().isoformat()
    budget.write_text(json.dumps({"day": today, "tokens": 100}), encoding="utf-8")

    assert work_command.step(cast(GitHub, github), ISSUE) is False

    assert agent_runs.requests == []
    assert "Waiting:" in capsys.readouterr().out


def test_a_plan_that_no_apply_follows_counts_toward_the_daily_budget(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure("[budget]\nmax_tokens_per_repository_per_day = 1000000\n")
    monkeypatch.setattr(apply_work, "spent_tokens", lambda log: 42)
    agent_runs.script = [lambda tools: SPLIT_PLAN]

    cli.main(["work", "acme/widgets"])

    workspace = IssueWorkspace.for_issue(tmp_path / "workspace", ISSUE)
    assert daily_tokens_spent(workspace, "acme/widgets") == 42


def test_a_run_that_crosses_the_daily_budget_stops_at_the_round_boundary(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("[budget]\nmax_tokens_per_repository_per_day = 100\n")
    github.labelled = [LabelledIssue(ISSUE)]
    github.issue_labels[ISSUE.number] = {"wonka"}
    log_path = plan.parent / "log.json"
    log = json.loads(log_path.read_text(encoding="utf-8"))
    log["planning"][-1]["usage"] = {"input_tokens": 40, "output_tokens": 10}
    log_path.write_text(json.dumps(log), encoding="utf-8")
    budget = IssueWorkspace.for_issue(tmp_path / "workspace", ISSUE).budget(
        "acme/widgets"
    )
    today = datetime.now(UTC).date().isoformat()

    def spends_the_day(tools: dict[str, BaseTool]) -> str:
        writes("feature.py")(tools)
        # Another serve worker spends the rest of the day's budget mid-round.
        budget.write_text(json.dumps({"day": today, "tokens": 100}), encoding="utf-8")
        return "Changed files."

    agent_runs.script = [spends_the_day, verdict(met=False)]

    assert cli.main(["work", "acme/widgets"]) == 0

    # The first round finished; the check that precedes the second stopped it.
    assert len(agent_runs.requests) == 2
    assert read_log(plan)["runs"][-1]["outcome"] == "budget"
    output = printed(capsys.readouterr().out)
    assert any("daily token budget" in line for line in output)
    status = github.status()
    assert "### Wonka: Stopped: the repository reached its daily token budget" in status
    assert "**Tokens counted:** 50 for this issue" in status


def test_work_continues_a_planned_issue_without_planning_again(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cli.main(["plan", ISSUE.url])
    labelled.write_text("# Edited plan\n", encoding="utf-8")
    publish_first(labelled, agent_runs)
    capsys.readouterr()

    assert cli.main(["work", "acme/widgets"]) == 0

    assert agent_runs.requests == []
    assert labelled.read_text(encoding="utf-8") == "# Edited plan\n"
    assert f"Nothing to do. Pull request: {PULL_REQUEST_URL}" in (
        capsys.readouterr().out
    )


def test_work_skips_an_issue_whose_label_was_removed_after_listing(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    github.issue_labels[42] = set()

    assert cli.main(["work", "acme/widgets"]) == 0

    assert agent_runs.requests == []
    assert not labelled.exists()
    assert github.created == []
    assert printed(capsys.readouterr().out) == [
        f"Issue {ISSUE.url}",
        "Skipped: the issue has no 'wonka' label.",
    ]


def test_work_reports_a_failure_when_the_label_cannot_be_read(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    agent_runs.script = [
        lambda tools: PLAN,
        writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]
    assert cli.main(["work", "acme/widgets"]) == 0
    agent_runs.forget()
    capsys.readouterr()
    github.read_failures["issue"] = GitError("gh failed: HTTP 502")

    assert cli.main(["work", "acme/widgets"]) == 1

    output = capsys.readouterr()
    assert agent_runs.requests == []
    assert "gh failed: HTTP 502" in output.err
    assert "### Wonka: Could not go on" in github.status()


@pytest.mark.parametrize("state", ["merged", "closed"])
def test_work_continues_after_a_finished_pull_request(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
    state: str,
) -> None:
    cli.main(["plan", ISSUE.url])
    publish_first(labelled, agent_runs)
    agent_runs.forget()
    log_file = labelled.parent / "log.json"
    log = json.loads(log_file.read_text(encoding="utf-8"))
    if state == "merged":
        log["status"] = state
        log["issue_closed"] = True
        log_file.write_text(json.dumps(log), encoding="utf-8")
    else:
        github.pull_request_states[7] = state
    following = IssueReference("acme", "widgets", 43)
    github.labelled = [LabelledIssue(ISSUE), LabelledIssue(following)]
    github.issue_labels[43] = {"wonka"}
    github.pull_request = None
    agent_runs.script = [
        lambda tools: PLAN,
        writes("next.py"),
        verdict(),
        lambda tools: "Clean.",
    ]
    capsys.readouterr()

    assert cli.main(["work", "acme/widgets"]) == 0

    output = capsys.readouterr()
    terminal = (
        f"Pull request merged: {PULL_REQUEST_URL}. Nothing more to do."
        if state == "merged"
        else f"Pull request closed without merging: {PULL_REQUEST_URL}. Reopen it "
        "on GitHub to continue the work, or delete the issue's folder and "
        "branch to start over."
    )
    assert terminal in output.out
    assert printed(output.out)[:3] == [
        f"Issue {ISSUE.url}",
        terminal,
        f"Issue {following.url}",
    ]
    assert output.err == ""
    assert agent_runs.requests[1].startswith("Implement the plan below")
    assert read_log(labelled.parent.parent / "43" / "plan.md")["status"] == "pr_open"
    assert len(github.created) == 2
    if state == "closed":
        assert github.state_lookups == [("acme/widgets", 7)]
    else:
        assert github.state_lookups == []


def _fails_twice(
    agent_runs: FakeAgentRuns, suite_results: list[CompletedProcess[str]]
) -> None:
    """Plan once, then two runs whose tests still fail after their one round."""
    configure("[apply]\nmax_rounds = 1\n")
    suite_results += [failed("FAILED test_feature - still broken")] * 2
    agent_runs.script = [
        lambda tools: PLAN,
        writes("feature.py"),
        writes("feature.py", "VALUE = 2\n"),
    ]


def test_an_unfinished_run_is_resumed_then_published_as_a_draft(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _fails_twice(agent_runs, suite_results)

    assert cli.main(["work", "acme/widgets"]) == 1

    assert github.created == []
    assert "### Wonka: The last run did not finish" in github.status()
    assert github.added_labels == [(42, "wk-planned")]

    assert cli.main(["work", "acme/widgets"]) == 1

    # The same plan was resumed, not planned again.
    assert len(agent_runs.requests) == 3
    (created,) = github.created
    assert created["draft"] is True
    assert "**Unfinished.**" in created["body"]
    assert "still broken" in created["body"]
    log = read_log(labelled)
    assert [run["trigger"] for run in log["runs"]] == ["plan", "resume"]
    assert log["runs"][-1]["outcome"] == "stalled"
    status = github.status()
    assert "### Wonka: Stopped: the work did not finish" in status
    assert "still broken" in status
    assert (42, "wk-stuck") in github.added_labels
    # The conversation moved to the draft: the notice is there, with what failed.
    (notice,) = [
        (number, body)
        for number, body in github.posted.values()
        if "could not finish" in body
    ]
    assert notice[0] == 7
    assert "Comment here with what to change" in notice[1]
    assert "still broken" in notice[1]
    agent_runs.forget()
    capsys.readouterr()

    assert cli.main(["work", "acme/widgets"]) == 0

    assert agent_runs.requests == []
    assert (
        "The work stopped unfinished; it goes on once a person comments on "
        "https://github.com/acme/widgets/pull/7."
    ) in capsys.readouterr().out


def _interrupt(tools: object) -> str:
    raise KeyboardInterrupt


def _outage(tools: object) -> str:
    raise GitError("gh failed: gh: Bad Gateway (HTTP 502)")


def test_a_run_a_third_party_stopped_is_not_counted_as_unfinished(
    labelled: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    agent_runs.script = [
        lambda tools: PLAN,
        _outage,
        _outage,
        _outage,
        writes("feature.py"),
        verdict(),
    ]

    for _ in range(3):
        assert cli.main(["work", "acme/widgets"]) == 1
    log = read_log(labelled)
    assert [run["outcome"] for run in log["runs"]] == ["unavailable"] * 3
    assert log["status"] == "failed"
    assert "HTTP 502" in github.status()

    assert cli.main(["work", "acme/widgets"]) == 0

    assert read_log(labelled)["runs"][-1]["outcome"] == "published"
    assert github.created


def test_a_spent_balance_pauses_the_work_until_it_is_topped_up(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    agent_runs.script = [lambda tools: PLAN, spent, writes("feature.py"), verdict()]
    with pytest.raises(SystemExit):
        cli.main(["work", "acme/widgets"])
    capsys.readouterr()
    agent_runs.model.probe_outcome = spent_error()
    listed = len(github.listed)

    for _ in range(3):
        assert cli.main(["work", "acme/widgets"]) == 0
        assert "Paused: the provider account of" in capsys.readouterr().out

    log = read_log(labelled)
    assert [run["outcome"] for run in log["runs"]] == ["out_of_credit"]
    assert len(github.listed) == listed
    assert agent_runs.model.probe_requests == [work_credit._CHECK_REQUEST] * 3
    assert "Paused: the model provider is out of credit" in github.status()
    assert "wk-stuck" not in log["status_labels"]
    assert len(notices(github)) == 1
    assert "nothing here needs a comment" in notices(github)[0]

    agent_runs.model.probe_outcome = "tool_call"
    assert cli.main(["work", "acme/widgets"]) == 0

    assert [run["outcome"] for run in read_log(labelled)["runs"]] == [
        "out_of_credit",
        "published",
    ]
    assert github.created
    assert "Paused" not in github.status()
    assert not (tmp_path / "workspace" / work_credit.OUTAGE_FILE).exists()


def test_a_new_refusal_after_an_outage_starts_another(
    labelled: Path, agent_runs: FakeAgentRuns, tmp_path: Path
) -> None:
    agent_runs.script = [lambda tools: PLAN, spent, spent]
    with pytest.raises(SystemExit):
        cli.main(["work", "acme/widgets"])

    # The check finds credit, then the run is refused again.
    with pytest.raises(SystemExit):
        cli.main(["work", "acme/widgets"])
    agent_runs.model.probe_outcome = spent_error()
    assert cli.main(["work", "acme/widgets"]) == 0

    runs = read_log(labelled)["runs"]
    assert [run["outcome"] for run in runs] == ["out_of_credit"] * 2
    assert (tmp_path / "workspace" / work_credit.OUTAGE_FILE).is_file()


def test_an_unreadable_outage_record_is_replaced_by_the_next_refusal(
    labelled: Path, agent_runs: FakeAgentRuns, tmp_path: Path
) -> None:
    record = tmp_path / "workspace" / work_credit.OUTAGE_FILE
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text("not json", encoding="utf-8")
    agent_runs.script = [lambda tools: PLAN, spent]

    with pytest.raises(SystemExit):
        cli.main(["work", "acme/widgets"])

    assert json.loads(record.read_text(encoding="utf-8"))["model"] == (
        settings.model_settings()["implement"].label
    )


def test_an_outage_does_not_hold_back_a_provider_switched_in_the_config(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent_runs.script = [lambda tools: PLAN, spent, writes("feature.py"), verdict()]
    with pytest.raises(SystemExit):
        cli.main(["work", "acme/widgets"])
    agent_runs.model.probe_outcome = spent_error()

    monkeypatch.setenv("WONKA_MODEL", "deepseek-v4-pro")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    assert cli.main(["work", "acme/widgets"]) == 0

    assert agent_runs.model.probe_requests == []
    assert read_log(labelled)["runs"][-1]["outcome"] == "published"
    assert github.created


def test_a_spent_balance_stops_the_pass_before_the_next_issue(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    later = IssueReference("acme", "widgets", 43)
    github.labelled = [*github.labelled, LabelledIssue(later)]
    agent_runs.script = [lambda tools: PLAN, spent]

    with pytest.raises(SystemExit):
        cli.main(["work", "acme/widgets"])

    assert read_log(labelled)["runs"][-1]["outcome"] == "out_of_credit"
    assert "issues/43" not in capsys.readouterr().out


def test_a_refused_run_a_person_started_is_tried_again_without_them() -> None:
    runs = [{"outcome": "stalled"}, {"outcome": "out_of_credit"}]
    log = {"runs": runs, "plan_sha256": work_command.plan_hash(PLAN)}

    assert not work_command._gave_up(cast(Log, log), PLAN)
    assert work_command._gave_up(cast(Log, {**log, "runs": runs[:1]}), PLAN)


def test_a_lasting_failure_still_counts_as_unfinished(
    labelled: Path, agent_runs: FakeAgentRuns
) -> None:
    def refused(tools: object) -> str:
        raise GitError("gh failed: gh: Bad credentials (HTTP 401)")

    agent_runs.script = [lambda tools: PLAN, refused, refused, _outage]

    for _ in range(3):
        cli.main(["work", "acme/widgets"])

    assert [run["outcome"] for run in read_log(labelled)["runs"]] == ["error"] * 2


def test_too_many_runs_a_third_party_stopped_wait_for_a_person(
    labelled: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    agent_runs.script = [lambda tools: PLAN, *[_outage] * 9]

    for _ in range(7):
        cli.main(["work", "acme/widgets"])

    assert [run["outcome"] for run in read_log(labelled)["runs"]] == ["unavailable"] * 5
    assert "HTTP 502" in github.status()


def test_an_interrupted_run_is_not_counted_as_unfinished(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
    github: FakeGitHub,
) -> None:
    configure("[apply]\nmax_rounds = 1\n")
    suite_results.append(failed("FAILED test_feature - still broken"))
    agent_runs.script = [lambda tools: PLAN, _interrupt, writes("feature.py")]

    with pytest.raises(SystemExit) as stopped:
        cli.main(["work", "acme/widgets"])
    assert stopped.value.code == 130
    assert read_log(labelled)["runs"][0]["outcome"] == "interrupted"

    assert cli.main(["work", "acme/widgets"]) == 1

    log = read_log(labelled)
    assert [run["trigger"] for run in log["runs"]] == ["plan", "plan"]
    assert github.created == []
    status = github.status()
    assert "### Wonka: The last run did not finish" in status
    assert "KeyboardInterrupt" not in status
    assert not [
        body for _, body in github.posted.values() if "could not finish" in body
    ]


def _person(identifier: int, body: str, *, bot: bool = False) -> Comment:
    author = "rabbit[bot]" if bot else "maintainer"
    return Comment(identifier, "conversation", author, "OWNER", body, "t", bot=bot)


def test_a_person_s_comment_on_the_draft_resumes_the_stopped_work(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
    github: FakeGitHub,
) -> None:
    _fails_twice(agent_runs, suite_results)
    cli.main(["work", "acme/widgets"])
    cli.main(["work", "acme/widgets"])
    agent_runs.forget()
    github.on_pull_request = [_person(201, "Looks good, carry on.", bot=True)]
    github.check_runs = [Check(1, "lint", "completed", "failure", "")]
    github.checks_ran_on(read_log(labelled)["head_commit"])

    assert cli.main(["work", "acme/widgets"]) == 0

    # Neither a bot nor a failed check resumes it.
    assert agent_runs.requests == []
    github.on_pull_request.append(_person(202, "Rename it to `answer`."))
    agent_runs.script = [
        writes("feature.py", "answer = 1\n"),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(["work", "acme/widgets"]) == 0

    log = read_log(labelled)
    assert log["runs"][-1]["trigger"] == "pr_comments"
    assert log["runs"][-1]["outcome"] == "published"
    assert "Rename it to `answer`." in agent_runs.requests[0]


def test_planning_again_starts_a_new_pull_request_and_closes_the_old_one(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
    github: FakeGitHub,
    origin: Path,
) -> None:
    _fails_twice(agent_runs, suite_results)
    cli.main(["work", "acme/widgets"])
    cli.main(["work", "acme/widgets"])
    old_branch = read_log(labelled)["branch"]
    github.on_issue = [_person(101, "/wonka plan Smaller.")]
    agent_runs.forget()
    agent_runs.script = [
        lambda tools: SMALLER_PLAN,
        writes("small.py"),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(["work", "acme/widgets"]) == 0

    planning = agent_runs.requests[0]
    assert fenced(planning, "plan") == PLAN
    assert "still broken" in fenced(planning, "failure")
    log = read_log(labelled)
    assert log["branch"] == f"{old_branch}-2"
    assert log["pull_request"]["number"] == 8
    assert github.created[-1]["branch"] == f"{old_branch}-2"
    assert github.closed == [7]
    assert any(
        number == 7 and "Superseded by https://github.com/acme/widgets/pull/8" in body
        for number, body in github.posted.values()
    )
    assert "superseded_work" not in log
    # The new branch starts from the base branch, without the old work.
    files = git(origin, "ls-tree", "--name-only", f"{old_branch}-2").splitlines()
    assert "small.py" in files
    assert "feature.py" not in files


def _publishes(agent_runs: FakeAgentRuns) -> None:
    """Plan once, and implement the plan in one clean round."""
    agent_runs.script = [
        lambda tools: PLAN,
        writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]


def _plans_again(
    github: FakeGitHub, agent_runs: FakeAgentRuns, identifier: int, plan: str
) -> None:
    """Have a person comment `/wonka plan` on the issue, which plans `plan`."""
    github.on_issue.append(_person(identifier, "/wonka plan Drop what is live."))
    agent_runs.forget()
    agent_runs.script = [lambda tools: plan]


@pytest.mark.parametrize("plan", ["person_only", "already_done"])
def test_a_new_plan_with_nothing_to_code_goes_on_with_the_open_pull_request(
    labelled: Path, agent_runs: FakeAgentRuns, github: FakeGitHub, plan: str
) -> None:
    _publishes(agent_runs)
    cli.main(["work", "acme/widgets"])
    new_plan = PERSON_ONLY_PLAN if plan == "person_only" else ALREADY_DONE_PLAN
    _plans_again(github, agent_runs, 101, new_plan)

    assert cli.main(["work", "acme/widgets"]) == 0

    log = read_log(labelled)
    assert log["pull_request"]["number"] == 7
    assert log["status"] == "pr_open"
    assert "superseded_work" not in log
    assert [run["outcome"] for run in log["runs"]] == ["published"]
    assert github.closed == []
    assert github.closed_issue_numbers == []
    assert len(github.created) == 1

    github.on_pull_request = [_person(201, "Rename it to `answer`.")]
    agent_runs.script = [
        writes("feature.py", "answer = 1\n"),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(["work", "acme/widgets"]) == 0

    log = read_log(labelled)
    assert log["runs"][-1]["trigger"] == "pr_comments"
    assert log["runs"][-1]["outcome"] == "published"
    assert github.closed_issue_numbers == []
    assert len(github.created) == 1


@pytest.mark.parametrize("plan", ["refused", "split"])
def test_a_refused_or_split_new_plan_keeps_the_open_pull_request(
    labelled: Path, agent_runs: FakeAgentRuns, github: FakeGitHub, plan: str
) -> None:
    _publishes(agent_runs)
    cli.main(["work", "acme/widgets"])
    new_plan = "## Refused\nOut of scope.\n" if plan == "refused" else SPLIT_PLAN
    _plans_again(github, agent_runs, 101, new_plan)

    assert cli.main(["work", "acme/widgets"]) == 0

    log = read_log(labelled)
    assert log["pull_request"]["number"] == 7
    assert log["status"] == "pr_open"
    assert github.closed == []
    assert f"**Pull request:** {PULL_REQUEST_URL}" in github.status()
    github.on_pull_request = [_person(201, "/wonka help")]

    assert cli.main(["work", "acme/widgets"]) == 0

    log = read_log(labelled)
    assert [entry["id"] for entry in log["commands"]] == [101, 201]
    assert len(log["runs"]) == 1
    assert any(
        number == 7 and "| `/wonka help` |" in body
        for number, body in github.posted.values()
    )
    assert github.closed == []


def _replaced_by_unfinished_work(
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
    github: FakeGitHub,
) -> None:
    """Publish a pull request, then plan it afresh with work that fails once,
    so the new plan has no pull request of its own yet."""
    _publishes(agent_runs)
    cli.main(["work", "acme/widgets"])
    configure("[apply]\nmax_rounds = 1\n")
    suite_results.append(failed("FAILED test_feature - still broken"))
    _plans_again(github, agent_runs, 101, SMALLER_PLAN)
    agent_runs.script.append(writes("small.py"))
    cli.main(["work", "acme/widgets"])


def test_a_new_plan_with_nothing_to_code_takes_back_the_superseded_pull_request(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
    github: FakeGitHub,
) -> None:
    _replaced_by_unfinished_work(agent_runs, suite_results, github)
    branch = read_log(labelled)["superseded_work"]["branch"]
    _plans_again(github, agent_runs, 102, ALREADY_DONE_PLAN)

    assert cli.main(["work", "acme/widgets"]) == 0

    log = read_log(labelled)
    assert log["pull_request"]["number"] == 7
    assert log["branch"] == branch
    assert log["status"] == "pr_open"
    assert "superseded_work" not in log
    assert github.closed == []
    assert github.closed_issue_numbers == []


def test_work_moves_on_when_one_issue_fails(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    busy = IssueReference("acme", "widgets", 41)
    github.labelled = [LabelledIssue(busy), LabelledIssue(ISSUE)]
    folder = tmp_path / "workspace" / "acme" / "widgets" / "41"
    folder.mkdir(parents=True)
    agent_runs.script = [
        lambda tools: PLAN,
        writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]

    with IssueWorkspace(folder).lock():
        assert cli.main(["work", "acme/widgets"]) == 1

    output = capsys.readouterr()
    assert "Another wonka process" in output.err
    assert printed(output.out) == [
        f"Issue {busy.url}",
        f"Issue {ISSUE.url}",
        PULL_REQUEST_URL,
    ]


def test_work_leaves_an_issue_a_serve_step_holds(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    served = IssueReference("acme", "widgets", 41)
    github.labelled = [LabelledIssue(served), LabelledIssue(ISSUE)]
    folder = tmp_path / "workspace" / "acme" / "widgets" / "41"
    folder.mkdir(parents=True)
    agent_runs.script = [
        lambda tools: PLAN,
        writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]

    with IssueWorkspace(folder).lock():
        assert cli.main(["work", "acme/widgets", "--workers", "2"]) == 1

    output = capsys.readouterr()
    assert "Another wonka process" in output.err
    assert f"acme/widgets#42: Issue {ISSUE.url}" in printed(output.out)
    assert read_log(labelled)["status"] == "pr_open"
    assert not (folder / "plan.md").exists()


WAITING = (
    "Waiting: 1 of Wonka's pull requests are open in acme/widgets, as many as "
    "[github] max_open_pull_requests allows."
)


def test_work_starts_no_issue_while_the_open_pull_requests_are_at_the_limit(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("max_open_pull_requests = 1\n")
    github.open_pull_requests = [
        PullRequest(5, "https://github.com/acme/widgets/pull/5", branch="other"),
        PullRequest(6, "https://github.com/acme/widgets/pull/6", branch="wonka/9-x"),
    ]

    assert cli.main(["work", "acme/widgets"]) == 0

    assert agent_runs.requests == []
    assert not labelled.exists()
    assert printed(capsys.readouterr().out) == [f"Issue {ISSUE.url}", WAITING]


def test_yolo_needs_drafts_until_green(
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\ndraft = "always"\n')

    def unexpected(*args: object) -> None:
        raise AssertionError("work built a GitHub client")

    monkeypatch.setattr(work_command, "GitHub", unexpected)

    assert cli.main(["work", "acme/widgets", "--yolo"]) == 1

    assert 'draft = "until-green"' in capsys.readouterr().err
    assert github.listed == []


def test_yolo_starts_issues_past_the_open_pull_request_limit(
    labelled: Path,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("max_open_pull_requests = 1\n")
    github.open_pull_requests = [
        PullRequest(6, "https://github.com/acme/widgets/pull/6", branch="wonka/9-x"),
    ]
    merging: list[str] = []

    def work_on(github: object, reference: IssueReference) -> int:
        merging.append(settings.auto_merge())
        return 0

    monkeypatch.setattr(work_command, "_work_on", work_on)

    assert cli.main(["work", "acme/widgets", "--yolo"]) == 0

    assert merging == ["yolo"]
    assert WAITING not in capsys.readouterr().out
    assert settings.auto_merge() == "never"


@pytest.mark.parametrize(("arguments", "workers"), [([], 3), (["--workers", "2"], 2)])
def test_yolo_takes_one_issue_per_cpu_unless_workers_is_given(
    arguments: list[str],
    workers: int,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    github.labelled = [LabelledIssue(ISSUE)]
    taken: list[int] = []
    set_workers = work_command.podman.set_workers

    def recording(count: int) -> object:
        taken.append(count)
        return set_workers(count)

    monkeypatch.setattr(work_command.os, "cpu_count", lambda: 3)
    monkeypatch.setattr(work_command.podman, "set_workers", recording)
    monkeypatch.setattr(work_command, "_work_on", lambda github, reference: 0)
    monkeypatch.setattr(work_command.sandbox, "remove_leftover_containers", lambda: 0)

    assert cli.main(["work", "acme/widgets", "--yolo", *arguments]) == 0

    assert taken == [workers]


def test_work_goes_on_with_an_issue_whose_pull_request_is_open_at_the_limit(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cli.main(["plan", ISSUE.url])
    publish_first(labelled, agent_runs)
    configure("max_open_pull_requests = 1\n")
    github.open_pull_requests = [
        PullRequest(7, PULL_REQUEST_URL, branch="wonka/42-add-a-feature")
    ]
    capsys.readouterr()

    assert cli.main(["work", "acme/widgets"]) == 0

    assert f"Nothing to do. Pull request: {PULL_REQUEST_URL}" in (
        capsys.readouterr().out
    )


def test_the_limit_counts_each_repositorys_own_pull_requests(
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure(
        '[github]\nrepositories = ["acme/widgets", "other/gadgets"]\n'
        "max_open_pull_requests = 1\n"
    )
    gadget = IssueReference("other", "gadgets", 9)
    github.issue_labels = {ISSUE.number: {"wonka"}, gadget.number: {"wonka"}}
    github.by_repository = {
        "acme/widgets": [LabelledIssue(ISSUE)],
        "other/gadgets": [LabelledIssue(gadget)],
    }
    github.pull_requests_by_repository = {
        "acme/widgets": [
            PullRequest(6, "https://github.com/acme/widgets/pull/6", branch="wonka/9-x")
        ],
        "other/gadgets": [],
    }
    worked: list[IssueReference] = []
    monkeypatch.setattr(
        work_command,
        "_work_on",
        lambda github, reference: worked.append(reference) or 0,
    )

    assert cli.main(["work"]) == 0

    assert worked == [gadget]
    assert printed(capsys.readouterr().out) == [
        f"Issue {ISSUE.url}",
        WAITING,
        f"Issue {gadget.url}",
    ]


def test_a_pull_request_opened_by_work_counts_toward_the_limit(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("max_open_pull_requests = 1\n")
    later = IssueReference("acme", "widgets", 43)
    github.labelled = [LabelledIssue(ISSUE), LabelledIssue(later)]
    github.issue_labels[43] = {"wonka"}
    agent_runs.script = [
        lambda tools: PLAN,
        writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(["work", "acme/widgets"]) == 0

    assert printed(capsys.readouterr().out) == [
        f"Issue {ISSUE.url}",
        PULL_REQUEST_URL,
        f"Issue {later.url}",
        WAITING,
    ]


def test_work_without_labelled_issues_does_nothing(
    github: FakeGitHub,
    agent_runs: FakeAgentRuns,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\nlabel = "ready"\n')

    assert cli.main(["work", "acme/widgets"]) == 0

    assert github.listed == [("acme/widgets", "ready")]
    assert agent_runs.requests == []
    assert "No open issues labelled 'ready' in acme/widgets." in (
        capsys.readouterr().out
    )


@pytest.mark.parametrize("repository", ["acme", "acme/widgets/issues", "../widgets"])
def test_work_rejects_what_is_not_a_repository(
    repository: str, github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit, match="2"):
        cli.main(["work", repository])

    assert "Expected <owner>/<repository>" in capsys.readouterr().err
    assert github.listed == []


def test_work_skips_a_refused_issue_until_it_is_planned_again(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    agent_runs.script = [lambda tools: "## Refused\nIt asks to delete every file."]
    refused = (
        "The issue was refused: It asks to delete every file. Comment "
        "`/wonka plan <guidance>` to plan it again."
    )

    assert cli.main(["work", "acme/widgets"]) == 0
    assert cli.main(["work", "acme/widgets"]) == 0

    assert len(agent_runs.requests) == 1
    assert printed(capsys.readouterr().out) == [
        f"Issue {ISSUE.url}",
        refused,
        f"Issue {ISSUE.url}",
        refused,
    ]
    assert github.created == []


SPLIT = (
    "## Split\n\n### Add the parser\nRepository: acme/widgets\nScope: Parse it.\n"
    "Acceptance criteria:\n- It parses.\nAgreements: None\n\n"
    "### Add the command\nRepository: acme/widgets\nScope: Print it.\n"
    "Acceptance criteria:\n- It prints.\nAgreements: None\nAfter: Add the parser\n"
)
SPLIT_PLAN = f"# Plan\n\nOne change.\n\n{SPLIT}"


def test_work_does_not_implement_a_split_plan(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    agent_runs.script = [lambda tools: SPLIT_PLAN]

    assert cli.main(["work", "acme/widgets"]) == 0

    assert len(agent_runs.requests) == 1
    assert github.created == []
    assert read_log(labelled)["runs"] == []
    status = github.status()
    assert "### Wonka: Split into several pull requests" in status
    assert "### Add the parser" in status
    assert "After: Add the parser" in status
    (notice,) = notices(github)
    assert "splits this issue into several pull requests" in notice
    assert "### Add the parser" in notice
    assert "### Add the command" in notice


PERSON_ONLY_PLAN = (
    "## Summary\nAdd the packages.\n\n## For a person\n- Run `uv add httpx`.\n"
)


def test_work_does_not_implement_a_plan_that_leaves_everything_to_a_person(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    agent_runs.script = [lambda tools: PERSON_ONLY_PLAN]

    assert cli.main(["work", "acme/widgets"]) == 0
    assert cli.main(["work", "acme/widgets"]) == 0

    assert len(agent_runs.requests) == 1
    assert labelled.read_text(encoding="utf-8") == PERSON_ONLY_PLAN
    assert github.created == []
    assert read_log(labelled)["runs"] == []
    status = github.status()
    assert "### Wonka: Only a person can do this" in status
    assert "- Run `uv add httpx`." in status
    (notice,) = notices(github)
    assert "Only a person can do this issue" in notice
    assert "- Run `uv add httpx`." in notice


ALREADY_DONE_PLAN = "## Already done\n- `merge.py` dedupes predictions.\n"


def test_work_closes_an_issue_its_plan_finds_already_done(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    agent_runs.script = [lambda tools: ALREADY_DONE_PLAN]

    assert cli.main(["work", "acme/widgets"]) == 0

    assert github.closed_issue_numbers == [42]
    assert github.created == []
    assert read_log(labelled)["runs"] == []
    status = github.status()
    assert "### Wonka: Already done" in status
    assert "- `merge.py` dedupes predictions." in status
    assert notices(github) == []


def test_an_already_done_issue_a_person_reopens_stays_open(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    agent_runs.script = [lambda tools: ALREADY_DONE_PLAN]
    assert cli.main(["work", "acme/widgets"]) == 0
    github.labelled.extend(github.closed_labelled)

    assert cli.main(["work", "acme/widgets"]) == 0

    assert github.closed_issue_numbers == [42]
    assert len(agent_runs.requests) == 1


def test_editing_the_section_out_of_a_split_plan_lets_work_go_on(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    agent_runs.script = [lambda tools: SPLIT_PLAN]
    assert cli.main(["work", "acme/widgets"]) == 0
    labelled.write_text(SPLIT_PLAN.replace(SPLIT, ""), encoding="utf-8")
    agent_runs.forget()
    agent_runs.script = [writes("feature.py"), verdict(), lambda tools: "Clean."]

    assert cli.main(["work", "acme/widgets"]) == 0

    assert len(github.created) == 1
    assert read_log(labelled)["status"] == "pr_open"


def test_planning_again_replaces_a_split_plan(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    agent_runs.script = [lambda tools: SPLIT_PLAN]
    assert cli.main(["work", "acme/widgets"]) == 0
    github.on_issue = [_person(101, "/wonka plan Keep it to one pull request.")]
    agent_runs.forget()
    agent_runs.script = [
        lambda tools: SMALLER_PLAN,
        writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(["work", "acme/widgets"]) == 0

    assert len(github.created) == 1
    assert "## Split" not in labelled.read_text(encoding="utf-8")


def test_work_skips_an_issue_with_an_open_blocker(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    blocker = IssueReference("acme", "widgets", 41)
    github.labelled = [LabelledIssue(ISSUE, 1)]
    github.blocking_issues[ISSUE.number] = [blocker]

    assert cli.main(["work", "acme/widgets"]) == 0

    output = capsys.readouterr().out
    assert "blocked" in output
    assert "#41" in output
    assert agent_runs.created == []
    assert not labelled.exists()
    assert github.created == []
    assert github.replies == []
    assert github.checked_commits == []
    assert github.blocking_lookups == [ISSUE]


def test_work_proceeds_when_all_blockers_are_closed(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    github.labelled = [LabelledIssue(ISSUE, 2)]
    agent_runs.script = [
        lambda tools: PLAN,
        writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(["work", "acme/widgets"]) == 0

    assert github.blocking_lookups == [ISSUE]
    assert "blocked" not in capsys.readouterr().out
    assert read_log(labelled)["status"] == "pr_open"


def test_work_prints_a_cross_repository_blocker_url(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    blocker = IssueReference("other", "gadgets", 8)
    github.labelled = [LabelledIssue(ISSUE, 1)]
    github.blocking_issues[ISSUE.number] = [blocker]

    assert cli.main(["work", "acme/widgets"]) == 0

    assert f"Issue is blocked by: {blocker.url}" in capsys.readouterr().out
    assert agent_runs.created == []


def test_work_continues_after_a_blocker_read_failure(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    blocked = IssueReference("acme", "widgets", 41)
    github.labelled = [LabelledIssue(blocked, 1), LabelledIssue(ISSUE)]
    github.blocking_error = GitError("Could not read blockers")
    agent_runs.script = [
        lambda tools: PLAN,
        writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(["work", "acme/widgets"]) == 1

    output = capsys.readouterr()
    assert "Could not read blockers" in output.err
    assert read_log(labelled)["status"] == "pr_open"
    assert github.blocking_lookups == [blocked]


def test_work_debug_logs_open_blockers_including_an_empty_result(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    blocked = IssueReference("acme", "widgets", 41)
    blocker = IssueReference("acme", "widgets", 40)
    github.labelled = [LabelledIssue(blocked, 1), LabelledIssue(ISSUE, 1)]
    github.blocking_issues[blocked.number] = [blocker]
    agent_runs.script = [
        lambda tools: PLAN,
        writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(["work", "acme/widgets", "--debug"]) == 0

    logged = steps(capsys.readouterr().out)
    assert f"issue #41: open blockers: ['{blocker.url}']" in logged
    assert "issue #42: open blockers: []" in logged


class Overlaps:
    """Takes steps that each wait a moment, and counts how many ran at once."""

    def __init__(self, hold: float = 0.2) -> None:
        self.hold = hold
        self.lock = threading.Lock()
        self.running: list[IssueReference] = []
        self.most = 0
        self.taken: list[IssueReference] = []
        self.overlapped: list[IssueReference] = []

    def __call__(self, github: FakeGitHub, reference: IssueReference) -> int:
        with self.lock:
            if reference in self.running:
                self.overlapped.append(reference)
            self.running.append(reference)
            self.taken.append(reference)
            self.most = max(self.most, len(self.running))
        threading.Event().wait(self.hold)
        with self.lock:
            self.running.remove(reference)
        return 0


def test_work_acts_on_issues_in_parallel(
    github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    later = IssueReference("acme", "widgets", 43)
    github.labelled = [LabelledIssue(ISSUE), LabelledIssue(later)]
    overlaps = Overlaps()
    monkeypatch.setattr(work_command, "_work_on", overlaps)

    assert cli.main(["work", "acme/widgets", "--workers", "2"]) == 0

    assert overlaps.most == 2
    assert overlaps.overlapped == []
    assert sorted(overlaps.taken, key=lambda reference: reference.number) == [
        ISSUE,
        later,
    ]


def test_work_defaults_to_one_issue_at_a_time(
    github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    later = IssueReference("acme", "widgets", 43)
    github.labelled = [LabelledIssue(ISSUE), LabelledIssue(later)]
    overlaps = Overlaps(hold=0.05)
    monkeypatch.setattr(work_command, "_work_on", overlaps)

    assert cli.main(["work", "acme/widgets"]) == 0

    assert overlaps.most == 1
    assert overlaps.taken == [ISSUE, later]


def _held(slug: str = "acme/widgets") -> list[str]:
    """The issue URLs of the places held under the limit of `slug`."""
    with repository_places(settings.workspace_root(), slug) as places:
        return places.held()


def test_an_issue_without_the_label_holds_no_place_under_the_limit(
    labelled: Path, github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure("max_open_pull_requests = 1\n")
    later = IssueReference("acme", "widgets", 43)
    github.issue_labels[43] = set()
    in_review = work_command._InReview(cast(GitHub, github), 1)
    held: list[list[str]] = []

    def work_on(github: object, reference: object) -> int:
        held.append(_held())
        return 0

    monkeypatch.setattr(work_command, "_work_on", work_on)

    assert not work_command._take(cast(GitHub, github), LabelledIssue(later), in_review)

    assert held == [[]]


@pytest.mark.parametrize("first", [42, 43])
def test_work_reserves_the_pull_request_limit(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    first: int,
) -> None:
    configure("max_open_pull_requests = 1\n")
    later = IssueReference("acme", "widgets", 43)
    github.labelled = [LabelledIssue(ISSUE), LabelledIssue(later)]
    github.issue_labels[43] = {"wonka"}
    agent_runs.script = [
        lambda tools: PLAN,
        writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]
    reserved = threading.Event()
    refused = threading.Event()
    take_place = work_command._InReview.take_place
    work_on = work_command._work_on

    def in_order(
        in_review: work_command._InReview, reference: IssueReference
    ) -> object:
        """Let `first` reserve the place before the other issue asks for it."""
        if reference.number != first:
            assert reserved.wait(10)
        place = take_place(in_review, reference)
        (reserved if reference.number == first else refused).set()
        return place

    def after_the_refusal(github_: GitHub, reference: IssueReference) -> int:
        """Hold the place until the other issue has been told to wait."""
        assert refused.wait(10)
        return work_on(github_, reference)

    monkeypatch.setattr(work_command._InReview, "take_place", in_order)
    monkeypatch.setattr(work_command, "_work_on", after_the_refusal)

    assert cli.main(["work", "acme/widgets", "--workers", "2"]) == 0

    assert len(github.created) == 1
    plans = [labelled, labelled.parent.parent / "43" / "plan.md"]
    assert sum(plan.is_file() for plan in plans) == 1
    assert any("Waiting:" in line for line in printed(capsys.readouterr().out))


def test_separate_steps_share_the_pull_request_limit(github: FakeGitHub) -> None:
    """Each serve step, and each process, builds its own `_InReview`."""
    github.open_pull_requests = [
        PullRequest(6, "https://github.com/acme/widgets/pull/6", branch="wonka/9-x"),
    ]
    later = IssueReference("acme", "widgets", 43)

    first = work_command._InReview(cast(GitHub, github), 2).take_place(ISSUE)
    second = work_command._InReview(cast(GitHub, github), 2).take_place(later)

    assert first.outcome == "reserved"
    assert second.outcome == "wait"
    assert second.open_pull_requests == 1


def test_a_pull_request_opened_elsewhere_after_its_place_was_given_back_counts(
    github: FakeGitHub,
) -> None:
    later = IssueReference("acme", "widgets", 43)
    place = work_command._InReview(cast(GitHub, github), 1).take_place(ISSUE)
    github.open_pull_requests = [
        PullRequest(7, PULL_REQUEST_URL, branch="wonka/42-add-a-feature"),
    ]
    assert place.reservation is not None
    place.reservation.release()

    assert (
        work_command._InReview(cast(GitHub, github), 1).take_place(later).outcome
        == "wait"
    )


def test_a_step_gives_back_its_place_once_the_work_ends(
    github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure("[github]\nmax_open_pull_requests = 1\n")
    github.issue_labels[ISSUE.number] = {"wonka"}
    held: list[list[str]] = []

    def work_on(github: object, reference: object) -> int:
        held.append(_held())
        return 0

    monkeypatch.setattr(work_command, "_work_on", work_on)

    assert not work_command.step(cast(GitHub, github), ISSUE)

    assert held == [[ISSUE.url]]
    assert _held() == []
    later = IssueReference("acme", "widgets", 43)
    assert (
        work_command._InReview(cast(GitHub, github), 1).take_place(later).outcome
        == "reserved"
    )


def test_a_place_whose_holder_died_does_not_count(github: FakeGitHub) -> None:
    place = work_command._InReview(cast(GitHub, github), 1).take_place(ISSUE)
    assert place.reservation is not None
    # The kernel releases a dead holder's lock and leaves its file behind.
    os.close(place.reservation.descriptor)

    later = IssueReference("acme", "widgets", 43)
    taken = work_command._InReview(cast(GitHub, github), 1).take_place(later)

    assert taken.outcome == "reserved"
    assert _held() == [later.url]


def test_yolo_reserves_places_past_the_limit(github: FakeGitHub) -> None:
    in_review = work_command._InReview(cast(GitHub, github), None)
    later = IssueReference("acme", "widgets", 43)

    assert in_review.take_place(ISSUE).outcome == "reserved"
    assert in_review.take_place(later).outcome == "reserved"


def test_a_failed_issue_does_not_stop_the_others(
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    later = IssueReference("acme", "widgets", 43)
    github.labelled = [LabelledIssue(ISSUE), LabelledIssue(later)]
    taken: list[IssueReference] = []

    def work_on(github: FakeGitHub, reference: IssueReference) -> int:
        taken.append(reference)
        if reference == ISSUE:
            raise GitError("gh failed: HTTP 404")
        return 0

    monkeypatch.setattr(work_command, "_work_on", work_on)

    assert cli.main(["work", "acme/widgets", "--workers", "2"]) == 1

    assert sorted(taken, key=lambda reference: reference.number) == [ISSUE, later]
    assert "HTTP 404" in capsys.readouterr().err


def test_a_fatal_failure_stops_further_issues(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    later = IssueReference("acme", "widgets", 43)
    github.labelled = [LabelledIssue(ISSUE), LabelledIssue(later)]
    agent_runs.error = ModelAuthenticationError("bad key")

    with pytest.raises(SystemExit) as stopped:
        cli.main(["work", "acme/widgets", "--workers", "1"])

    assert stopped.value.code == 2
    output = capsys.readouterr()
    assert "rejected the API key" in output.err
    assert printed(output.out) == [f"Issue {ISSUE.url}"]


@pytest.mark.parametrize("workers", ["0", "x"])
def test_workers_rejects_a_non_positive_integer(
    workers: str,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def unexpected(*args: object) -> None:
        raise AssertionError("work built a GitHub client")

    monkeypatch.setattr(work_command, "GitHub", unexpected)

    with pytest.raises(SystemExit, match="2"):
        cli.main(["work", "--workers", workers])

    assert "--workers" in capsys.readouterr().err
    assert github.listed == []


def test_work_prefixes_output_when_parallel(
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    later = IssueReference("acme", "widgets", 43)
    github.labelled = [LabelledIssue(ISSUE), LabelledIssue(later)]
    monkeypatch.setattr(work_command, "_work_on", lambda github, reference: 0)
    # Startup's own podman listing is logged before any issue, without a prefix.
    monkeypatch.setattr(work_command.sandbox, "remove_leftover_containers", lambda: 0)

    assert cli.main(["work", "acme/widgets", "--workers", "2", "--debug"]) == 0

    output = capsys.readouterr().out
    printed_lines = printed(output)
    assert sorted(printed_lines) == [
        f"acme/widgets#42: Issue {ISSUE.url}",
        f"acme/widgets#43: Issue {later.url}",
    ]
    logged = steps(output)
    assert "acme/widgets#42: issue #42: open blockers: []" in logged
    assert "acme/widgets#43: issue #43: open blockers: []" in logged
    for line in [*printed_lines, *logged]:
        assert line.startswith(("acme/widgets#42:", "acme/widgets#43:"))
