from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
from fake_github import FakeGitHub
from helpers import (
    BRANCH,
    FakeAgentRuns,
    config_file,
    configure,
    git,
    publish_first,
    read_log,
    subjects,
    verdict,
    writes,
)

from wonka import cli
from wonka.bot import IDENTITY
from wonka.git import Check, Comment, GitHub, PullRequest, PullRequestFile, UserAccount
from wonka.git import github as github_module

PASSED = Check(1, "tests", "completed", "success", actions=True)


SKIPPED = Check(2, "docs", "completed", "skipped")


FAILED = Check(3, "lint", "completed", "failure", actions=True)


RUNNING = Check(4, "build", "in_progress", None)


PASSED_STATUS = Check(
    5,
    "ci/external",
    "completed",
    "success",
    html_url="https://ci.example.com/statuses/5",
)


FAILED_STATUS = Check(
    6,
    "ci/external",
    "completed",
    "failure",
    summary="Build failed",
    html_url="https://ci.example.com/statuses/6",
)


@pytest.fixture
def published(plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub) -> Path:
    """A plan whose draft pull request is open, with checks on Wonka's commit."""
    publish_first(plan, agent_runs)
    github.checks_ran_on(read_log(plan)["head_commit"])
    agent_runs.forget()
    return plan


