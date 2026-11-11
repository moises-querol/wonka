from __future__ import annotations

import fcntl
import json
import multiprocessing
import os
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest

from wonka import workspace as workspace_module
from wonka.git import IssueReference
from wonka.workspace import (
    LOG_VERSION,
    IssueLog,
    IssueWorkspace,
    Log,
    PlannedProfile,
    StepTimes,
    audit_log,
    daily_tokens_spent,
    lock_held,
    record_daily_tokens,
    record_times,
    repository_places,
    spent_tokens,
    tokens,
)

if TYPE_CHECKING:
    from multiprocessing.queues import Queue
    from multiprocessing.synchronize import Event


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


def test_lock_is_released_after_use(tmp_path: Path) -> None:
    workspace = IssueWorkspace(tmp_path / "issue")

    with workspace.lock():
        assert (workspace.root / "run.lock").read_text() == str(os.getpid())

    assert not (workspace.root / "run.lock").exists()


def test_lock_enters_despite_an_empty_lock_file(tmp_path: Path) -> None:
    """An empty lock file is a leftover, not another process's claim."""
    workspace = IssueWorkspace(tmp_path / "issue")
    workspace.root.mkdir()
    (workspace.root / "run.lock").touch()

    with workspace.lock():
        recorded = (workspace.root / "run.lock").read_text(encoding="utf-8")
        assert recorded == str(os.getpid())


def test_lock_refuses_a_second_holder(tmp_path: Path) -> None:
    workspace = IssueWorkspace(tmp_path)

    with (
        workspace.lock(),
        pytest.raises(ValueError, match=rf"Another wonka process \({os.getpid()}\)"),
        workspace.lock(),
    ):
        pass

    assert not (workspace.root / "run.lock").exists()


def test_lock_names_no_holder_it_cannot_read(tmp_path: Path) -> None:
    """A holder writes its pid after the flock, so a refuser may find none."""
    descriptor = os.open(tmp_path / "run.lock", os.O_CREAT | os.O_WRONLY)
    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        with (
            pytest.raises(ValueError, match="Another wonka process") as refused,
            IssueWorkspace(tmp_path).lock(),
        ):
            pass
    finally:
        os.close(descriptor)

    assert str(refused.value) == "Another wonka process is working on this issue."


@pytest.fixture
def leftover_lock(tmp_path: Path) -> None:
    """Leave a lock file, with no flock on it, as a dead holder would."""
    (tmp_path / "run.lock").write_text("12345", encoding="utf-8")


@pytest.mark.usefixtures("leftover_lock")
def test_lock_left_by_a_dead_process_is_taken_over(tmp_path: Path) -> None:
    workspace = IssueWorkspace(tmp_path)

    with workspace.lock():
        assert (tmp_path / "run.lock").read_text() == str(os.getpid())


# How long a racer waits for the others, so a process that died fails the test.
_RACE_TIMEOUT_SECONDS = 30
# How many processes race for one lock.
_RACERS = 3


def _race_for_lock(
    root: str, start: Event, release: Event, outcomes: Queue[str]
) -> None:
    """Try to hold an issue's lock once every process starts, then say how it went.

    A process that enters keeps the lock until `release`, so the others attempt
    it while it is held, as the commands of a real race do.
    """
    start.wait(_RACE_TIMEOUT_SECONDS)
    try:
        with IssueWorkspace(Path(root)).lock():
            outcomes.put("entered")
            release.wait(_RACE_TIMEOUT_SECONDS)
    except ValueError:
        outcomes.put("refused")


@pytest.mark.parametrize("leftover", [True, False], ids=["stale lock", "no lock"])
def test_exactly_one_process_enters_a_lock_they_all_race_for(
    tmp_path: Path, leftover: bool
) -> None:
    folder = tmp_path / "issue"
    folder.mkdir()
    if leftover:
        (folder / "run.lock").write_text("12345", encoding="utf-8")
    context = multiprocessing.get_context("spawn")
    start, release, outcomes = context.Event(), context.Event(), context.Queue()
    racers = [
        context.Process(
            target=_race_for_lock,
            args=(str(folder), start, release, outcomes),
            daemon=True,
        )
        for _ in range(_RACERS)
    ]

    for racer in racers:
        racer.start()
    start.set()
    results = [outcomes.get(timeout=_RACE_TIMEOUT_SECONDS) for _ in racers]
    release.set()
    for racer in racers:
        racer.join(_RACE_TIMEOUT_SECONDS)

    assert sorted(results) == ["entered", *["refused"] * (_RACERS - 1)]
    assert [racer.exitcode for racer in racers] == [0] * _RACERS
    assert not (folder / "run.lock").exists()


