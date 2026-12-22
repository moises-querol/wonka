from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from helpers import PULL_REQUEST_URL, StoredPlan, corrupt_log, write_log

from wonka import cli
from wonka.git import IssueReference
from wonka.settings import workspace_store
from wonka.status.command import _ago
from wonka.store.sqlite import SQLiteStore
from wonka.table import count


def _folder(tmp_path: Path, number: int | str, repository: str = "widgets") -> Path:
    folder = tmp_path / "workspace" / "acme" / repository / str(number)
    folder.mkdir(parents=True)
    return folder


def _log(
    folder: Path,
    status: str = "planned",
    pull_request: bool = False,
    updated_at: str | None = None,
) -> None:
    data: dict[str, object] = {"status": status}
    if updated_at is not None:
        data["updated_at"] = updated_at
    if pull_request:
        data["pull_request"] = {"number": 7, "url": PULL_REQUEST_URL}
    write_log(folder, data)


def table(capsys: pytest.CaptureFixture[str]) -> list[list[str]]:
    """The printed table, each row split into its filled cells."""
    rows, _, _ = capsys.readouterr().out.partition("\n\n")
    return [re.split(r"\s{3,}", line) for line in rows.splitlines()]


def test_status_lists_every_issue_in_sorted_order(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    second = _folder(tmp_path, 9)
    first = _folder(tmp_path, 2)
    other = _folder(tmp_path, 3, "gadgets")
    _log(second, "pr_open", pull_request=True)
    _log(first)
    _log(other, "failed")

    assert cli.main(["status"]) == 0

    assert table(capsys) == [
        [
            "ISSUE",
            "STATUS",
            "PR",
            "UPDATED",
            "INPUT",
            "CACHE READ",
            "CACHE WRITE",
            "OUTPUT",
        ],
        ["acme/gadgets#3", "failed", "just now", "0", "0", "0", "0"],
        ["acme/widgets#2", "planned", "just now", "0", "0", "0", "0"],
        ["acme/widgets#9", "pr_open", PULL_REQUEST_URL, "just now", "0", "0", "0", "0"],
    ]


@pytest.mark.parametrize(
    ("minutes", "finished"), [(None, "never"), (3, "3 minutes ago"), (0, "just now")]
)
def test_status_ends_with_when_the_last_pass_finished(
    minutes: int | None, finished: str, capsys: pytest.CaptureFixture[str]
) -> None:
    if minutes is not None:
        ago = timedelta(minutes=minutes)
        workspace_store().record_pass(datetime.now(UTC) - ago)

    assert cli.main(["status"]) == 0

    last = capsys.readouterr().out.splitlines()[-1]
    assert last == f"Last `wonka work` pass finished: {finished}"


def test_status_aligns_its_columns_under_the_header(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    hour_ago = (datetime.now(UTC) - timedelta(hours=1, minutes=5)).isoformat()
    _log(_folder(tmp_path, 9), "pr_open", pull_request=True, updated_at=hour_ago)
    _log(_folder(tmp_path, 10), "planned")

    assert cli.main(["status"]) == 0

    header, *rows = capsys.readouterr().out.splitlines()
    names = (
        "STATUS",
        "PR",
        "UPDATED",
        "INPUT",
        "CACHE READ",
        "CACHE WRITE",
        "OUTPUT",
    )
    starts = [header.index(name) for name in names]
    assert rows[0] == (
        "acme/widgets#9".ljust(starts[0])
        + "pr_open".ljust(starts[1] - starts[0])
        + PULL_REQUEST_URL.ljust(starts[2] - starts[1])
        + "1 hour ago".ljust(starts[3] - starts[2])
        + "0".ljust(starts[4] - starts[3])
        + "0".ljust(starts[5] - starts[4])
        + "0".ljust(starts[6] - starts[5])
        + "0"
    )
    assert rows[1] == (
        "acme/widgets#10".ljust(starts[0])
        + "planned".ljust(starts[2] - starts[0])
        + "just now".ljust(starts[3] - starts[2])
        + "0".ljust(starts[4] - starts[3])
        + "0".ljust(starts[5] - starts[4])
        + "0".ljust(starts[6] - starts[5])
        + "0"
    )


def test_status_adds_up_the_tokens_of_every_model_request(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    usage = {"input_tokens": 1_000_000, "output_tokens": 200_000}
    log = {
        "status": "pr_open",
        "planning": [{"usage": {"model-a": usage}}],
        "runs": [
            {
                "run": 1,
                "rounds": [
                    {
                        "usage": {"model-a": usage, "model-b": usage},
                        "requests": [{"input": 999_999, "output": 999_999}],
                        "retries": 2,
                    },
                    {"review": {"usage": {"model-b": usage}}},
                ],
                "model_calls": [{"usage": {"model-c": {"input_tokens": 500}}}],
            }
        ],
    }
    folder = _folder(tmp_path, 4)
    write_log(folder, log)

    assert cli.main(["status"]) == 0

    assert table(capsys)[1] == [
        "acme/widgets#4",
        "pr_open",
        "just now",
        "4.0M",
        "0",
        "0",
        "800.0K",
    ]


def test_status_takes_cache_reads_and_writes_out_of_the_input(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cached = {
        "input_tokens": 1_000_000,
        "output_tokens": 20_000,
        "input_token_details": {"cache_read": 900_000, "cache_creation": 60_000},
    }
    uncached = {
        "input_tokens": 5_000,
        "output_tokens": 300,
        "input_token_details": {"cache_read": None},
    }
    log = {
        "status": "pr_open",
        "runs": [
            {"run": 1, "rounds": [{"usage": {"model-a": cached, "model-b": uncached}}]}
        ],
    }
    folder = _folder(tmp_path, 4)
    write_log(folder, log)

    assert cli.main(["status"]) == 0

    assert table(capsys)[1] == [
        "acme/widgets#4",
        "pr_open",
        "just now",
        "45.0K",
        "900.0K",
        "60.0K",
        "20.3K",
    ]


@pytest.mark.parametrize(
    ("tokens", "shown"), [(950, "950"), (12_345, "12.3K"), (11_660_000, "11.7M")]
)
def test_token_counts_are_shortened(tokens: int, shown: str) -> None:
    assert count(tokens) == shown


@pytest.mark.parametrize(
    ("seconds", "shown"),
    [
        (30, "just now"),
        (60, "1 minute ago"),
        (2 * 3600 + 59, "2 hours ago"),
        (3 * 86400, "3 days ago"),
    ],
)
def test_the_updated_column_says_how_long_ago(seconds: int, shown: str) -> None:
    now = datetime(2026, 10, 28, 12, tzinfo=UTC)

    assert _ago((now - timedelta(seconds=seconds)).isoformat(), now) == shown


def test_a_missing_or_bad_update_time_leaves_the_column_empty() -> None:
    now = datetime(2026, 10, 28, 12, tzinfo=UTC)

    assert _ago(None, now) == ""
    assert _ago("yesterday", now) == ""


def test_status_leaves_out_finished_issues_unless_asked_for_all(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _log(_folder(tmp_path, 1), "merged", pull_request=True)
    _log(_folder(tmp_path, 2), "closed", pull_request=True)
    _log(_folder(tmp_path, 3), "pr_open", pull_request=True)

    assert cli.main(["status"]) == 0
    assert table(capsys)[1:] == [
        ["acme/widgets#3", "pr_open", PULL_REQUEST_URL, "just now", "0", "0", "0", "0"]
    ]

    assert cli.main(["status", "--all"]) == 0
    assert table(capsys)[1:] == [
        ["acme/widgets#1", "merged", PULL_REQUEST_URL, "just now", "0", "0", "0", "0"],
        ["acme/widgets#2", "closed", PULL_REQUEST_URL, "just now", "0", "0", "0", "0"],
        ["acme/widgets#3", "pr_open", PULL_REQUEST_URL, "just now", "0", "0", "0", "0"],
    ]


def test_status_reads_the_logs_of_finished_issues_only_for_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _log(_folder(tmp_path, 1), "merged", pull_request=True)
    _log(_folder(tmp_path, 2), "closed", pull_request=True)
    _log(_folder(tmp_path, 3), "pr_open", pull_request=True)
    read: list[int] = []
    log = SQLiteStore.log

    def spy(self: SQLiteStore, issue: IssueReference) -> dict[str, object] | None:
        read.append(issue.number)
        return log(self, issue)

    monkeypatch.setattr(SQLiteStore, "log", spy)

    assert cli.main(["status"]) == 0
    assert read == [3]

    read.clear()
    assert cli.main(["status", "--json", "--all"]) == 0
    assert read == [1, 2, 3]


def test_status_reports_bad_logs_and_continues(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A plan without a log, as an interrupted first `plan` may leave.
    StoredPlan(_folder(tmp_path, 1)).write_text("## Summary\n")
    corrupt_log(_folder(tmp_path, 2))
    write_log(
        _folder(tmp_path, 3),
        {"status": "pr_open", "pull_request": {"number": 7}},
    )
    _log(_folder(tmp_path, 4), "planned")

    assert cli.main(["status"]) == 0

    assert table(capsys)[1:] == [
        ["acme/widgets#1", "log missing"],
        ["acme/widgets#2", "log unreadable"],
        ["acme/widgets#3", "log unreadable"],
        ["acme/widgets#4", "planned", "just now", "0", "0", "0", "0"],
    ]
