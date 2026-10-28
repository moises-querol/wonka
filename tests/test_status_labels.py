from __future__ import annotations

from pathlib import Path

import pytest
from helpers import FakeGitHub, config_file, configure

from wonka.config import ConfigError
from wonka.git import GitError, IssueReference
from wonka.settings import status_label_prefix
from wonka.work.status import Situation, publish
from wonka.workspace import IssueLog, IssueWorkspace, new_log

ISSUE = IssueReference("acme", "widgets", 42)


@pytest.fixture
def log(tmp_path: Path) -> IssueLog:
    workspace = IssueWorkspace.for_issue(tmp_path / "workspace", ISSUE)
    workspace.root.mkdir(parents=True)
    workspace.write_log(
        new_log("acme/widgets", {"url": ISSUE.url, "number": 42, "title": "x"})
    )
    return IssueLog.load(workspace)


def _show(github: FakeGitHub, log: IssueLog, *situations: Situation) -> None:
    for situation in situations:
        publish(github, ISSUE, log, "## Plan\n", situation)  # type: ignore[arg-type]


def test_an_issue_waiting_for_a_person_carries_one_label_for_why(
    github: FakeGitHub, log: IssueLog
) -> None:
    _show(github, log, "approval", "working", "attention", "error", "cancelled")

    assert github.added_labels == [
        (42, "wk-planned"),
        (42, "wk-stuck"),
        (42, "wk-cancelled"),
    ]
    assert github.removed_labels == [(42, "wk-planned"), (42, "wk-stuck")]
    assert log.data.get("status_label") == "wk-cancelled"


def test_work_in_progress_takes_the_label_off(
    github: FakeGitHub, log: IssueLog
) -> None:
    _show(github, log, "refused", "working", "working")

    assert github.added_labels == [(42, "wk-stuck")]
    assert github.removed_labels == [(42, "wk-stuck")]
    assert log.data.get("status_label") == ""


def test_the_prefix_names_the_labels_and_an_empty_one_puts_none_on(
    github: FakeGitHub, log: IssueLog
) -> None:
    configure('[github]\nstatus_label_prefix = "wonka-"\n')
    _show(github, log, "approval")
    assert github.added_labels == [(42, "wonka-planned")]

    path = config_file()
    path.write_text(
        path.read_text(encoding="utf-8").replace('"wonka-"', '""'), encoding="utf-8"
    )
    _show(github, log, "approval")

    # The label put on before the setting changed is taken off.
    assert github.added_labels == [(42, "wonka-planned")]
    assert github.removed_labels == [(42, "wonka-planned")]


def test_a_label_that_cannot_be_put_on_is_printed_and_tried_again(
    github: FakeGitHub, log: IssueLog, capsys: pytest.CaptureFixture[str]
) -> None:
    github.label_error = GitError("gh failed: HTTP 403")
    _show(github, log, "approval")

    assert "Could not put the label 'wk-planned' on" in capsys.readouterr().err
    assert log.data.get("status_label") == ""

    github.label_error = None
    _show(github, log, "approval")

    assert github.added_labels == [(42, "wk-planned")]


@pytest.mark.parametrize(
    ("setting", "problem"),
    [
        ("status_label_prefix = 1", "needs `status_label_prefix` as a string"),
        ('status_label_prefix = "wonka:"', "would read as a `wonka:<owner>"),
    ],
)
def test_a_status_label_prefix_that_cannot_work_is_refused(
    setting: str, problem: str
) -> None:
    configure(f"[github]\n{setting}\n")

    with pytest.raises(ConfigError, match=problem.replace("[", r"\[")):
        status_label_prefix()