def _hold_a_place(base: str, reserved: Event) -> None:
    """Reserve a place for an issue, say so, and keep it until killed."""
    with repository_places(Path(base), "acme/widgets") as places:
        places.reserve(IssueReference("acme", "widgets", 42))
    reserved.set()
    while True:
        reserved.wait(_RACE_TIMEOUT_SECONDS)


def test_a_place_counts_until_its_holder_is_killed(tmp_path: Path) -> None:
    context = multiprocessing.get_context("spawn")
    reserved = context.Event()
    holder = context.Process(
        target=_hold_a_place, args=(str(tmp_path), reserved), daemon=True
    )
    holder.start()
    assert reserved.wait(_RACE_TIMEOUT_SECONDS)

    with repository_places(tmp_path, "acme/widgets") as places:
        assert places.held() == ["https://github.com/acme/widgets/issues/42"]

    holder.kill()
    holder.join(_RACE_TIMEOUT_SECONDS)

    with repository_places(tmp_path, "acme/widgets") as places:
        assert places.held() == []
    assert list((tmp_path / "acme" / "widgets" / "reservations").iterdir()) == []


def test_a_released_place_no_longer_counts(tmp_path: Path) -> None:
    with repository_places(tmp_path, "acme/widgets") as places:
        first = places.reserve(IssueReference("acme", "widgets", 42))
        places.reserve(IssueReference("acme", "widgets", 43)).release()
        assert places.held() == ["https://github.com/acme/widgets/issues/42"]
        first.release()
        assert places.held() == []


def test_lock_held_is_true_while_its_process_runs(tmp_path: Path) -> None:
    workspace = IssueWorkspace(tmp_path)

    with workspace.lock():
        assert lock_held(tmp_path) is True

    assert lock_held(tmp_path) is False


@pytest.mark.usefixtures("leftover_lock")
def test_lock_held_is_false_for_a_process_that_died(tmp_path: Path) -> None:
    assert lock_held(tmp_path) is False


@pytest.mark.parametrize("contents", [None, "", "not a process"])
def test_lock_held_is_false_for_a_file_no_process_holds(
    tmp_path: Path, contents: str | None
) -> None:
    if contents is not None:
        (tmp_path / "run.lock").write_text(contents, encoding="utf-8")

    assert lock_held(tmp_path) is False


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


def test_daily_tokens_accumulate_in_one_file_shared_by_its_repository(
    tmp_path: Path,
) -> None:
    workspace = IssueWorkspace.for_issue(
        tmp_path, IssueReference("acme", "widgets", 42)
    )
    workspace.root.mkdir(parents=True)
    assert daily_tokens_spent(workspace, "acme/widgets") == 0

    record_daily_tokens(workspace, "acme/widgets", 120)
    record_daily_tokens(workspace, "acme/widgets", 30)

    assert daily_tokens_spent(workspace, "acme/widgets") == 150
    assert daily_tokens_spent(workspace, "other/gadgets") == 0
    budget = workspace.budget("acme/widgets")
    assert json.loads(budget.read_text(encoding="utf-8"))["tokens"] == 150

    restarted = IssueWorkspace.for_issue(
        tmp_path, IssueReference("acme", "widgets", 43)
    )
    assert daily_tokens_spent(restarted, "acme/widgets") == 150


def test_a_new_utc_day_starts_the_daily_total_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    day = ["2026-01-01"]
    monkeypatch.setattr(workspace_module, "_today", lambda: day[0])
    workspace = IssueWorkspace.for_issue(
        tmp_path, IssueReference("acme", "widgets", 42)
    )
    record_daily_tokens(workspace, "acme/widgets", 100)
    assert daily_tokens_spent(workspace, "acme/widgets") == 100

    day[0] = "2026-01-02"

    assert daily_tokens_spent(workspace, "acme/widgets") == 0
    record_daily_tokens(workspace, "acme/widgets", 25)
    assert daily_tokens_spent(workspace, "acme/widgets") == 25
    saved = json.loads(workspace.budget("acme/widgets").read_text(encoding="utf-8"))
    assert saved == {"day": "2026-01-02", "tokens": 25}


