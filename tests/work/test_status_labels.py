from __future__ import annotations

from pathlib import Path

import pytest
from fake_github import FakeGitHub, notices
from helpers import config_file, configure

from wonka.config_file import ConfigError
from wonka.git import GitError, IssueReference, NotFoundError
from wonka.settings import status_label_prefix
from wonka.work.status import Situation, publish
from wonka.workspace.issue import IssueLog, IssueWorkspace
from wonka.workspace.log import BUDGET, new_log

ISSUE = IssueReference("acme", "widgets", 42)


@pytest.fixture
def log(tmp_path: Path) -> IssueLog:
    workspace = IssueWorkspace.for_issue(tmp_path / "workspace", ISSUE)
    workspace.root.mkdir(parents=True)
    workspace.write_log(
        new_log("acme/widgets", {"url": ISSUE.url, "number": 42, "title": "x"})
    )
    return IssueLog.load(workspace)


PLAN = "## Steps\n\nDo it.\n\n## Acceptance criteria\n\n- It works\n"
REFUSAL = "## Refused\nIt asks for secrets."


def _show(
    github: FakeGitHub,
    log: IssueLog,
    *situations: Situation,
    plan: str | None = PLAN,
) -> None:
    for situation in situations:
        publish(github, ISSUE, log, plan, situation)  # type: ignore[arg-type]


def test_a_planned_issue_keeps_wk_planned_through_its_runs(
    github: FakeGitHub, log: IssueLog
) -> None:
    _show(github, log, "working", "attention", "error", "working", "cancelled")

    assert github.added_labels == [
        (42, "wk-planned"),
        (42, "wk-stuck"),
        (42, "wk-cancelled"),
    ]
    # wk-stuck stays from `attention` to `error`, and wk-planned throughout.
    assert github.removed_labels == [(42, "wk-stuck")]
    assert log.data.get("status_labels") == ["wk-planned", "wk-cancelled"]


def test_an_issue_without_a_usable_plan_is_not_planned(
    github: FakeGitHub, log: IssueLog
) -> None:
    _show(github, log, "cancelled", plan=None)
    _show(github, log, "refused", plan=REFUSAL)

    assert github.added_labels == [(42, "wk-cancelled"), (42, "wk-stuck")]
    assert github.removed_labels == [(42, "wk-cancelled")]

    _show(github, log, "working")

    assert github.added_labels[-1] == (42, "wk-planned")
    assert github.removed_labels[-1] == (42, "wk-stuck")
    assert log.data.get("status_labels") == ["wk-planned"]


def test_the_plan_s_size_is_labelled_and_follows_a_new_plan(
    github: FakeGitHub, log: IssueLog
) -> None:
    _show(github, log, "working", plan=f"{PLAN}\n## Category\nfeat, M\n")
    assert github.added_labels == [(42, "wk-planned"), (42, "wk-size-M")]

    _show(github, log, "working", plan=f"{PLAN}\n## Category\nfeat, S\n")
    assert github.added_labels[-1] == (42, "wk-size-S")
    assert github.removed_labels == [(42, "wk-size-M")]

    _show(github, log, "refused", plan=REFUSAL)
    assert (42, "wk-size-S") in github.removed_labels


def test_the_size_the_pull_request_measures_replaces_the_plan_s(
    github: FakeGitHub, log: IssueLog
) -> None:
    plan = f"{PLAN}\n## Category\nfeat, S\n"
    _show(github, log, "working", plan=plan)
    log.set(measured={"commit": "abc", "size": "L"})

    _show(github, log, "working", plan=plan)

    assert github.added_labels[-1] == (42, "wk-size-L")
    assert github.removed_labels == [(42, "wk-size-S")]


def test_a_budget_stop_shows_the_tokens_counted(
    github: FakeGitHub, log: IssueLog
) -> None:
    log.begin_run("plan")
    entry = log.begin_round("plan")
    entry["usage"] = {
        "input_tokens": 1000,
        "output_tokens": 200,
        "input_token_details": {"cache_read": 600, "cache_creation": 100},
    }
    log.save()
    log.finish_run(BUDGET)

    _show(github, log, "budget")

    status = github.status()
    assert "### Wonka: Stopped: the repository reached its daily token budget" in status
    assert "**Tokens counted:** 1200 for this issue" in status
    assert (42, "wk-stuck") not in github.added_labels
    assert notices(github) == []


@pytest.mark.parametrize(
    "plan",
    [
        "## Split\n### Add the parser\nRepository: acme/widgets\n",
        # A plan written before `## Split`.
        "## Too large\n- Add the parser.\n",
    ],
)
def test_a_split_plan_is_stuck_and_not_planned(
    github: FakeGitHub, log: IssueLog, plan: str
) -> None:
    _show(github, log, "split", plan=plan)

    assert github.added_labels == [(42, "wk-stuck")]
    status = github.status()
    assert "### Wonka: Split into several pull requests" in status
    assert "Add the parser" in status


def test_a_person_only_plan_is_stuck_and_not_planned(
    github: FakeGitHub, log: IssueLog
) -> None:
    _show(github, log, "person_only", plan="## For a person\n- Run `uv add httpx`.\n")

    assert github.added_labels == [(42, "wk-stuck")]


def test_an_already_done_plan_is_neither_stuck_nor_planned(
    github: FakeGitHub, log: IssueLog
) -> None:
    _show(github, log, "already_done", plan="## Already done\n- `merge.py`.\n")

    assert github.added_labels == []


def test_an_unchanged_situation_changes_no_label(
    github: FakeGitHub, log: IssueLog
) -> None:
    _show(github, log, "working", "working", "working")

    assert github.added_labels == [(42, "wk-planned")]
    assert github.removed_labels == []


