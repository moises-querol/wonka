from __future__ import annotations

from pathlib import Path

import pytest
from helpers import (
    FakeAgentRuns,
    FakeGitHub,
    configure,
    publish_first,
    read_log,
    verdict,
    writes,
)

from wonka import cli
from wonka.bot import REPLY_MARKER
from wonka.git import Check, Comment, GitError, IssueReference, LabelledIssue

RABBIT = "coderabbitai[bot]"


def _bot(identifier: int, body: str = "Rename it.") -> Comment:
    return Comment(
        identifier, "review_comment", RABBIT, "NONE", body, "t", "app.py", 1, bot=True
    )


def _person(identifier: int, body: str = "Please rename it.") -> Comment:
    return Comment(identifier, "conversation", "maintainer", "OWNER", body, "t")


@pytest.fixture
def published(plan: Path, agent_runs: FakeAgentRuns) -> Path:
    configure(f'[github]\ntrusted_logins = ["{RABBIT}"]\nmax_bot_runs = 2\n')
    publish_first(plan, agent_runs)
    return plan


def _answer(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub, *comments: Comment
) -> int:
    """Run `implement` once with the comments added, editing a file each time."""
    github.comments.extend(comments)
    content = f"VALUE = {len(github.comments)}\n"
    agent_runs.script = [writes("feature.py", content), verdict()]
    code = cli.main(["implement", str(plan)])
    agent_runs.forget()
    return code


def test_the_settings_decide_whose_comments_reach_the_agent(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    configure(
        '[github]\ntrusted_associations = ["OWNER"]\n'
        'trusted_logins = ["CodeRabbitAI[bot]", "wonka[bot]"]\n'
    )
    publish_first(plan, agent_runs)
    github.comments = [
        Comment(1, "conversation", "contractor", "COLLABORATOR", "Drop it.", "t"),
        _bot(2, "Rename the constant."),
        Comment(3, "conversation", "wonka[bot]", "NONE", f"Done.\n{REPLY_MARKER}", "t"),
    ]
    agent_runs.script = [writes("feature.py", "RENAMED = 1\n"), verdict()]

    assert cli.main(["implement", str(plan)]) == 0

    request = agent_runs.requests[0]
    assert "Rename the constant." in request
    assert "Drop it." not in request
    assert "Done." not in request


def test_runs_started_only_by_bots_stop_at_the_limit(
    published: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _answer(published, agent_runs, github, _bot(1)) == 0
    assert read_log(published)["bot_runs"] == 1
    assert "bot_stop" not in read_log(published)
    capsys.readouterr()

    assert _answer(published, agent_runs, github, _bot(2)) == 0
    log = read_log(published)
    assert (log["bot_runs"], log["bot_stop"]) == (2, "stopped")
    assert "2 runs in a row were started only by comments from bots" in (
        capsys.readouterr().err
    )

    assert _answer(published, agent_runs, github, _bot(3)) == 0
    assert agent_runs.requests == []
    assert len(read_log(published)["runs"]) == 3
    assert "Comments from bots are ignored" in capsys.readouterr().err


def test_a_persons_comment_resets_the_count_and_lets_bots_back_in(
    published: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    _answer(published, agent_runs, github, _bot(1))
    _answer(published, agent_runs, github, _bot(2))
    github.comments.append(_bot(3, "Ignored for now."))

    _answer(published, agent_runs, github, _person(4))

    log = read_log(published)
    assert (log["bot_runs"], "bot_stop" in log) == (0, False)
    assert log["runs"][-1]["trigger"] == "pr_comments"
    addressed = [entry["id"] for entry in log["addressed_comments"]]
    assert addressed == [1, 2, 4]
    github.comments.append(_bot(5))
    assert _answer(published, agent_runs, github) == 0
    log = read_log(published)
    assert [entry["id"] for entry in log["addressed_comments"]][3:] == [3, 5]
    assert log["bot_runs"] == 1


def test_a_changed_plan_resets_the_count(
    published: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    _answer(published, agent_runs, github, _bot(1))
    _answer(published, agent_runs, github, _bot(2))
    published.write_text("# Changed plan\n", encoding="utf-8")

    _answer(published, agent_runs, github)

    log = read_log(published)
    assert log["runs"][-1]["trigger"] == "plan_updated"
    assert (log["bot_runs"], "bot_stop" in log) == (0, False)


def test_runs_that_fix_ci_failures_leave_the_count_alone(
    published: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    _answer(published, agent_runs, github, _bot(1))
    github.checks_ran_on(read_log(published)["head_commit"])
    github.check_runs = [Check(1, "lint", "completed", "failure")]

    _answer(published, agent_runs, github)

    log = read_log(published)
    assert log["runs"][-1]["trigger"] == "ci_failures"
    assert log["bot_runs"] == 1


def test_bots_teach_no_lessons(
    published: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    _answer(published, agent_runs, github, _bot(1))

    assert "lessons.md" not in [name for name, _ in agent_runs.model.calls[1:]]


@pytest.fixture
def stopped(published: Path, agent_runs: FakeAgentRuns, github: FakeGitHub) -> Path:
    """Issue 42 carries the label and one more bot run reaches the stop."""
    _answer(published, agent_runs, github, _bot(1))
    github.labelled = [LabelledIssue(IssueReference("acme", "widgets", 42))]
    github.comments.append(_bot(2))
    agent_runs.script = [writes("feature.py", "VALUE = 9\n"), verdict()]
    github.replies.clear()
    return published


def test_work_takes_the_label_off_and_says_so_once(
    stopped: Path, github: FakeGitHub
) -> None:
    assert cli.main(["work", "acme/widgets"]) == 0

    assert github.removed_labels == [(42, "wonka")]
    stop_notes = [body for _, body in github.replies if "max_bot_runs" in body]
    assert len(stop_notes) == 1
    assert "the label `wonka` was taken off #42" in stop_notes[0]
    assert REPLY_MARKER in stop_notes[0]
    assert read_log(stopped)["bot_stop"] == "announced"

    assert cli.main(["work", "acme/widgets"]) == 0
    assert github.removed_labels == [(42, "wonka")]
    assert len([body for _, body in github.replies if "max_bot_runs" in body]) == 1


def test_a_label_that_cannot_be_removed_keeps_the_stop(
    stopped: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    github.label_error = GitError("gh failed: HTTP 403")

    assert cli.main(["work", "acme/widgets"]) == 0

    assert "Could not remove the label 'wonka'" in capsys.readouterr().err
    assert "could not be taken off" in github.replies[-1][1]
    github.comments.append(_bot(3))
    agent_runs.forget()
    assert cli.main(["work", "acme/widgets"]) == 0
    assert agent_runs.requests == []
