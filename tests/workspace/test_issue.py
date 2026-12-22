from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import cast, get_args

import pytest

from wonka.apply import rounds
from wonka.apply.recheck import RECHECK
from wonka.git import IssueReference
from wonka.workspace.budget import spent_tokens
from wonka.workspace.issue import (
    CAUSES,
    STATUS_MESSAGES,
    IssueLog,
    IssueWorkspace,
    record_times,
    tokens,
)
from wonka.workspace.log import (
    CodeStep,
    Log,
    PlannedProfile,
    Status,
    StepTimes,
)

ISSUE = IssueReference("acme", "widgets", 42)


def _log(tmp_path: Path) -> IssueLog:
    workspace = IssueWorkspace.for_issue(tmp_path, ISSUE)
    workspace.write_log(
        cast(Log, {"status": "new", "issue": {"number": 42}, "runs": []})
    )
    return IssueLog.load(workspace)


def test_each_issue_has_its_own_folder(tmp_path: Path) -> None:
    first = IssueWorkspace.for_issue(tmp_path, IssueReference("acme", "widgets", 1))
    second = IssueWorkspace.for_issue(tmp_path, IssueReference("acme", "widgets", 2))

    assert first.root == tmp_path / "acme" / "widgets" / "1"
    assert first.repository == first.root / "repo"
    assert first.repository != second.repository


def test_all_lists_the_issues_of_the_store_in_order(tmp_path: Path) -> None:
    for number in (10, 2):
        reference = IssueReference("acme", "widgets", number)
        IssueWorkspace.for_issue(tmp_path, reference).write_log(
            cast(Log, {"status": "new"})
        )
    # A folder the store knows nothing of is no issue.
    (tmp_path / "acme" / "widgets" / "12").mkdir(parents=True)

    found = list(IssueWorkspace.all(tmp_path, ISSUE.host))

    assert [workspace.issue.number for workspace in found] == [2, 10]
    assert found[0].root == tmp_path / "acme" / "widgets" / "2"


def test_log_round_trips_and_records_when_it_changed(tmp_path: Path) -> None:
    workspace = IssueWorkspace.for_issue(tmp_path, ISSUE)
    assert workspace.read_log() is None

    workspace.write_log(cast(Log, {"status": "planned"}))

    log = workspace.read_log()
    assert log is not None
    assert log.get("status") == "planned"
    assert log.get("updated_at")
    assert workspace.store.log(ISSUE) == log
    assert not workspace.root.exists()


def test_writing_a_log_untouched_keeps_its_time(tmp_path: Path) -> None:
    workspace = IssueWorkspace.for_issue(tmp_path, ISSUE)
    log = cast(Log, {"status": "new", "updated_at": "2020-01-01T00:00:00", "runs": []})

    workspace.write_log(log, touch=False)

    assert workspace.store.log(ISSUE) == log


def test_a_log_that_holds_its_time_moves_it_only_on_a_status_change(
    tmp_path: Path,
) -> None:
    log = _log(tmp_path)
    log.data["updated_at"] = "2020-01-01T00:00:00+00:00"
    log.touch = False

    log.set(branch="wonka/42-add-a-feature")
    with log.step("clone"):
        pass
    log.save()
    log.set(status="pr_open")
    moved = log.workspace.store.log(ISSUE)
    log.set(status="pr_open", branch="wonka/42-other")

    assert moved is not None
    assert moved["branch"] == "wonka/42-add-a-feature"
    assert str(moved["updated_at"]) > "2020-01-01T00:00:00+00:00"
    assert log.touch


def test_a_log_that_holds_its_time_keeps_it_through_bookkeeping(
    tmp_path: Path,
) -> None:
    log = _log(tmp_path)
    log.data["updated_at"] = "2020-01-01T00:00:00+00:00"
    log.data["status"] = "pr_open"
    log.touch = False

    log.set(branch="wonka/42-add-a-feature")
    with log.step("branch"):
        pass
    log.set(status="pr_open")
    log.settle_last_step()

    saved = log.workspace.store.log(ISSUE)
    assert saved is not None
    assert saved["branch"] == "wonka/42-add-a-feature"
    assert saved["updated_at"] == "2020-01-01T00:00:00+00:00"


def test_issue_log_writes_every_change_at_once(tmp_path: Path) -> None:
    log = _log(tmp_path)

    run = log.begin_run("plan")
    entry = log.begin_round("plan")
    entry["tool_calls"] = [{"tool": "read_file", "path": "app.py"}]
    log.save()

    saved = log.workspace.read_log()
    assert saved is not None
    assert saved.get("status") == "implementing"
    assert saved["runs"][0]["trigger"] == "plan"
    assert saved["runs"][0]["finished_at"] is None
    assert saved["runs"][0]["rounds"] == [
        {
            "round": 1,
            "input": "plan",
            "tool_calls": [{"tool": "read_file", "path": "app.py"}],
            "usage": {},
            "tests": None,
            "review": None,
        }
    ]

    log.finish_run("published", status="pr_open")

    saved = log.workspace.read_log()
    assert saved is not None
    assert saved.get("status") == "pr_open"
    assert saved["runs"][0]["outcome"] == "published"
    assert saved["runs"][0]["finished_at"]
    assert run["run"] == 1
    assert "planned" not in saved["runs"][0]


