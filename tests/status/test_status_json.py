from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from helpers import PULL_REQUEST_URL, StoredPlan, write_log

from wonka import cli
from wonka.settings import workspace_store
from wonka.table import count as short_count
from wonka.workspace.log import LOG_VERSION

SETTINGS = {"profile": "default", "effort": None}
CHEAP = {"profile": "cheap", "effort": "low"}
CACHED = {
    "input_tokens": 1_000_000,
    "output_tokens": 20_000,
    "input_token_details": {"cache_read": 900_000, "cache_creation": 60_000},
}
UNCACHED = {"input_tokens": 5_000, "output_tokens": 300}


def _folder(tmp_path: Path, number: int) -> Path:
    folder = tmp_path / "workspace" / "acme" / "widgets" / str(number)
    folder.mkdir(parents=True)
    return folder


def _review(*met: bool) -> dict[str, object]:
    criteria = [
        {"criterion": f"c{n}", "met": ok, "evidence": ""} for n, ok in enumerate(met)
    ]
    return {
        "usage": {"model-b": UNCACHED},
        "settings": CHEAP,
        "requests": [{"seconds": 1}],
        "passed": all(met),
        "criteria": criteria,
    }


def _round(number: int, review: dict[str, object] | None) -> dict[str, object]:
    return {
        "round": number,
        "usage": {"model-a": CACHED},
        "settings": SETTINGS,
        "requests": [{"seconds": 1}, {"seconds": 2}],
        "tests": None,
        "review": review,
    }


def _merged_log() -> dict[str, object]:
    """A log whose plan call and two runs finished, and whose pull request merged."""
    return {
        "version": LOG_VERSION,
        "status": "merged",
        "updated_at": "2026-12-01T10:00:00+00:00",
        "pull_request": {"number": 7, "url": PULL_REQUEST_URL},
        "planning": [
            {
                "usage": {"model-a": UNCACHED},
                "settings": SETTINGS,
                "requests": [{"seconds": 3}],
                "started_at": "2026-12-01T09:00:00+00:00",
                "finished_at": "2026-12-01T09:01:30+00:00",
            }
        ],
        "runs": [
            {
                "run": 1,
                "started_at": "2026-12-01T09:02:00+00:00",
                "finished_at": "2026-12-01T09:12:00+00:00",
                "outcome": "published",
                "rounds": [
                    _round(1, _review(True, False)),
                    _round(2, _review(True, True)),
                ],
                "model_calls": [],
            },
            {
                "run": 2,
                "started_at": "2026-12-01T09:30:00+00:00",
                "finished_at": "2026-12-01T09:31:00+00:00",
                "outcome": "updated",
                "rounds": [],
                "model_calls": [],
            },
        ],
    }


def printed(capsys: pytest.CaptureFixture[str]) -> list[dict[str, object]]:
    return json.loads(capsys.readouterr().out)["issues"]


def test_json_sums_up_a_finished_issue(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_log(_folder(tmp_path, 4), _merged_log())

    assert cli.main(["status", "--all", "--json"]) == 0

    assert printed(capsys) == [
        {
            "issue": "acme/widgets#4",
            "status": "merged",
            "pull_request": PULL_REQUEST_URL,
            "updated_at": "2026-12-01T10:00:00+00:00",
            "tokens": {
                "input": 2 * 40_000 + 3 * 5_000,
                "cache_read": 2 * 900_000,
                "cache_write": 2 * 60_000,
                "output": 2 * 20_000 + 3 * 300,
            },
            "seconds": 90 + 600 + 60,
            "runs": 2,
            "rounds": 2,
            "steps": 1 + 2 * (2 + 1),
            "criteria": {"met": 2, "total": 2},
            "profiles": ["cheap", "default"],
        }
    ]


def test_json_says_when_the_last_pass_finished(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"last_pass": None, "issues": []}
    workspace_store().record_pass(datetime(2026, 12, 19, 17, 5, tzinfo=UTC))

    assert cli.main(["status", "--json"]) == 0

    said = json.loads(capsys.readouterr().out)
    assert said["last_pass"] == "2026-12-19T17:05:00+00:00"


def test_json_counts_the_tokens_the_table_shows(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_log(_folder(tmp_path, 4), _merged_log())

    assert cli.main(["status", "--all"]) == 0
    table = capsys.readouterr().out.splitlines()[1].split()
    assert cli.main(["status", "--all", "--json"]) == 0
    tokens = printed(capsys)[0]["tokens"]

    assert isinstance(tokens, dict)
    assert table[-4:] == [short_count(count) for count in tokens.values()]


def test_json_counts_only_the_finished_time_of_a_running_issue(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    log = {
        "version": LOG_VERSION,
        "status": "testing",
        "planning": [
            {
                "usage": {},
                "started_at": "2026-12-01T09:00:00+00:00",
                "finished_at": "2026-12-01T09:00:45+00:00",
            }
        ],
        "runs": [
            {
                "run": 1,
                "started_at": "2026-12-01T09:02:00+00:00",
                "finished_at": None,
                "outcome": None,
                "rounds": [_round(1, None)],
                "model_calls": [],
            }
        ],
    }
    write_log(_folder(tmp_path, 5), log)

    assert cli.main(["status", "--json"]) == 0

    [record] = printed(capsys)
    assert record["status"] == "testing"
    assert record["pull_request"] is None
    assert record["updated_at"] is None
    assert record["seconds"] == 45
    assert (record["runs"], record["rounds"], record["steps"]) == (1, 1, 2)
    assert record["criteria"] is None
    assert record["profiles"] == ["default"]


def test_json_leaves_out_finished_issues_unless_asked_for_all(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_log(_folder(tmp_path, 1), _merged_log())
    write_log(_folder(tmp_path, 2), {"version": LOG_VERSION, "status": "planned"})

    assert cli.main(["status", "--json"]) == 0
    assert [record["issue"] for record in printed(capsys)] == ["acme/widgets#2"]

    assert cli.main(["status", "--json", "--all"]) == 0
    assert [record["issue"] for record in printed(capsys)] == [
        "acme/widgets#1",
        "acme/widgets#2",
    ]


def test_json_reports_bad_logs_and_lists_the_others(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A plan without a log, as an interrupted first `plan` may leave.
    StoredPlan(_folder(tmp_path, 1)).write_text("## Summary\n")
    write_log(_folder(tmp_path, 2), {"version": 99, "status": "planned"})
    write_log(
        _folder(tmp_path, 3),
        {"version": LOG_VERSION, "status": "pr_open", "pull_request": 7},
    )
    write_log(_folder(tmp_path, 4), {"version": LOG_VERSION, "status": "planned"})

    assert cli.main(["status", "--json"]) == 0

    records = printed(capsys)
    assert records[0] == {"issue": "acme/widgets#1", "error": "log missing"}
    assert [set(record) for record in records[1:3]] == [{"issue", "error"}] * 2
    assert str(records[1]["error"]).startswith("log unreadable: ")
    assert "log version 99" in str(records[1]["error"])
    assert records[3]["issue"] == "acme/widgets#4"
    assert records[3]["runs"] == 0
