from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from fake_github import FakeGitHub
from helpers import FakePodman, configure, container, printed

from wonka import cli
from wonka.git import AppError, GitError, PullRequestFile
from wonka.workspace.issue import IssueWorkspace
from wonka.workspace.log import LOG_VERSION


def _folder(tmp_path: Path, number: int | str) -> Path:
    """An issue folder with a clone in it."""
    folder = tmp_path / "workspace" / "acme" / "widgets" / str(number)
    (folder / "repo").mkdir(parents=True)
    (folder / "plan.md").write_text("## Summary\n", encoding="utf-8")
    return folder


def _status(folder: Path) -> str:
    return json.loads((folder / "log.json").read_text(encoding="utf-8"))["status"]


def _log(folder: Path, pull_request: int | None = 7) -> None:
    data: dict[str, object] = {
        "version": LOG_VERSION,
        "repository": "acme/widgets",
        "status": "pr_open",
    }
    if pull_request is not None:
        data["pull_request"] = {"number": pull_request, "url": "https://example/pr"}
    (folder / "log.json").write_text(json.dumps(data), encoding="utf-8")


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
    assert "Removed leftover container abc of issue acme/widgets/42" in printed(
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
    assert "could not pull docker.io/library/golang:1.24" in capsys.readouterr().err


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
def test_clean_deletes_only_the_clone_of_finished_pull_requests(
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

    assert (folder / "repo").exists() is not deleted
    assert (folder / "plan.md").exists()
    assert _status(folder) == (state if deleted else "pr_open")
    output = capsys.readouterr().out
    assert (str(folder / "repo") in output) is deleted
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

    assert not (folder / "repo").exists()
    assert not (folder / "candidates").exists()
    assert (folder / "plan.md").exists()
    assert printed(capsys.readouterr().out) == [
        str(folder / "repo"),
        str(folder / "candidates"),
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
    assert output[0] == "Nothing to delete."
    assert output[2].split()[:3] == ["acme/widgets#42", "merged", "https://example/pr"]


def test_clean_keeps_the_time_of_the_last_update(
    tmp_path: Path, github: FakeGitHub
) -> None:
    folder = _folder(tmp_path, 42)
    _log(folder)
    log_file = folder / "log.json"
    data = json.loads(log_file.read_text(encoding="utf-8"))
    data["updated_at"] = "2026-10-01T12:00:00+00:00"
    log_file.write_text(json.dumps(data), encoding="utf-8")
    github.pull_request_states[7] = "merged"
    github.pull_request_file_list = (PullRequestFile("src/app.py", "added", 3, 0),)

    assert cli.main(["clean"]) == 0

    data = json.loads(log_file.read_text(encoding="utf-8"))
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
    assert "could not read the merged pull request's files" in capsys.readouterr().err

    github.file_error = None
    github.pull_request_file_list = (PullRequestFile("feature.py", "added", 2, 0),)

    assert cli.main(["clean"]) == 0

    assert not (folder / "repo").exists()
    data = json.loads((folder / "log.json").read_text(encoding="utf-8"))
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
    assert not (finished / "repo").exists()
    output = capsys.readouterr()
    assert f"{unreadable}: could not read the pull request: {error}" in output.err
    assert output.out == f"{finished / 'repo'}\n"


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
    assert (open_one / "repo").exists()
    assert capsys.readouterr().out == f"{finished}\n"
    lookups = [("acme/widgets", 7), ("acme/widgets", 8)]
    assert github.state_lookups == lookups + ([("acme/widgets", 8)] * cleaned_before)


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

    assert (busy / "repo").exists()
    assert not (finished / "repo").exists()
    output = capsys.readouterr().out
    assert f"{busy} is in use" in output
    assert str(finished / "repo") in output
    assert github.state_lookups == [("acme/widgets", 8)]


def test_clean_reports_an_empty_workspace(
    github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["clean"]) == 0

    assert capsys.readouterr().out == "Nothing to delete.\n"
    assert github.state_lookups == []
