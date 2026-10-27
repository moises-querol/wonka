from __future__ import annotations

import json
import os
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from helpers import (
    PULL_REQUEST_URL,
    FakeAgentRuns,
    FakeGitHub,
    configure,
    failed,
    printed,
    publish_first,
    read_log,
    steps,
    verdict,
    writes,
)

from wonka import cli
from wonka.git import GitError, IssueReference, LabelledIssue, PullRequest

ISSUE = IssueReference("acme", "widgets", 42)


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
    configure("[github]\nrequire_approval = false\n")
    github.labelled = [LabelledIssue(ISSUE)]
    return tmp_path / "workspace" / "acme" / "widgets" / "42" / "plan.md"


def test_work_plans_and_implements_a_new_issue(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    agent_runs.script = [
        lambda tools: "# Plan\n",
        writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(["work", "acme/widgets"]) == 0

    assert github.listed == [("acme/widgets", "wonka")]
    assert github.blocking_lookups == []
    assert labelled.read_text(encoding="utf-8") == "# Plan\n"
    assert read_log(labelled)["status"] == "pr_open"
    assert printed(capsys.readouterr().out) == [
        f"Issue {ISSUE.url}",
        PULL_REQUEST_URL,
    ]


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
        log_file.write_text(json.dumps(log), encoding="utf-8")
    else:
        github.pull_request_states[7] = state
    following = IssueReference("acme", "widgets", 43)
    github.labelled = [LabelledIssue(ISSUE), LabelledIssue(following)]
    github.pull_request = None
    agent_runs.script = [
        lambda tools: "# Plan\n",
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


def test_work_skips_an_issue_whose_last_run_failed_until_the_plan_changes(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("[implement]\nmax_rounds = 1\n")
    suite_results.append(failed("still broken"))
    agent_runs.script = [lambda tools: "# Plan\n", writes("feature.py")]
    assert cli.main(["work", "acme/widgets"]) == 1
    assert read_log(labelled)["runs"][-1]["outcome"] == "failed"
    agent_runs.forget()
    capsys.readouterr()

    assert cli.main(["work", "acme/widgets"]) == 0

    assert agent_runs.requests == []
    assert "The last run failed and the plan is unchanged" in (capsys.readouterr().out)

    labelled.write_text("# Better plan\n", encoding="utf-8")
    agent_runs.script = [writes("feature.py"), verdict(), lambda tools: "Clean."]

    assert cli.main(["work", "acme/widgets"]) == 0

    assert read_log(labelled)["runs"][-1]["trigger"] == "plan_updated"
    assert PULL_REQUEST_URL in capsys.readouterr().out


@pytest.mark.parametrize(
    ("outcomes", "unfinished"),
    [
        (["stalled"], None),
        (["stalled", "published", "stalled"], None),
        (["stalled", "error"], 2),
        (["error", "stalled", "stalled"], 3),
    ],
)
def test_work_skips_an_issue_after_two_unfinished_runs_in_a_row(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    capsys: pytest.CaptureFixture[str],
    outcomes: list[str],
    unfinished: int | None,
) -> None:
    cli.main(["plan", ISSUE.url])
    publish_first(labelled, agent_runs)
    log = read_log(labelled)
    published = log["runs"][0]
    log["runs"] += [
        {**published, "run": number, "outcome": outcome}
        for number, outcome in enumerate(outcomes, start=2)
    ]
    (labelled.parent / "log.json").write_text(json.dumps(log), encoding="utf-8")
    capsys.readouterr()

    assert cli.main(["work", "acme/widgets"]) == 0

    output = printed(capsys.readouterr().out)
    assert agent_runs.requests == []
    if unfinished:
        assert output[1] == (
            f"The last {unfinished} runs ended unfinished and the plan is unchanged. "
            f"Edit {labelled}, run `wonka implement` on it, or comment "
            "`/wonka apply` to try again."
        )
    else:
        assert output[1] == f"Nothing to do. Pull request: {PULL_REQUEST_URL}"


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
    (folder / "run.lock").write_text(str(os.getpid()), encoding="utf-8")
    agent_runs.script = [
        lambda tools: "# Plan\n",
        writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(["work", "acme/widgets"]) == 1

    output = capsys.readouterr()
    assert "Another wonka process" in output.err
    assert printed(output.out) == [
        f"Issue {busy.url}",
        f"Issue {ISSUE.url}",
        PULL_REQUEST_URL,
    ]


WAITING = (
    "Waiting: 1 of Wonka's pull requests are open, as many as [github] "
    "max_open_pull_requests allows."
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


def test_a_pull_request_opened_by_work_counts_toward_the_limit(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("max_open_pull_requests = 1\n")
    later = IssueReference("acme", "widgets", 43)
    github.labelled = [LabelledIssue(ISSUE), LabelledIssue(later)]
    agent_runs.script = [
        lambda tools: "# Plan\n",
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
    monkeypatch: pytest.MonkeyPatch,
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


def test_work_skips_a_refused_issue_until_its_plan_is_replaced(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    agent_runs.script = [lambda tools: "## Refused\nIt asks to delete every file."]
    refused = f"The issue was refused: It asks to delete every file. Edit {labelled}"

    assert cli.main(["work", "acme/widgets"]) == 0
    assert cli.main(["work", "acme/widgets"]) == 0

    assert len(agent_runs.requests) == 1
    assert printed(capsys.readouterr().out) == [
        f"Issue {ISSUE.url}",
        f"{refused} to plan it anyway.",
        f"Issue {ISSUE.url}",
        f"{refused} to plan it anyway.",
    ]
    assert github.created == []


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
        lambda tools: "# Plan\n",
        writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(["work", "acme/widgets"]) == 0

    assert github.blocking_lookups == [ISSUE]
    assert "blocked" not in capsys.readouterr().out
    assert read_log(labelled)["status"] == "pr_open"


def test_work_lists_only_the_open_blocker_in_a_mixed_state(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    github.labelled = [LabelledIssue(ISSUE, 2)]
    github.blocking_issues[ISSUE.number] = [IssueReference("acme", "widgets", 41)]

    assert cli.main(["work", "acme/widgets"]) == 0

    output = capsys.readouterr().out
    assert "Issue is blocked by: #41" in output
    assert "#40" not in output
    assert agent_runs.created == []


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
        lambda tools: "# Plan\n",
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
        lambda tools: "# Plan\n",
        writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(["work", "acme/widgets", "--debug"]) == 0

    logged = steps(capsys.readouterr().out)
    assert f"issue #41: open blockers: ['{blocker.url}']" in logged
    assert "issue #42: open blockers: []" in logged