def test_only_the_latest_review_keeps_its_met_verdicts_in_the_audit_log() -> None:
    def review(*verdicts: tuple[str, bool]) -> dict[str, object]:
        return {
            "tool_calls": [],
            "criteria": [
                {"criterion": name, "met": met, "evidence": "seen"}
                for name, met in verdicts
            ],
            "passed": all(met for _, met in verdicts),
        }

    log = cast(
        Log,
        {
            "runs": [
                {
                    "run": 1,
                    "trigger": "plan",
                    "rounds": [
                        {
                            "round": 1,
                            "review": review(("Docs", False), ("Tests", True)),
                        },
                        {"round": 2, "review": None},
                    ],
                    "refactor": {
                        "round": "refactor",
                        "outcome": "applied",
                        "review": review(("Docs", True), ("Tests", True)),
                    },
                }
            ]
        },
    )

    rounds = json.loads(audit_log(log))["rounds"]

    assert [item.get("review", {}).get("criteria") for item in rounds] == [
        [{"criterion": "Docs", "met": False, "evidence": "seen"}],
        None,
        [
            {"criterion": "Docs", "met": True, "evidence": "seen"},
            {"criterion": "Tests", "met": True, "evidence": "seen"},
        ],
    ]


def test_audit_log_drops_the_oldest_rounds_when_it_is_too_long() -> None:
    log = cast(
        Log,
        {
            "runs": [
                {
                    "run": 1,
                    "trigger": "plan",
                    "rounds": [
                        {"round": number, "input": "plan", "report": "x" * 400}
                        for number in (1, 2, 3)
                    ],
                },
                {"run": 2, "trigger": "resume", "rounds": []},
            ]
        },
    )

    assert audit_log(cast(Log, {"runs": []})) == ""
    assert len(json.loads(audit_log(log))["rounds"]) == 3

    trimmed = json.loads(audit_log(log, max_chars=1200))
    assert trimmed["earlier_rounds_omitted"] == 1
    assert [item["round"] for item in trimmed["rounds"]] == [2, 3]

    latest = json.loads(audit_log(log, max_chars=10))
    assert [item["round"] for item in latest["rounds"]] == [3]
    assert "usage" not in latest["rounds"][0]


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


def test_the_audit_log_carries_no_step_times() -> None:
    times = {"started_at": "t0", "finished_at": "t1"}
    log = cast(
        Log,
        {
            "runs": [
                {
                    "run": 1,
                    "trigger": "conflicts",
                    **times,
                    "rebase": [
                        {
                            "commit": "abc",
                            "subject": "feat: x",
                            "files": ["a.py"],
                            "attempt": 1,
                            "tool_calls": [],
                            "report": "Merged.",
                            "resolved": True,
                            **times,
                        }
                    ],
                    "rounds": [
                        {
                            "round": 1,
                            "input": "plan",
                            "tool_calls": [],
                            "report": "Done.",
                            "tests": {"exit_code": 0, "output_tail": "", **times},
                            "review": {
                                "tool_calls": [],
                                "criteria": [],
                                "passed": True,
                                **times,
                            },
                            **times,
                        }
                    ],
                    "refactor": {
                        "round": "refactor",
                        "input": "refactor",
                        "outcome": "nothing",
                        "tests": None,
                        "review": None,
                        **times,
                    },
                    "model_calls": [{"purpose": "commit", **times}],
                }
            ]
        },
    )

    history = audit_log(log)

    assert "_at" not in history
    assert json.loads(history)["rounds"][1]["tests"] == {
        "exit_code": 0,
        "output_tail": "",
    }


def test_the_audit_log_leaves_out_each_agent_s_model_requests() -> None:
    measured = {"requests": [{"input": 5, "seconds": 1.0}], "retries": 1}
    log = cast(
        Log,
        {
            "runs": [
                {
                    "run": 1,
                    "trigger": "plan",
                    "rounds": [
                        {
                            "round": 1,
                            **measured,
                            "review": {
                                "tool_calls": [],
                                "criteria": [],
                                "passed": True,
                                **measured,
                            },
                        },
                    ],
                }
            ]
        },
    )

    history = audit_log(log)

    assert '"round": 1' in history
    assert "requests" not in history
    assert "retries" not in history