def test_a_code_step_is_a_row_under_the_run_under_way_and_not_in_the_log(
    tmp_path: Path,
) -> None:
    log = _log(tmp_path)

    def step(name: str) -> CodeStep:
        return {
            "step": name,
            "command": [name],
            "image": "python:3.13",
            "exit_code": None,
            "timed_out": False,
            "output_tail": "",
        }

    with log.code_step(step("install")):
        pass
    log.begin_run("plan")
    running = step("program")
    with log.code_step(running):
        assert log.workspace.store.code_steps(ISSUE)[-1] == (
            1,
            {**step("program"), "started_at": running.get("started_at")},
        )
        running["exit_code"] = 3
    log.finish_run("failed", status="failed")
    with pytest.raises(RuntimeError), log.code_step(step("module")):
        raise RuntimeError

    stored = log.workspace.store.code_steps(ISSUE)
    assert [(run, entry["step"]) for run, entry in stored] == [
        (None, "install"),
        (1, "program"),
        (None, "module"),
    ]
    assert stored[1][1] == running
    assert all("finished_at" in entry for _, entry in stored)
    saved = log.workspace.read_log()
    assert saved is not None
    assert "code_steps" not in saved


def test_begin_run_records_the_planned_profile_it_is_given(tmp_path: Path) -> None:
    log = _log(tmp_path)
    planned = PlannedProfile(
        plan_sha256="hash",
        type="feat",
        size="S",
        steps=1,
        named=["feature.py"],
        created=["feature.py"],
        modules=[],
        documentation=False,
    )

    log.begin_run("plan", planned=planned)

    saved = log.workspace.read_log()
    assert saved is not None
    assert saved["runs"][0].get("planned") == planned


def test_runs_and_rounds_are_numbered_in_order(tmp_path: Path) -> None:
    log = _log(tmp_path)
    log.begin_run("plan")
    log.begin_round("plan")
    second_round = log.begin_round("test_failures")
    log.finish_run("failed", status="failed")

    second_run = log.begin_run("resume")

    assert second_round["round"] == 2
    assert second_run["run"] == 2
    assert second_run["rounds"] == []


def test_every_status_has_a_log_message() -> None:
    assert set(STATUS_MESSAGES) == set(get_args(Status))


def test_every_reason_for_a_run_or_round_has_plain_words() -> None:
    reasons = {
        *rounds._REASONS,
        rounds.CONFLICTS_CHECK,
        rounds.MERGE_QUEUE_CHECK,
        RECHECK,
    }

    assert set(CAUSES) == reasons


def test_steps_are_logged_as_sentences(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG", logger="wonka.workspace.issue")
    log = _log(tmp_path)

    log.begin_run("ci_failures")
    log.begin_round("ci_failures")
    log.finish_run("published", status="pr_open")

    assert caplog.messages == [
        "Started run 1 because of failed CI checks",
        "Started round 1 because of failed CI checks",
        "Started implementing the changes",
        "Finished run 1 with the outcome published",
        "Marked the issue as having an open pull request",
    ]


def test_a_round_no_agent_works_in_does_not_say_it_implements(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", logger="wonka.workspace.issue")
    log = _log(tmp_path)
    log.begin_run("conflicts")
    caplog.clear()

    log.begin_round(rounds.CONFLICTS_CHECK, by_agent=False)

    assert caplog.messages == ["Started round 1 because of resolved conflicts to check"]
    assert log.data.get("status") == "implementing"
    assert log.data.get("last_step", {}).get("step") == "implementing"


def test_tokens_are_summed_by_kind_and_every_kind_is_spent() -> None:
    cached = {
        "input_tokens": 1000,
        "output_tokens": 200,
        "input_token_details": {"cache_read": 600, "cache_creation": 100},
    }
    uncached = {
        "input_tokens": 5,
        "output_tokens": 3,
        "input_token_details": {"cache_read": None},
    }
    usage = {"model-a": cached, "model-b": [uncached]}

    assert tokens(usage) == Counter(
        input=305, cache_read=600, cache_creation=100, output=203
    )
    assert spent_tokens(usage) == 1208


def test_a_step_records_its_finish_when_it_returns_or_raises() -> None:
    saved: list[StepTimes] = []
    returned: StepTimes = {}
    raised: StepTimes = {}

    with record_times(returned, lambda: saved.append(returned.copy())):
        pass
    with pytest.raises(ValueError, match="failed"), record_times(raised, lambda: None):
        raise ValueError("the model failed")

    assert saved == [
        {"started_at": "2026-01-01T00:00:00+00:00"},
        {
            "started_at": "2026-01-01T00:00:00+00:00",
            "finished_at": "2026-01-01T00:00:01+00:00",
        },
    ]
    assert raised == {
        "started_at": "2026-01-01T00:00:02+00:00",
        "finished_at": "2026-01-01T00:00:03+00:00",
    }


def test_a_step_a_call_died_in_keeps_its_start_and_no_finish() -> None:
    entry: StepTimes = {}

    with pytest.raises(KeyboardInterrupt), record_times(entry, lambda: None):
        raise KeyboardInterrupt

    assert entry == {"started_at": "2026-01-01T00:00:00+00:00"}


def test_cache_writes_reported_by_lifetime_count_as_cache_writes() -> None:
    usage = {
        "input_tokens": 1000,
        "output_tokens": 1,
        "input_token_details": {
            "cache_read": 600,
            # LangChain leaves the total at 0 when it has the split.
            "cache_creation": 0,
            "ephemeral_5m_input_tokens": 30,
            "ephemeral_1h_input_tokens": 70,
        },
    }

    assert tokens(usage) == Counter(
        input=300, cache_read=600, cache_creation=100, output=1
    )
