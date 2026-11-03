from __future__ import annotations

import json
import threading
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
    steps,
    verdict,
    writes,
)
from langchain_core.exceptions import ModelAuthenticationError

from wonka import cli
from wonka.apply.command import plan_hash
from wonka.apply.draft import merge_lock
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
from wonka.workspace import IssueLog, IssueWorkspace, new_log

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
    configure('[sandbox]\nimage = "wonka-python"\n')
    fake_podman.containers = [container("abc", "acme/widgets/42")]

    assert cli.main(["work", "acme/widgets"]) == 0

    assert len(fake_podman.listings) == 1
    assert fake_podman.removed == ["abc"]
    assert "Removed leftover container abc of issue acme/widgets/42" in printed(
        capsys.readouterr().out
    )


def test_work_without_a_sandbox_image_asks_podman_nothing(
    fake_podman: FakePodman,
) -> None:
    assert cli.main(["work", "acme/widgets"]) == 0

    assert fake_podman.calls == []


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
    monkeypatch.setattr(work_command, "_work_on", lambda github, reference, run=None: 0)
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
    monkeypatch.setattr(work_command, "_work_on", lambda github, reference, run=None: 0)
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
        lambda github, reference, run=None: (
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
    assert "superseded_pull_request" not in log
    # The new branch starts from the base branch, without the old work.
    files = git(origin, "ls-tree", "--name-only", f"{old_branch}-2").splitlines()
    assert "small.py" in files
    assert "feature.py" not in files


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
        lambda github, reference, run=None: worked.append(reference) or 0,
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


SPLIT = "## Too large\n- Add the parser.\n- Add the command.\n"
TOO_LARGE_PLAN = f"# Plan\n\nOne change.\n\n{SPLIT}"


def test_work_does_not_implement_a_too_large_plan(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    agent_runs.script = [lambda tools: TOO_LARGE_PLAN]

    assert cli.main(["work", "acme/widgets"]) == 0

    assert len(agent_runs.requests) == 1
    assert github.created == []
    assert read_log(labelled)["runs"] == []
    status = github.status()
    assert "### Wonka: Too large for one pull request" in status
    assert "- Add the parser." in status
    assert "- Add the command." in status
    (notice,) = notices(github)
    assert "too large for one pull request" in notice
    assert "- Add the parser." in notice
    assert "- Add the command." in notice


def test_editing_the_section_out_of_a_too_large_plan_lets_work_go_on(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    agent_runs.script = [lambda tools: TOO_LARGE_PLAN]
    assert cli.main(["work", "acme/widgets"]) == 0
    labelled.write_text(TOO_LARGE_PLAN.replace(SPLIT, ""), encoding="utf-8")
    agent_runs.forget()
    agent_runs.script = [writes("feature.py"), verdict(), lambda tools: "Clean."]

    assert cli.main(["work", "acme/widgets"]) == 0

    assert len(github.created) == 1
    assert read_log(labelled)["status"] == "pr_open"


def test_planning_again_replaces_a_too_large_plan(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    agent_runs.script = [lambda tools: TOO_LARGE_PLAN]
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
    assert "## Too large" not in labelled.read_text(encoding="utf-8")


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

    def __call__(
        self, github: FakeGitHub, reference: IssueReference, run: object = None
    ) -> int:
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


def test_work_reserves_the_pull_request_limit(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("max_open_pull_requests = 1\n")
    later = IssueReference("acme", "widgets", 43)
    github.labelled = [LabelledIssue(ISSUE), LabelledIssue(later)]
    # Either worker may reserve the place, and the step re-reads the label.
    github.issue_labels[43] = {"wonka"}
    agent_runs.script = [
        lambda tools: PLAN,
        writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(["work", "acme/widgets", "--workers", "2"]) == 0

    assert len(github.created) == 1
    plans = [labelled, labelled.parent.parent / "43" / "plan.md"]
    assert sum(plan.is_file() for plan in plans) == 1
    assert any("Waiting:" in line for line in printed(capsys.readouterr().out))


def test_work_gives_back_a_reserved_place_when_no_pull_request_opens(
    github: FakeGitHub,
) -> None:
    later = IssueReference("acme", "widgets", 43)
    in_review = work_command._InReview(cast(GitHub, github), 1)

    place = in_review.take_place(ISSUE)
    assert place.outcome == "reserved"
    assert in_review.take_place(later).outcome == "wait"

    in_review.finish(place, has_open_pr=False)

    assert in_review.take_place(later).outcome == "reserved"


def test_a_failed_issue_does_not_stop_the_others(
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    later = IssueReference("acme", "widgets", 43)
    github.labelled = [LabelledIssue(ISSUE), LabelledIssue(later)]
    taken: list[IssueReference] = []

    def work_on(
        github: FakeGitHub, reference: IssueReference, run: object = None
    ) -> int:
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
    monkeypatch.setattr(work_command, "_work_on", lambda github, reference, run=None: 0)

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


def mark_merged(reference: IssueReference) -> None:
    """Leave the issue's log as a merged pull request leaves it."""
    workspace = IssueWorkspace.for_issue(work_command.workspace_root(), reference)
    workspace.root.mkdir(parents=True, exist_ok=True)
    if workspace.read_log() is None:
        workspace.write_log(
            new_log(
                "acme/widgets",
                {
                    "url": reference.url,
                    "number": reference.number,
                    "title": "Add a feature",
                },
            )
        )
    log = IssueLog.load(workspace)
    log.set(status="merged")


def merge_on_apply(plan: Path, *, waiting: bool = False, yolo: bool = False) -> int:
    """Stand in for applying a plan, which yolo then reports as merged."""
    mark_merged(IssueReference("acme", "widgets", 42))
    return 0


def test_yolo_refuses_to_start_unless_drafts_are_until_green(
    github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    configure('[github]\ndraft = "always"\n')

    assert cli.main(["work", "acme/widgets", "--yolo"]) == 1

    error = capsys.readouterr().err
    assert "[github] draft" in error
    assert "until-green" in error
    assert github.listed == []


@pytest.mark.parametrize(("given", "expected"), [(None, 4), ("2", 2)])
def test_yolo_defaults_workers_to_the_cpu_count_and_respects_one_given(
    given: str | None,
    expected: int,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure("[github]\nmax_open_pull_requests = 1\n")
    github.labelled = [LabelledIssue(ISSUE)]
    monkeypatch.setattr(work_command.os, "cpu_count", lambda: 4)
    seen: list[tuple[int, int | None]] = []

    def take_each_issue(
        github: FakeGitHub,
        issues: list[LabelledIssue],
        in_review: work_command._InReview,
        workers: int,
        run: object = None,
    ) -> int:
        seen.append((workers, in_review.limit))
        return 0

    monkeypatch.setattr(work_command, "_take_each_issue", take_each_issue)
    arguments = ["work", "acme/widgets", "--yolo"]
    if given is not None:
        arguments += ["--workers", given]

    assert cli.main(arguments) == 0

    assert seen == [(expected, None)]
    assert github.listed == [("acme/widgets", "wonka")]


def test_yolo_takes_a_blocked_issue_once_its_blocker_closes(
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    blocker = IssueReference("acme", "widgets", 40)
    github.labelled = [LabelledIssue(ISSUE, total_blocked_by=1)]
    github.issue_labels[42] = {"wonka"}
    github.blocking_issues[42] = [blocker]
    taken: list[IssueReference] = []
    slept: list[int] = []

    def work_on(
        github: FakeGitHub, reference: IssueReference, run: object = None
    ) -> int:
        taken.append(reference)
        mark_merged(reference)
        return 0

    def sleep(seconds: int) -> None:
        slept.append(seconds)
        github.blocking_issues.pop(42)

    monkeypatch.setattr(work_command, "_work_on", work_on)
    monkeypatch.setattr(work_command.time, "sleep", sleep)

    assert cli.main(["work", "acme/widgets", "--yolo", "--workers", "1"]) == 0

    assert slept == [work_command._YOLO_POLL_SECONDS]
    assert taken == [ISSUE]
    assert f"Issue {ISSUE.url}: merged" in printed(capsys.readouterr().out)


def test_yolo_reports_each_issue_and_a_failure_does_not_stop_the_others(
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    later = IssueReference("acme", "widgets", 43)
    github.labelled = [LabelledIssue(ISSUE), LabelledIssue(later)]
    github.issue_labels = {42: {"wonka"}, 43: {"wonka"}}
    taken: list[IssueReference] = []

    def work_on(
        github: FakeGitHub, reference: IssueReference, run: object = None
    ) -> int:
        taken.append(reference)
        if reference == ISSUE:
            raise GitError("gh failed: HTTP 404")
        mark_merged(reference)
        return 0

    monkeypatch.setattr(work_command, "_work_on", work_on)

    assert cli.main(["work", "acme/widgets", "--yolo", "--workers", "1"]) == 1

    assert sorted(taken, key=lambda reference: reference.number) == [ISSUE, later]
    output = printed(capsys.readouterr().out)
    assert f"Issue {ISSUE.url}: needs a person (gh failed: HTTP 404)" in output
    assert f"Issue {later.url}: merged" in output


def test_yolo_replans_a_too_large_plan_once_as_one_pull_request(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    agent_runs.script = [lambda tools: TOO_LARGE_PLAN, lambda tools: SMALLER_PLAN]
    monkeypatch.setattr(work_command, "apply_held", merge_on_apply)

    assert cli.main(["work", "acme/widgets", "--yolo", "--workers", "1"]) == 0

    assert len(agent_runs.requests) == 2
    assert read_log(labelled)["yolo_replanned"] == plan_hash(TOO_LARGE_PLAN)
    assert f"Issue {ISSUE.url}: merged" in printed(capsys.readouterr().out)


def test_yolo_reports_a_second_too_large_plan_as_needing_a_person(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    agent_runs.script = [lambda tools: TOO_LARGE_PLAN, lambda tools: TOO_LARGE_PLAN]

    assert cli.main(["work", "acme/widgets", "--yolo", "--workers", "1"]) == 1

    assert len(agent_runs.requests) == 2
    output = printed(capsys.readouterr().out)
    reason = "its plan is too large for one pull request"
    assert f"Issue {ISSUE.url}: needs a person ({reason})" in output


def test_yolo_lists_the_steps_a_merged_plan_leaves_to_a_person(
    labelled: Path,
    github: FakeGitHub,
    agent_runs: FakeAgentRuns,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["plan", ISSUE.url]) == 0
    labelled.write_text(
        f"{PLAN}\n## For a person\n\n- Change the CI.\n", encoding="utf-8"
    )
    agent_runs.forget()
    capsys.readouterr()
    monkeypatch.setattr(work_command, "apply_held", merge_on_apply)

    assert cli.main(["work", "acme/widgets", "--yolo", "--workers", "1"]) == 0

    output = printed(capsys.readouterr().out)
    assert f"Issue {ISSUE.url}: merged" in output
    assert "  left to a person: - Change the CI." in output


def test_yolo_workers_share_one_merge_lock_per_repository(
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    later = IssueReference("acme", "widgets", 43)
    github.labelled = [LabelledIssue(ISSUE), LabelledIssue(later)]
    github.issue_labels = {42: {"wonka"}, 43: {"wonka"}}
    lock = merge_lock("acme/widgets")
    active = 0
    overlapped: list[IssueReference] = []

    def work_on(
        github: FakeGitHub, reference: IssueReference, run: object = None
    ) -> int:
        nonlocal active
        assert merge_lock("acme/widgets") is lock
        with lock:
            active += 1
            if active > 1:
                overlapped.append(reference)
            threading.Event().wait(0.05)
            active -= 1
        mark_merged(reference)
        return 0

    monkeypatch.setattr(work_command, "_work_on", work_on)

    assert cli.main(["work", "acme/widgets", "--yolo", "--workers", "2"]) == 0

    assert len(overlapped) == 0