def test_a_draft_is_marked_ready_once_every_check_passed(
    published: Path, github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    assert github.created[0]["draft"] is True
    assert read_log(published)["draft_state"] == "draft"
    github.check_runs = [PASSED, SKIPPED]
    capsys.readouterr()

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == [False]
    assert read_log(published)["draft_state"] == "ready"
    assert (
        "Every check passed; marked the pull request ready for review."
        in capsys.readouterr().out
    )

    assert cli.main(["apply", str(published)]) == 0
    assert github.drafts == [False]


def fix_ci(plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub) -> None:
    """Have a run fix a failed check, leaving the draft two commits long."""
    github.check_runs = [FAILED]
    github.logs = {3: "feature.py:1:1: E501 line too long"}
    agent_runs.script = [writes("feature.py", "VALUE = 2\n"), verdict()]
    assert cli.main(["apply", str(plan)]) == 0
    github.checks_ran_on(read_log(plan)["head_commit"])
    github.check_runs = [PASSED]
    agent_runs.forget()


def test_marking_ready_squashes_the_commits_once(
    published: Path, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
) -> None:
    fix_ci(published, agent_runs, github)
    assert subjects(origin) == [
        "fix: make CI pass (#42)",
        "feat: add the feature (#42)",
    ]

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == [False]
    assert subjects(origin) == ["feat: add the feature (#42)"]
    assert git(origin, "show", f"{BRANCH}:feature.py") == "VALUE = 2"
    log = read_log(published)
    assert log["head_commit"] == git(origin, "rev-parse", BRANCH)
    assert log["squashed"] is True

    github.checks_ran_on(log["head_commit"])
    github.comments = [
        Comment(1, "conversation", "maintainer", "OWNER", "Rename it.", "t1")
    ]
    agent_runs.script = [writes("feature.py", "RENAMED = 1\n"), verdict()]
    assert cli.main(["apply", str(published)]) == 0
    github.checks_ran_on(read_log(published)["head_commit"])
    github.comments = []
    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == [False, True, False]
    assert len(subjects(origin)) == 2


def test_a_draft_github_updated_is_marked_ready_once_its_head_passed(
    published: Path,
    github: FakeGitHub,
    origin: Path,
    tmp_path: Path,
    push_to_origin: Callable[..., None],
) -> None:
    push_to_origin("upstream.py", "UPSTREAM = 1\n")
    other = tmp_path / "other"
    git(other, "switch", BRANCH)
    git(other, "merge", "--no-edit", "origin/main")
    git(other, "push", "origin", BRANCH)
    github.checks_ran_on(git(origin, "rev-parse", BRANCH))
    github.check_runs = [PASSED]

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == [False]


def test_a_clone_whose_files_differ_from_the_passed_head_is_not_squashed(
    published: Path, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
) -> None:
    first = read_log(published)["head_commit"]
    fix_ci(published, agent_runs, github)
    github.checks_ran_on(first)

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == [False]
    assert len(subjects(origin)) == 2
    assert read_log(published)["squashed"] is True


def test_squash_false_keeps_every_commit(
    published: Path, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
) -> None:
    configure("[github]\nsquash = false\n")
    fix_ci(published, agent_runs, github)

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == [False]
    assert len(subjects(origin)) == 2


@pytest.mark.parametrize("checks", [[PASSED, RUNNING], [PASSED, FAILED]])
def test_a_draft_stays_one_while_a_check_runs_or_failed(
    published: Path, github: FakeGitHub, checks: list[Check]
) -> None:
    github.check_runs = checks

    cli.main(["apply", str(published)])

    assert False not in github.drafts
    assert read_log(published)["draft_state"] == "draft"


def test_a_draft_whose_only_check_is_a_passing_status_is_marked_ready(
    published: Path, github: FakeGitHub
) -> None:
    github.check_statuses = [PASSED_STATUS]

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == [False]
    assert read_log(published)["draft_state"] == "ready"


def test_a_failed_status_on_the_head_keeps_the_draft_and_blocks_the_merge(
    published: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    configure('[github]\nauto_merge = "M"\n')
    github.check_statuses = [FAILED_STATUS]
    github.pull_request_file_list = (PullRequestFile("feature.py", "added", 1, 0),)
    agent_runs.script = [
        lambda tools: "The status comes from another service.",
        verdict(),
    ]

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == []
    assert github.merges == []

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == []
    assert github.merges == []
    assert read_log(published)["draft_state"] == "draft"
    assert read_log(published)["status"] == "pr_open"


def test_a_run_on_a_ready_pull_request_turns_it_back_into_a_draft(
    published: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    cli.main(["apply", str(published)])
    github.comments = [
        Comment(1, "conversation", "maintainer", "OWNER", "Rename it.", "t1")
    ]
    agent_runs.script = [writes("feature.py", "RENAMED = 1\n"), verdict()]

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == [False, True]
    assert read_log(published)["draft_state"] == "draft"
    assert len(github.replies) == 1


def test_a_state_a_person_set_is_left_alone(
    published: Path, github: FakeGitHub
) -> None:
    cli.main(["apply", str(published)])
    assert github.pull_request is not None
    github.pull_request = replace(github.pull_request, draft=True)

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == [False]
    assert read_log(published)["draft_state"] == "manual"


def test_never_opens_the_pull_request_ready_and_always_keeps_it_a_draft(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    configure('[github]\ndraft = "never"\n')
    publish_first(plan, agent_runs)
    assert github.created[0]["draft"] is False
    assert read_log(plan)["draft_state"] == "ready"

    path = config_file()
    path.write_text(path.read_text("utf-8").replace('"never"', '"always"'), "utf-8")
    assert github.pull_request is not None
    github.pull_request = replace(github.pull_request, draft=True)
    github.checks_ran_on(read_log(plan)["head_commit"])

    assert cli.main(["apply", str(plan)]) == 0
    assert github.drafts == []


def test_an_unknown_draft_setting_stops_the_command(
    plan: Path,
    agent_runs: FakeAgentRuns,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\ndraft = "sometimes"\n')

    with pytest.raises(SystemExit) as stopped:
        cli.main(["apply", str(plan)])

    assert stopped.value.code == 2

    assert "[github] has draft 'sometimes'" in capsys.readouterr().err
    assert agent_runs.requests == []


def test_set_draft_goes_through_graphql(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def run(arguments: list[str], **_: object) -> str:
        calls.append(arguments)
        return json.dumps({"data": {}})

    monkeypatch.setattr(github_module, "run", run)
    pull_request = PullRequest(7, "https://github.com/p/7", node_id="PR_kw")
    github = GitHub(UserAccount(IDENTITY))

    github.set_draft("acme/widgets", pull_request, False)
    github.set_draft("acme/widgets", pull_request, True)

    ready, draft = calls
    assert "graphql" in ready
    assert "id=PR_kw" in ready
    assert "markPullRequestReadyForReview" in " ".join(ready)
    assert "convertPullRequestToDraft" in " ".join(draft)


def test_a_draft_of_stalled_work_stays_one_when_every_check_passed(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    unmet = verdict(False, "Docs are updated", "README has no section")
    agent_runs.script = [writes("feature.py"), unmet, lambda tools: "Stuck.", unmet]
    assert cli.main(["apply", str(plan)]) == 1
    github.checks_ran_on(read_log(plan)["head_commit"])
    github.check_runs = [PASSED]

    assert cli.main(["apply", str(plan)]) == 0

    assert github.drafts == []
    assert read_log(plan)["draft_state"] == "draft"
