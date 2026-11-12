from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import cast

import pytest

from wonka.git import IssueReference
from wonka.workspace.budget import spent_tokens
from wonka.workspace.issue import IssueLog, IssueWorkspace, record_times, tokens
from wonka.workspace.log import LOG_VERSION, Log, PlannedProfile, StepTimes


def _log(tmp_path: Path) -> IssueLog:
    workspace = IssueWorkspace(tmp_path)
    workspace.write_log(
        cast(Log, {"version": LOG_VERSION, "issue": {"number": 42}, "runs": []})
    )
    return IssueLog.load(workspace)


def test_each_issue_has_its_own_folder(tmp_path: Path) -> None:
    first = IssueWorkspace.for_issue(tmp_path, IssueReference("acme", "widgets", 1))
    second = IssueWorkspace.for_issue(tmp_path, IssueReference("acme", "widgets", 2))

    assert first.root == tmp_path / "acme" / "widgets" / "1"
    assert first.repository == first.root / "repo"
    assert first.plan == first.root / "plan.md"
    assert first.repository != second.repository


def test_all_finds_only_numeric_issue_folders_in_path_order(tmp_path: Path) -> None:
    expected = [tmp_path / "acme" / "widgets" / str(number) for number in (2, 10)]
    for path in reversed(expected):
        path.mkdir(parents=True)
    (tmp_path / "acme" / "widgets" / "lessons").mkdir()
    (tmp_path / "acme" / "widgets" / "notes").mkdir()
    (tmp_path / "acme" / "other").mkdir()
    (tmp_path / "acme" / "widgets" / "12").write_text("file", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (tmp_path / "acme" / "widgets" / "13").symlink_to(outside)

    assert [workspace.root for workspace in IssueWorkspace.all(tmp_path)] == expected


def test_log_round_trips_and_records_when_it_changed(tmp_path: Path) -> None:
    workspace = IssueWorkspace(tmp_path / "issue")
    workspace.root.mkdir()
    assert workspace.read_log() is None

    workspace.write_log(cast(Log, {"version": LOG_VERSION, "status": "planned"}))

    log = workspace.read_log()
    assert log is not None
    assert log.get("status") == "planned"
    assert log.get("updated_at")
    assert json.loads(workspace.log.read_text(encoding="utf-8")) == log
    assert list(workspace.root.iterdir()) == [workspace.log]


def test_log_of_another_version_is_rejected(tmp_path: Path) -> None:
    workspace = IssueWorkspace(tmp_path)
    workspace.log.write_text('{"version": 99}', encoding="utf-8")

    with pytest.raises(ValueError, match="log version 99"):
        workspace.read_log()


@pytest.mark.parametrize("contents", ["[]", '"text"', "null", "42"])
def test_log_that_is_not_an_object_is_rejected(tmp_path: Path, contents: str) -> None:
    workspace = IssueWorkspace(tmp_path)
    workspace.log.write_text(contents, encoding="utf-8")

    with pytest.raises(ValueError, match="JSON object"):
        workspace.read_log()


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
