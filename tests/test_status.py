from __future__ import annotations

import json
from pathlib import Path

import pytest
from helpers import PULL_REQUEST_URL

from wonka import cli, models
from wonka.workspace import LOG_VERSION


def _folder(tmp_path: Path, number: int | str, repository: str = "widgets") -> Path:
    folder = tmp_path / "workspace" / "acme" / repository / str(number)
    folder.mkdir(parents=True)
    return folder


def _log(folder: Path, status: str = "planned", pull_request: bool = False) -> None:
    data: dict[str, object] = {"version": LOG_VERSION, "status": status}
    if pull_request:
        data["pull_request"] = {"number": 7, "url": PULL_REQUEST_URL}
    (folder / "log.json").write_text(json.dumps(data), encoding="utf-8")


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

    assert capsys.readouterr().out.splitlines() == [
        "acme/gadgets#3 failed",
        "acme/widgets#2 planned",
        f"acme/widgets#9 pr_open {PULL_REQUEST_URL}",
    ]


def test_status_leaves_out_finished_issues_unless_asked_for_all(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _log(_folder(tmp_path, 1), "merged", pull_request=True)
    _log(_folder(tmp_path, 2), "closed", pull_request=True)
    _log(_folder(tmp_path, 3), "pr_open", pull_request=True)

    assert cli.main(["status"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"acme/widgets#3 pr_open {PULL_REQUEST_URL}"
    ]

    assert cli.main(["status", "--all"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"acme/widgets#1 merged {PULL_REQUEST_URL}",
        f"acme/widgets#2 closed {PULL_REQUEST_URL}",
        f"acme/widgets#3 pr_open {PULL_REQUEST_URL}",
    ]


def test_status_reports_bad_logs_and_continues(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _folder(tmp_path, 1)
    malformed = _folder(tmp_path, 2)
    incomplete = _folder(tmp_path, 3)
    malformed_pr = _folder(tmp_path, 4)
    missing_url = _folder(tmp_path, 5)
    valid = _folder(tmp_path, 6)
    (malformed / "log.json").write_text("not json", encoding="utf-8")
    (incomplete / "log.json").write_text(
        json.dumps({"version": LOG_VERSION}), encoding="utf-8"
    )
    (malformed_pr / "log.json").write_text(
        json.dumps({"version": LOG_VERSION, "status": "pr_open", "pull_request": 7}),
        encoding="utf-8",
    )
    (missing_url / "log.json").write_text(
        json.dumps(
            {"version": LOG_VERSION, "status": "pr_open", "pull_request": {"number": 7}}
        ),
        encoding="utf-8",
    )
    _log(valid, "planned")

    assert cli.main(["status"]) == 0

    assert capsys.readouterr().out.splitlines() == [
        "acme/widgets#1 log.json missing",
        "acme/widgets#2 log.json unreadable",
        "acme/widgets#3 log.json unreadable",
        "acme/widgets#4 log.json unreadable",
        "acme/widgets#5 log.json unreadable",
        "acme/widgets#6 planned",
    ]


def test_status_uses_no_github_or_model_operation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _log(_folder(tmp_path, 42))
    monkeypatch.delenv("OPENAI_API_KEY")
    monkeypatch.setattr(cli, "load_dotenv", lambda *args: None)

    def unexpected(*args: object) -> None:
        raise AssertionError("status must remain local")

    monkeypatch.setattr(models.ModelFactory, "create", unexpected)
    monkeypatch.setattr(cli, "model_settings", unexpected)

    assert cli.main(["status"]) == 0