def test_the_prefix_names_the_labels_and_an_empty_one_puts_none_on(
    github: FakeGitHub, log: IssueLog
) -> None:
    configure('[github]\nstatus_label_prefix = "wonka-"\n')
    _show(github, log, "cancelled")
    assert github.added_labels == [(42, "wonka-planned"), (42, "wonka-cancelled")]

    path = config_file()
    path.write_text(
        path.read_text(encoding="utf-8").replace('"wonka-"', '""'), encoding="utf-8"
    )
    _show(github, log, "cancelled")

    # The labels put on before the setting changed are taken off.
    assert len(github.added_labels) == 2
    assert github.removed_labels == [(42, "wonka-planned"), (42, "wonka-cancelled")]


def test_a_label_that_cannot_be_put_on_is_printed_and_tried_again(
    github: FakeGitHub, log: IssueLog, capsys: pytest.CaptureFixture[str]
) -> None:
    github.label_error = GitError("gh failed: HTTP 403")
    _show(github, log, "working")

    assert "Could not put the label 'wk-planned' on" in capsys.readouterr().err
    assert log.data.get("status_labels") == []

    github.label_error = None
    _show(github, log, "working")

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


def test_the_status_comment_shows_a_refusal_s_reason_but_nothing_of_a_plan(
    github: FakeGitHub, log: IssueLog
) -> None:
    publish(github, ISSUE, log, REFUSAL, "refused")  # type: ignore[arg-type]
    assert "**Refused:** It asks for secrets." in github.status()

    plan = "## Steps\n\nSecret step.\n\n## Acceptance criteria\n\n- It works\n"
    publish(github, ISSUE, log, plan, "working")  # type: ignore[arg-type]
    assert "Secret step." not in github.status()
    assert "It works" not in github.status()


def test_long_failure_output_is_collapsed_in_the_status_and_the_notice(
    github: FakeGitHub, log: IssueLog
) -> None:
    failure = "\n".join(f"line {number}" for number in range(11))

    _show(github, log, "working")
    publish(github, ISSUE, log, PLAN, "error", failure)  # type: ignore[arg-type]

    assert len(notices(github)) == 1
    for body in [github.status(), *notices(github)]:
        assert (
            "<details>\n<summary>Output (11 lines)</summary>\n\n"
            f"```text\n{failure}\n```\n\n</details>" in body
        )


def test_short_failure_output_stays_open(github: FakeGitHub, log: IssueLog) -> None:
    failure = "\n".join(f"line {number}" for number in range(10))

    _show(github, log, "working")
    publish(github, ISSUE, log, PLAN, "error", failure)  # type: ignore[arg-type]

    assert len(notices(github)) == 1
    for body in [github.status(), *notices(github)]:
        assert f"```text\n{failure}\n```" in body
        assert "<details>" not in body


def test_a_deleted_status_comment_is_posted_again(
    github: FakeGitHub, log: IssueLog
) -> None:
    _show(github, log, "working")
    first = log.data.get("status_comment_id")
    github.write_failures["edit"] = NotFoundError("gh: Not Found (HTTP 404)")

    _show(github, log, "working")

    second = log.data.get("status_comment_id")
    assert second is not None
    assert second != first
    assert "<!-- wonka:status -->" in github.posted[second][1]


def test_a_status_comment_that_cannot_be_edited_is_not_posted_twice(
    github: FakeGitHub, log: IssueLog, capsys: pytest.CaptureFixture[str]
) -> None:
    _show(github, log, "working")
    first = log.data.get("status_comment_id")
    github.write_failures["edit"] = GitError("gh: Server Error (HTTP 502)")

    _show(github, log, "working")

    assert log.data.get("status_comment_id") == first
    assert len(github.posted) == 1
    assert "Could not edit the status comment" in capsys.readouterr().err


PERSON_ONLY = "## For a person\n- Run `uv add httpx`.\n"


def test_a_first_status_comment_is_the_notice(
    github: FakeGitHub, log: IssueLog
) -> None:
    _show(github, log, "person_only", plan=PERSON_ONLY)

    assert len(github.posted) == 1
    assert notices(github) == []
    assert str(log.data.get("notice")).startswith("person_only:")


def test_the_same_notice_is_not_posted_again(github: FakeGitHub, log: IssueLog) -> None:
    _show(github, log, "person_only", "person_only", plan=PERSON_ONLY)

    assert len(github.posted) == 1
    assert len(github.edits) == 1


def test_a_new_notice_after_an_edit_links_to_the_status_comment(
    github: FakeGitHub, log: IssueLog
) -> None:
    _show(github, log, "working")
    _show(github, log, "person_only", plan=PERSON_ONLY)

    (notice,) = notices(github)
    status_id = log.data.get("status_comment_id")
    assert f"{ISSUE.url}#issuecomment-{status_id}" in notice
    assert "uv add httpx" not in notice
    assert "uv add httpx" in github.status()
    assert str(log.data.get("notice")).startswith("person_only:")


def test_a_notice_after_an_edit_leaves_out_the_split_pieces(
    github: FakeGitHub, log: IssueLog
) -> None:
    _show(github, log, "working")
    _show(github, log, "split", plan="## Too large\n- Add the parser.\n")

    (notice,) = notices(github)
    assert "Add the parser" not in notice


def test_a_notice_still_goes_on_the_pull_request_with_the_first_status_comment(
    github: FakeGitHub, log: IssueLog
) -> None:
    log.set(pull_request={"number": 7, "url": "https://github.com/acme/widgets/pull/7"})

    publish(github, ISSUE, log, PLAN, "attention", "still broken")  # type: ignore[arg-type]

    (notice,) = [
        (number, body) for number, body in github.posted.values() if number == 7
    ]
    assert "Comment here with what to change" in notice[1]
    assert "still broken" in notice[1]
