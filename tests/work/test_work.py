from __future__ import annotations

from pathlib import Path

import pytest
from fake_github import FakeGitHub
from helpers import (
    PLAN,
    PULL_REQUEST_URL,
    FakeAgentRuns,
    StoredPlan,
    configure,
    messages,
    publish_first,
    read_log,
    verdict,
    write_log,
    writes,
)

from wonka import cli
from wonka.git import (
    GitError,
    IssueReference,
    LabelledIssue,
)

ISSUE = IssueReference("acme", "widgets", 42)


def test_work_plans_and_implements_a_new_issue(
    labelled: StoredPlan,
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
    assert messages(capsys.readouterr().out) == [
        f"acme/widgets#42 {PULL_REQUEST_URL}",
    ]


def test_work_continues_a_planned_issue_without_planning_again(
    labelled: StoredPlan,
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
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    github.issue_labels[42] = set()

    assert cli.main(["work", "acme/widgets"]) == 0

    assert agent_runs.requests == []
    assert not labelled.exists()
    assert github.created == []
    assert messages(capsys.readouterr().out) == [
        "acme/widgets#42 Skipped: the issue has no 'wonka' label.",
    ]


def test_work_reports_a_failure_when_the_label_cannot_be_read(
    labelled: StoredPlan,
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
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
    state: str,
) -> None:
    cli.main(["plan", ISSUE.url])
    publish_first(labelled, agent_runs)
    agent_runs.forget()
    log = read_log(labelled.parent)
    if state == "merged":
        log["status"] = state
        log["issue_closed"] = True
        write_log(labelled.parent, log)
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
        "on GitHub to continue the work, or run `wonka clean --purge` and "
        "delete the branch to start over."
    )
    # The pass notices a pull request that left the open list before its steps.
    noticed = (
        [f"acme/widgets#42 Pull request closed: {PULL_REQUEST_URL}"]
        if state == "closed"
        else []
    )
    assert messages(output.out) == [
        *noticed,
        f"acme/widgets#42 {terminal}",
        "acme/widgets#43 https://github.com/acme/widgets/pull/8",
    ]
    assert output.err == ""
    assert agent_runs.requests[1].startswith("Implement the plan below")
    assert read_log(labelled.parent.parent / "43")["status"] == "pr_open"
    # The step that found the issue finished deleted its folder, not its log.
    assert not labelled.parent.exists()
    assert read_log(labelled.parent)["status"] == state
    assert (labelled.parent.parent / "43" / "repo").exists()
    assert len(github.created) == 2
    if state == "closed":
        # The pass's read, then the step's, which looks for a reopen.
        assert github.state_lookups == [("acme/widgets", 7)] * 2
    else:
        assert github.state_lookups == []


def test_work_moves_on_when_one_issue_fails(
    labelled: StoredPlan,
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

    with StoredPlan(folder).hold():
        assert cli.main(["work", "acme/widgets"]) == 1

    output = capsys.readouterr()
    assert "Another wonka process" in output.err
    assert messages(output.out) == [
        f"acme/widgets#42 {PULL_REQUEST_URL}",
    ]


def test_work_leaves_an_issue_a_serve_step_holds(
    labelled: StoredPlan,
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

    with StoredPlan(folder).hold():
        assert cli.main(["work", "acme/widgets", "--workers", "2"]) == 1

    output = capsys.readouterr()
    assert "ERROR acme/widgets#41 Another wonka process" in output.err
    assert f"acme/widgets#42 {PULL_REQUEST_URL}" in messages(output.out)
    assert read_log(labelled)["status"] == "pr_open"
    assert not (folder / "plan.md").exists()


@pytest.mark.parametrize(
    "repository", ["acme/widgets", "https://github.com/acme/widgets"]
)
def test_work_without_labelled_issues_does_nothing(
    repository: str,
    github: FakeGitHub,
    agent_runs: FakeAgentRuns,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\nlabel = "ready"\n')

    assert cli.main(["work", repository]) == 0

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
