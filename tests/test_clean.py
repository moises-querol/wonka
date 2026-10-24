from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from helpers import FakeGitHub

from wonka import cli
from wonka.workspace import LOG_VERSION, IssueWorkspace


def _folder(tmp_path: Path, number: int | str) -> Path:
    folder = tmp_path / "workspace" / "acme" / "widgets" / str(number)
    folder.mkdir(parents=True)
    return folder


def _log(folder: Path, pull_request: int | None = 7) -> None:
    data: dict[str, object] = {"version": LOG_VERSION, "status": "pr_open"}
    if pull_request is not None:
        data["pull_request"] = {"number": pull_request, "url": "https://example/pr"}
    (folder / "log.json").write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.parametrize(
    ("state", "deleted"), [("merged", True), ("closed", True), ("open", False)]
)
def test_clean_deletes_only_finished_pull_requests(
    tmp_path: Path,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
    state: str,
    deleted: bool,
) -> None:
    folder = _folder(tmp_path, 42)
    _log(folder)
    github.pull_request_states[7] = state

    assert cli.main(["clean"]) == 0

    assert folder.exists() is not deleted
    output = capsys.readouterr().out
    assert (str(folder) in output) is deleted
    if not deleted:
        assert "Nothing to delete." in output
    assert github.state_lookups == [("acme/widgets", 7)]


def test_clean_keeps_folders_without_a_usable_pull_request_log(
    tmp_path: Path, github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    folders = [_folder(tmp_path, number) for number in range(1, 6)]
    _log(folders[0], pull_request=None)
    (folders[2] / "log.json").write_text("not json", encoding="utf-8")
    (folders[3] / "log.json").write_text('{"version": 99}', encoding="utf-8")
    (folders[4] / "log.json").write_text("[]", encoding="utf-8")

    assert cli.main(["clean"]) == 0

    assert all(folder.exists() for folder in folders)
    assert github.state_lookups == []
    assert "Nothing to delete." in capsys.readouterr().out


def test_clean_looks_up_each_recorded_pull_request_once(
    tmp_path: Path, github: FakeGitHub
) -> None:
    for issue, pull_request in ((2, 8), (1, 7)):
        _log(_folder(tmp_path, issue), pull_request)

    assert cli.main(["clean"]) == 0

    assert github.state_lookups == [("acme/widgets", 7), ("acme/widgets", 8)]


def test_clean_preserves_a_busy_folder_and_continues(
    tmp_path: Path, github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    busy = _folder(tmp_path, 1)
    _log(busy)
    finished = _folder(tmp_path, 2)
    _log(finished, 8)
    github.pull_request_states.update({7: "merged", 8: "merged"})
    workspace = IssueWorkspace(busy)

    with workspace.lock():
        assert cli.main(["clean"]) == 0

    assert busy.exists()
    assert not finished.exists()
    output = capsys.readouterr().out
    assert f"{busy} is in use" in output
    assert str(finished) in output
    assert github.state_lookups == [("acme/widgets", 8)]


def test_clean_takes_over_a_stale_lock(
    tmp_path: Path,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    folder = _folder(tmp_path, 42)
    _log(folder)
    (folder / "run.lock").write_text("12345", encoding="utf-8")
    github.pull_request_states[7] = "closed"

    def no_such_process(process: int, signal: int) -> None:
        raise ProcessLookupError

    monkeypatch.setattr(os, "kill", no_such_process)

    assert cli.main(["clean"]) == 0

    assert not folder.exists()
    assert github.state_lookups == [("acme/widgets", 7)]


def test_clean_reports_an_empty_workspace(
    github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["clean"]) == 0

    assert capsys.readouterr().out == "Nothing to delete.\n"
    assert github.state_lookups == []


def test_clean_ignores_lessons_and_unrelated_entries(
    tmp_path: Path, github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    lessons = tmp_path / "workspace" / "acme" / "widgets" / "lessons"
    lessons.mkdir(parents=True)
    unrelated = _folder(tmp_path, "notes")
    numeric_file = tmp_path / "workspace" / "acme" / "widgets" / "42"
    numeric_file.write_text("not a folder", encoding="utf-8")

    assert cli.main(["clean"]) == 0

    assert lessons.exists()
    assert unrelated.exists()
    assert numeric_file.exists()
    assert github.state_lookups == []
    assert "Nothing to delete." in capsys.readouterr().out
