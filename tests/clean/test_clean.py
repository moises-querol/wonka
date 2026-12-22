from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from fake_github import FakeGitHub
from helpers import (
    FakePodman,
    StoredPlan,
    configure,
    container,
    messages,
    read_log,
    stamped,
    write_log,
)

from wonka import cli
from wonka.clean import command
from wonka.git import AppError, GitError, PullRequestFile
from wonka.settings import workspace_store
from wonka.store.sqlite import SQLiteStore
from wonka.workspace.log import LOG_VERSION


def _folder(tmp_path: Path, number: int | str) -> Path:
    """An issue folder with a clone in it."""
    folder = tmp_path / "workspace" / "acme" / "widgets" / str(number)
    (folder / "repo").mkdir(parents=True)
    StoredPlan(folder).write_text("## Summary\n")
    return folder


def _status(folder: Path) -> str:
    return read_log(folder)["status"]


def _log(folder: Path, pull_request: int | None = 7) -> None:
    data: dict[str, object] = {
        "version": LOG_VERSION,
        "repository": "acme/widgets",
        "status": "pr_open",
    }
    if pull_request is not None:
        data["pull_request"] = {"number": pull_request, "url": "https://example/pr"}
    write_log(folder, data)


def test_clean_removes_a_leftover_container_before_it_cleans_issues(
    tmp_path: Path,
    fake_podman: FakePodman,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[toolchains.python]\nimage = "wonka-python"\n')
    fake_podman.containers = [container("abc", "acme/widgets/42")]
    _log(_folder(tmp_path, 42))

    assert cli.main(["clean"]) == 0

    assert len(fake_podman.listings) == 1
    assert fake_podman.removed == ["abc"]
    assert "Removed leftover container abc of issue acme/widgets/42" in messages(
        capsys.readouterr().out
    )


def test_clean_pulls_every_tag_of_the_configured_and_shipped_images(
    fake_podman: FakePodman, capsys: pytest.CaptureFixture[str]
) -> None:
    configure(
        '[toolchains.python]\nimage = "registry.example.com/uv:debian"\n'
        '[repositories."acme/widgets"]\nimage = "registry.example.com/tools:1"\n'
    )
    fake_podman.images = [
        "docker.io/library/golang:1.24",
        "docker.io/library/node:lts",
        "ghcr.io/astral-sh/uv:debian",
        "registry.example.com/tools:2",
        "registry.example.com/uv:debian",
    ]
    fake_podman.pull_fails = {"docker.io/library/golang:1.24"}

    assert cli.main(["clean"]) == 0

    assert fake_podman.pulled == [
        "docker.io/library/golang:1.24",
        "docker.io/library/node:lts",
        "registry.example.com/tools:2",
        "registry.example.com/uv:debian",
    ]
    assert (
        "WARNING podman could not pull docker.io/library/golang:1.24"
        in capsys.readouterr().out
    )


def test_clean_goes_on_when_podman_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def missing(arguments: list[str], **kwargs: object) -> object:
        raise FileNotFoundError(arguments[0])

    monkeypatch.setattr(subprocess, "run", missing)

    assert cli.main(["clean"]) == 0


@pytest.mark.parametrize(
    ("state", "deleted"), [("merged", True), ("closed", True), ("open", False)]
)
def test_clean_deletes_only_the_folder_of_finished_pull_requests(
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
    assert StoredPlan(folder).exists()
    assert _status(folder) == (state if deleted else "pr_open")
    output = capsys.readouterr().out
    assert (f"{folder}\n" in output) is deleted
    if not deleted:
        assert "Nothing to delete." in output
    assert github.state_lookups == [("acme/widgets", 7)]


def test_clean_deletes_the_clones_a_plan_read_across_repositories(
    tmp_path: Path, github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = _folder(tmp_path, 42)
    (folder / "candidates" / "acme" / "gadgets").mkdir(parents=True)
    _log(folder)
    github.pull_request_states[7] = "merged"

    assert cli.main(["clean"]) == 0

    assert not folder.exists()
    assert StoredPlan(folder).exists()
    # The issue the merge left open is closed, as `apply` closes it.
    assert stamped(capsys.readouterr().out) == [
        "INFO acme/widgets#42 Marked the issue as merged",
        "INFO acme/widgets#42 Closed the issue, which the merge left open: "
        "https://github.com/acme/widgets/issues/42",
        f"INFO acme/widgets#42 Deleted folder {folder}",
    ]


def test_a_cleaned_issue_is_not_looked_up_again_and_shows_how_it_ended(
    tmp_path: Path, github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = _folder(tmp_path, 42)
    _log(folder)
    github.pull_request_states[7] = "merged"
    assert cli.main(["clean"]) == 0
    capsys.readouterr()

    assert cli.main(["clean"]) == 0
    assert cli.main(["status", "--all"]) == 0

    assert github.state_lookups == [("acme/widgets", 7)]
    assert github.file_lookups == [("acme/widgets", 7)]
    output = capsys.readouterr().out.splitlines()
    assert stamped(output[0]) == ["INFO Nothing to delete."]
    assert output[2].split()[:3] == ["acme/widgets#42", "merged", "https://example/pr"]


def test_clean_keeps_the_time_of_the_last_update(
    tmp_path: Path, github: FakeGitHub
) -> None:
    configure("[retention]\nrecord_days = 100000\n")
    folder = _folder(tmp_path, 42)
    _log(folder)
    data = read_log(folder)
    data["updated_at"] = "2026-10-01T12:00:00+00:00"
    write_log(folder, data)
    github.pull_request_states[7] = "merged"
    github.pull_request_file_list = (PullRequestFile("src/app.py", "added", 3, 0),)

    assert cli.main(["clean"]) == 0

    data = read_log(folder)
    assert data["status"] == "merged"
    assert data["updated_at"] == "2026-10-01T12:00:00+00:00"
    assert data["merged"] == {
        "changed": ["src/app.py"],
        "added": ["src/app.py"],
        "modules": [],
        "documentation": False,
        "additions": 3,
        "deletions": 0,
    }
    assert not (folder / "repo").exists()


def test_a_failed_files_read_after_a_merge_keeps_the_clone_for_the_next_clean(
    tmp_path: Path, github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = _folder(tmp_path, 42)
    _log(folder)
    github.pull_request_states[7] = "merged"
    github.file_error = GitError("gh failed: HTTP 403")
    capsys.readouterr()

    assert cli.main(["clean"]) == 0

    assert (folder / "repo").exists()
    assert _status(folder) == "pr_open"
    assert (
        "WARNING acme/widgets#42 Could not read the merged pull request's files"
        in capsys.readouterr().out
    )

    github.file_error = None
    github.pull_request_file_list = (PullRequestFile("feature.py", "added", 2, 0),)

    assert cli.main(["clean"]) == 0

    assert not folder.exists()
    data = read_log(folder)
    assert data["status"] == "merged"
    assert data["merged"]["changed"] == ["feature.py"]
    assert github.file_lookups == [("acme/widgets", 7)] * 2


@pytest.mark.parametrize(
    "error", [AppError("The GitHub App is not installed"), GitError("HTTP 502")]
)
def test_a_failed_state_lookup_keeps_that_clone_and_cleans_the_others(
    tmp_path: Path,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
    error: Exception,
) -> None:
    unreadable = _folder(tmp_path, 1)
    _log(unreadable)
    finished = _folder(tmp_path, 2)
    _log(finished, 8)
    github.state_errors[7] = error
    github.pull_request_states[8] = "closed"

    assert cli.main(["clean"]) == 0

    assert (unreadable / "repo").exists()
    assert _status(unreadable) == "pr_open"
    assert not finished.exists()
    assert stamped(capsys.readouterr().out) == [
        f"WARNING acme/widgets#1 Could not read the pull request: {error}",
        "INFO acme/widgets#2 Marked the issue as closed without a merge",
        f"INFO acme/widgets#2 Deleted folder {finished}",
    ]


@pytest.mark.parametrize("cleaned_before", [False, True])
def test_purge_deletes_the_whole_folder_of_finished_pull_requests(
    tmp_path: Path,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
    cleaned_before: bool,
) -> None:
    finished = _folder(tmp_path, 42)
    _log(finished)
    open_one = _folder(tmp_path, 43)
    _log(open_one, 8)
    github.pull_request_states[7] = "closed"
    if cleaned_before:
        assert cli.main(["clean"]) == 0
    capsys.readouterr()

    assert cli.main(["clean", "--purge"]) == 0

    assert not finished.exists()
    assert read_log(finished) is None
    assert not StoredPlan(finished).exists()
    assert (open_one / "repo").exists()
    assert StoredPlan(open_one).exists()
    deleted = [
        line for line in stamped(capsys.readouterr().out) if line.startswith("INFO")
    ]
    folder_line = f"INFO acme/widgets#42 Deleted folder {finished}"
    assert (folder_line in deleted) is not cleaned_before
    assert deleted[-1] == (
        "INFO acme/widgets#42 Forgot the log and plan of "
        "https://github.com/acme/widgets/issues/42"
    )
    assert cli.main(["status", "--all"]) == 0
    assert "acme/widgets#42" not in capsys.readouterr().out
    lookups = [("acme/widgets", 7), ("acme/widgets", 8)]
    assert github.state_lookups == lookups + ([("acme/widgets", 8)] * cleaned_before)


def test_clean_keeps_folders_without_a_usable_pull_request_log(
    tmp_path: Path, github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    folders = [_folder(tmp_path, number) for number in range(1, 6)]
    _log(folders[0], pull_request=None)
    write_log(folders[2], {"version": LOG_VERSION, "pull_request": "none"})
    write_log(folders[3], {"version": 99, "pull_request": {"number": 7}})
    write_log(folders[4], {"version": LOG_VERSION, "pull_request": {}})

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
    with StoredPlan(busy).hold():
        assert cli.main(["clean"]) == 0

    assert (busy / "repo").exists()
    assert not finished.exists()
    output = capsys.readouterr().out
    assert f"{busy} is in use" in output
    assert f"{finished}\n" in output
    assert github.state_lookups == [("acme/widgets", 8)]


def test_clean_reports_an_empty_workspace(
    github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["clean"]) == 0

    assert stamped(capsys.readouterr().out) == ["INFO Nothing to delete."]
    assert github.state_lookups == []


@pytest.mark.parametrize("arguments", [["clean"], ["clean", "--purge"]])
def test_clean_keeps_when_it_started_before_it_cleans_up(
    github: FakeGitHub, monkeypatch: pytest.MonkeyPatch, arguments: list[str]
) -> None:
    seen: list[str | None] = []

    def clean(purge: bool) -> None:
        seen.append(workspace_store().last_clean())

    monkeypatch.setattr(command, "clean", clean)
    assert workspace_store().last_clean() is None

    assert cli.main(arguments) == 0

    assert seen == [workspace_store().last_clean()]
    assert seen[0] is not None


def test_a_failed_clean_still_keeps_when_it_started(
    github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(purge: bool) -> None:
        raise OSError("No space left on device")

    monkeypatch.setattr(command, "clean", fails)

    with pytest.raises(SystemExit):
        cli.main(["clean"])

    assert workspace_store().last_clean() is not None


def test_clean_optimizes_the_store_at_its_end(
    tmp_path: Path, github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    finished = _folder(tmp_path, 7)
    _log(finished)
    github.pull_request_states[7] = "closed"
    optimized: list[Path] = []
    monkeypatch.setattr(
        SQLiteStore, "optimize", lambda store: optimized.append(store.path)
    )

    assert cli.main(["clean"]) == 0

    assert optimized == [tmp_path / "workspace" / "wonka.db"]


def test_a_store_that_fails_to_optimize_is_logged_and_the_clean_succeeds(
    tmp_path: Path,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    finished = _folder(tmp_path, 7)
    _log(finished)
    github.pull_request_states[7] = "closed"

    def fail(store: SQLiteStore) -> None:
        raise ValueError(f"{store.path}: PRAGMA optimize failed: disk I/O error")

    monkeypatch.setattr(SQLiteStore, "optimize", fail)

    assert cli.main(["clean"]) == 0

    assert not (finished / "repo").exists()
    output = capsys.readouterr().out
    assert "Could not optimize the store" in output
    assert "disk I/O error" in output


def test_a_clean_s_log_names_the_level_and_the_issue_of_each_message(
    tmp_path: Path, github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    _log(_folder(tmp_path, 1))
    finished = _folder(tmp_path, 2)
    _log(finished, 8)
    github.state_errors[7] = GitError("HTTP 502")
    github.pull_request_states[8] = "closed"

    assert cli.main(["clean"]) == 0

    output = capsys.readouterr()
    assert output.err == ""
    assert stamped(output.out) == [
        "WARNING acme/widgets#1 Could not read the pull request: HTTP 502",
        "INFO acme/widgets#2 Marked the issue as closed without a merge",
        f"INFO acme/widgets#2 Deleted folder {finished}",
    ]


def test_a_clean_on_a_terminal_prints_only_what_it_deleted(
    tmp_path: Path,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unreadable = _folder(tmp_path, 1)
    _log(unreadable)
    finished = _folder(tmp_path, 2)
    _log(finished, 8)
    github.state_errors[7] = GitError("HTTP 502")
    github.pull_request_states[8] = "closed"
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)

    assert cli.main(["clean"]) == 0

    output = capsys.readouterr()
    assert output.out.splitlines()[-1] == str(finished)
    assert output.err == f"{unreadable}: Could not read the pull request: HTTP 502\n"
