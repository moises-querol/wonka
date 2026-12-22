"""The log records while an issue waits for a person, as its label shows."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest
from fake_github import FakeGitHub

from wonka.git import IssueReference
from wonka.store import DATABASE
from wonka.work.status import Situation, publish
from wonka.workspace.issue import IssueLog, IssueWorkspace
from wonka.workspace.log import new_log

ISSUE = IssueReference("acme", "widgets", 42)
PLAN = "## Steps\n\nDo it.\n\n## Acceptance criteria\n\n- It works\n"
EARLIER = "2026-12-01T10:00:00+00:00"


@pytest.fixture
def log(tmp_path: Path) -> IssueLog:
    workspace = IssueWorkspace.for_issue(
        tmp_path / "workspace", tmp_path / "workspace" / DATABASE, ISSUE
    )
    workspace.root.mkdir(parents=True)
    workspace.write_log(
        new_log("acme/widgets", {"url": ISSUE.url, "number": 42, "title": "x"})
    )
    return IssueLog.load(workspace)


def _show(github: FakeGitHub, log: IssueLog, *situations: Situation) -> None:
    for situation in situations:
        publish(github, ISSUE, log, PLAN, situation)  # type: ignore[arg-type]


def _stored(log: IssueLog) -> object:
    """The field as the store holds it, not as the open log does."""
    log.reload()
    return log.data.get("waiting")


def test_a_situation_that_asks_for_a_person_is_recorded_with_its_words(
    github: FakeGitHub, log: IssueLog
) -> None:
    before = datetime.now().astimezone()

    _show(github, log, "attention")

    waiting = _stored(log)
    assert isinstance(waiting, dict)
    assert waiting["situation"] == "attention"
    assert waiting["phase"] == "Stopped: the work did not finish"
    assert waiting["next_step"].startswith("Comment on the draft pull request")
    assert datetime.fromisoformat(waiting["since"]) >= before.replace(microsecond=0)


def test_the_time_it_started_is_kept_while_the_situation_lasts(
    github: FakeGitHub, log: IssueLog
) -> None:
    _show(github, log, "refused")
    log.set(waiting={**log.data["waiting"], "since": EARLIER})  # type: ignore[typeddict-item]

    _show(github, log, "refused")

    waiting = _stored(log)
    assert isinstance(waiting, dict)
    assert (waiting["situation"], waiting["since"]) == ("refused", EARLIER)


def test_another_waiting_situation_starts_again(
    github: FakeGitHub, log: IssueLog
) -> None:
    _show(github, log, "attention")
    log.set(waiting={**log.data["waiting"], "since": EARLIER})  # type: ignore[typeddict-item]

    _show(github, log, "error")

    waiting = _stored(log)
    assert isinstance(waiting, dict)
    assert waiting["situation"] == "error"
    assert waiting["phase"] == "Could not go on"
    assert waiting["since"] != EARLIER


@pytest.mark.parametrize(
    "situation", ["working", "retrying", "budget", "cancelled", "out_of_credit"]
)
def test_a_situation_that_needs_no_person_clears_it(
    github: FakeGitHub, log: IssueLog, situation: Situation
) -> None:
    _show(github, log, "person_only", situation)

    assert _stored(log) is None


def test_an_issue_that_never_waited_records_nothing(
    github: FakeGitHub, log: IssueLog
) -> None:
    _show(github, log, "working", "budget")

    assert "waiting" not in log.data


@pytest.mark.parametrize("situation", ["refused", "split", "person_only", "error"])
def test_every_situation_with_the_waiting_label_is_recorded(
    github: FakeGitHub, log: IssueLog, situation: Situation
) -> None:
    _show(github, log, situation)

    waiting = _stored(log)
    assert isinstance(waiting, dict)
    assert waiting["situation"] == situation
    assert log.data.get("status_labels", [])[-1:] == ["wk-stuck"]
