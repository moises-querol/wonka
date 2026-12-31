"""What `clean` and the step that finishes an issue delete, as `[retention]` sets."""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fake_github import FakeGitHub
from helpers import StoredPlan, configure, issue_at, messages, read_log, write_log

from wonka import cli, settings
from wonka.clean import retention
from wonka.config import RetentionSettings
from wonka.git import GITHUB_COM, IssueReference
from wonka.store import Lesson, schema
from wonka.store.sqlite import SQLiteStore

ZERO = "[retention]\nrecord_days = 0\nlessons = false\n"
URL = "https://github.com/acme/widgets/issues"
# Long before any test runs, and so past every limit.
LONG_AGO = "2020-01-01T00:00:00+00:00"
# The package caches a current version keeps in each issue's folder, and the
# build cache that joins them there.
_PACKAGE_CACHES = (".uv-cache", ".go-cache", ".npm-cache", ".cargo-cache")
_ISSUE_CACHES = (*_PACKAGE_CACHES, ".go-build")


def _folder(tmp_path: Path, number: int, repository: str = "widgets") -> Path:
    folder = tmp_path / "workspace" / "acme" / repository / str(number)
    (folder / "repo").mkdir(parents=True)
    StoredPlan(folder).write_text("## Summary\n")
    return folder


def _log(folder: Path, status: str, updated_at: str = LONG_AGO) -> None:
    write_log(
        folder,
        {
            "repository": "acme/widgets",
            "status": status,
            "pull_request": {"number": 7, "url": "https://example/pr"},
            "updated_at": updated_at,
        },
    )


def _at(monkeypatch: pytest.MonkeyPatch, moment: datetime) -> None:
    monkeypatch.setattr(retention, "now", lambda: moment)


def _store(tmp_path: Path) -> SQLiteStore:
    return SQLiteStore(tmp_path / "workspace" / "wonka.db")


def test_the_shipped_defaults_hold_without_a_retention_table() -> None:
    assert settings.retention() == RetentionSettings(
        clone_days=0, record_days=30, lessons=True
    )


def test_an_issue_a_running_step_holds_is_never_expired(
    tmp_path: Path, github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    configure(ZERO)
    folder = _folder(tmp_path, 42)
    _log(folder, "closed")

    with StoredPlan(folder).hold():
        assert cli.main(["clean", "--purge"]) == 0

    assert (folder / "repo").exists()
    assert read_log(folder)["status"] == "closed"
    assert StoredPlan(folder).exists()
    assert f"{folder} is in use" in capsys.readouterr().out


@pytest.mark.parametrize("purge", [False, True])
def test_an_unfinished_issue_past_both_limits_is_kept(
    tmp_path: Path, github: FakeGitHub, purge: bool
) -> None:
    configure(ZERO)
    folder = _folder(tmp_path, 42)
    _log(folder, "pr_open")
    github.pull_request_states[7] = "open"
    without_pull_request = _folder(tmp_path, 43)
    write_log(
        without_pull_request,
        {"status": "implementing", "updated_at": LONG_AGO},
    )

    assert cli.main(["clean", *(["--purge"] if purge else [])]) == 0

    for kept in (folder, without_pull_request):
        assert (kept / "repo").exists()
        assert read_log(kept)["updated_at"] == LONG_AGO
        assert StoredPlan(kept).exists()


def test_a_clone_is_kept_clone_days_after_the_issue_finished(
    tmp_path: Path, github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure("[retention]\nclone_days = 3\n")
    folder = _folder(tmp_path, 42)
    _log(folder, "closed", updated_at=datetime.now(UTC).isoformat())
    finished = _store(tmp_path).finished_at(IssueReference("acme", "widgets", 42))
    assert finished is not None

    _at(monkeypatch, finished + timedelta(days=2))
    assert cli.main(["clean"]) == 0
    assert (folder / "repo").exists()

    _at(monkeypatch, finished + timedelta(days=3))
    assert cli.main(["clean"]) == 0
    assert not folder.exists()
    assert StoredPlan(folder).exists()


def test_records_are_forgotten_record_days_after_the_last_update(
    tmp_path: Path,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("[retention]\nrecord_days = 10\n")
    updated = datetime(2026, 3, 1, tzinfo=UTC)
    folder = _folder(tmp_path, 42)
    _log(folder, "merged", updated_at=updated.isoformat())

    _at(monkeypatch, updated + timedelta(days=9))
    assert cli.main(["clean"]) == 0
    assert read_log(folder)["status"] == "merged"
    capsys.readouterr()

    _at(monkeypatch, updated + timedelta(days=10))
    assert cli.main(["clean"]) == 0
    assert read_log(folder) is None
    assert not StoredPlan(folder).exists()
    assert messages(capsys.readouterr().out) == [
        f"acme/widgets#42 Forgot the log and plan of {URL}/42"
    ]


def test_records_that_expire_take_the_clone_with_them(
    tmp_path: Path, github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure("[retention]\nclone_days = 100\nrecord_days = 1\n")
    folder = _folder(tmp_path, 42)
    _log(folder, "closed")

    assert cli.main(["clean"]) == 0

    assert not folder.exists()
    assert read_log(folder) is None


def test_a_pull_request_clean_finds_ended_is_expired_on_the_same_call(
    tmp_path: Path, github: FakeGitHub
) -> None:
    configure(ZERO)
    folder = _folder(tmp_path, 42)
    _log(folder, "pr_open")
    github.pull_request_states[7] = "closed"

    assert cli.main(["clean"]) == 0

    assert not folder.exists()
    assert read_log(folder) is None


def test_a_folder_that_cannot_be_deleted_keeps_its_records(
    tmp_path: Path,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure(ZERO)
    folder = _folder(tmp_path, 42)
    _log(folder, "closed")

    def refuse(path: Path, **_options: object) -> None:
        raise PermissionError(f"Permission denied: {path}")

    monkeypatch.setattr(shutil, "rmtree", refuse)
    assert cli.main(["clean"]) == 0

    assert folder.exists()
    assert read_log(folder)["status"] == "closed"
    assert "ERROR acme/widgets#42 Could not delete: Permission denied" in (
        capsys.readouterr().err
    )


def test_a_file_rmtree_cannot_delete_does_not_stop_the_folder_going(
    tmp_path: Path,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure(ZERO)
    folder = _folder(tmp_path, 42)
    _log(folder, "closed")
    stubborn = folder / "stubborn"
    remove = shutil.rmtree

    def fail_on_one_file(path: Path, *, onerror: Callable[..., None]) -> None:
        stubborn.mkdir()
        onerror(os.rmdir, str(stubborn), (PermissionError, PermissionError("denied")))
        remove(path)

    monkeypatch.setattr(shutil, "rmtree", fail_on_one_file)
    assert cli.main(["clean"]) == 0

    assert not folder.exists()
    assert read_log(folder) is None


def _fill(caches: list[Path]) -> list[Path]:
    """Give each cache a folder of its own, as an install leaves one."""
    for cache in caches:
        (cache / "data").mkdir(parents=True)
    return caches


def _caches(tmp_path: Path, repository: str = "widgets") -> list[Path]:
    """Create the package caches the previous layout kept for a repository."""
    folder = tmp_path / "workspace" / "acme" / repository
    return _fill([folder / name for name in _PACKAGE_CACHES])


def _issue_caches(folder: Path) -> list[Path]:
    """Create the caches an issue's install keeps in its own folder."""
    return _fill([folder / name for name in _ISSUE_CACHES])


def test_the_previous_layouts_caches_go_with_the_repository_s_last_clone(
    tmp_path: Path, github: FakeGitHub
) -> None:
    caches = _caches(tmp_path)
    first = _folder(tmp_path, 1)
    _log(first, "closed")
    second = _folder(tmp_path, 2)
    _log(second, "pr_open")
    github.pull_request_states[7] = "open"

    assert cli.main(["clean"]) == 0
    assert not first.exists()
    assert all(cache.exists() for cache in caches)

    _log(second, "merged")
    assert cli.main(["clean"]) == 0
    assert not second.exists()
    assert not any(cache.exists() for cache in caches)


def test_the_caches_stay_while_another_issue_of_the_repository_is_held(
    tmp_path: Path, github: FakeGitHub
) -> None:
    caches = _caches(tmp_path)
    finished = _folder(tmp_path, 1)
    _log(finished, "closed")
    starting = tmp_path / "workspace" / "acme" / "widgets" / "2"
    write_log(starting, {"status": "new"})

    with StoredPlan(starting).hold():
        assert cli.main(["clean"]) == 0

    assert not finished.exists()
    assert all(cache.exists() for cache in caches)


def test_leftover_caches_of_a_repository_without_clones_go(
    tmp_path: Path, github: FakeGitHub
) -> None:
    caches = _caches(tmp_path, "gadgets")
    kept = _caches(tmp_path, "widgets")
    _log(_folder(tmp_path, 3), "pr_open")
    github.pull_request_states[7] = "open"

    assert cli.main(["clean"]) == 0

    assert not any(cache.exists() for cache in caches)
    assert all(cache.exists() for cache in kept)


def test_the_caches_stay_while_an_issue_of_another_repository_runs_their_code(
    tmp_path: Path, github: FakeGitHub
) -> None:
    caches = _caches(tmp_path, "gadgets")
    starting = tmp_path / "workspace" / "acme" / "widgets" / "2"
    write_log(starting, {"status": "new", "repository": "acme/gadgets"})

    with StoredPlan(starting).hold():
        assert cli.main(["clean"]) == 0

    assert all(cache.exists() for cache in caches)


def _lessons(tmp_path: Path) -> SQLiteStore:
    store = _store(tmp_path)
    source = IssueReference("acme", "widgets", 1)
    lessons = [Lesson("- Always a.", "learned", source), Lesson("- Never b.", "person")]
    for slug in ("acme/widgets", "acme/gadgets"):
        store.add_lessons(slug, "implement", lambda _: lessons)
        store.compile_lessons(slug, "implement", lessons, lessons[:1], ["- Always c."])
    return store


def test_archived_lessons_older_than_record_days_are_forgotten(
    tmp_path: Path, github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _lessons(tmp_path)
    _at(monkeypatch, datetime.now(UTC) + timedelta(days=29))
    assert cli.main(["clean"]) == 0
    assert len(store.archived_lessons("acme/widgets", "implement")) == 1

    _at(monkeypatch, datetime.now(UTC) + timedelta(days=31))
    assert cli.main(["clean"]) == 0

    assert store.archived_lessons("acme/widgets", "implement") == []
    assert store.archived_lessons("acme/gadgets", "implement") == []
    assert len(store.lessons("acme/widgets", "implement")) == 2


def test_without_lessons_clean_forgets_every_lesson(
    tmp_path: Path, github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    configure("[retention]\nlessons = false\n")
    store = _lessons(tmp_path)

    assert cli.main(["clean"]) == 0

    assert store.lesson_repositories() == []
    assert messages(capsys.readouterr().out) == [
        "acme/gadgets Forgot the 3 lesson(s) of acme/gadgets",
        "acme/widgets Forgot the 3 lesson(s) of acme/widgets",
    ]


def _backup(tmp_path: Path, revision: str, days: int) -> Path:
    backup = schema.backup_path(tmp_path / "workspace" / "wonka.db", revision)
    backup.parent.mkdir(parents=True, exist_ok=True)
    backup.write_bytes(b"copy")
    written = (datetime.now(UTC) - timedelta(days=days)).timestamp()
    os.utime(backup, (written, written))
    return backup


@pytest.mark.parametrize("purge", [False, True])
def test_clean_deletes_database_copies_older_than_record_days(
    tmp_path: Path,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    purge: bool,
) -> None:
    _store(tmp_path).save_log(IssueReference("acme", "widgets", 1), {"status": "new"})
    old = _backup(tmp_path, "0001", days=31)
    new = _backup(tmp_path, "0002", days=1)
    _at(monkeypatch, datetime.now(UTC))

    assert cli.main(["clean", *(["--purge"] if purge else [])]) == 0

    assert not old.exists()
    assert new.exists() is not purge
    assert f"Deleted database copy {old}" in messages(capsys.readouterr().out)


def _finished_issue(tmp_path: Path, status: str = "closed") -> Path:
    folder = _folder(tmp_path, 42)
    _log(folder, status, updated_at=datetime(2026, 1, 1, tzinfo=UTC).isoformat())
    return folder


def test_finishing_deletes_the_clone_and_keeps_the_records_by_default(
    tmp_path: Path,
    github: FakeGitHub,
) -> None:
    caches = _caches(tmp_path)
    folder = _finished_issue(tmp_path)

    retention.finish(issue_at(folder))

    assert not folder.exists()
    assert not any(cache.exists() for cache in caches)
    assert read_log(folder)["status"] == "closed"


def test_finishing_deletes_the_issues_own_caches_with_its_folder(
    tmp_path: Path,
    github: FakeGitHub,
) -> None:
    folder = _finished_issue(tmp_path)
    caches = _issue_caches(folder)

    retention.finish(issue_at(folder))

    assert not folder.exists()
    assert not any(cache.exists() for cache in caches)


def test_finishing_deletes_read_only_directories_in_the_issue_folder(
    tmp_path: Path,
    github: FakeGitHub,
) -> None:
    folder = _finished_issue(tmp_path)
    cache = folder / ".go-cache" / "pkg"
    cache.mkdir(parents=True)
    (cache / "module.txt").write_text("module")
    cache.chmod(0o555)

    retention.finish(issue_at(folder))

    assert not folder.exists()


def test_drop_caches_deletes_read_only_directories(tmp_path: Path) -> None:
    caches = _caches(tmp_path)
    folder = tmp_path / "workspace" / "acme" / "widgets"
    go_data = folder / ".go-cache" / "data"
    (go_data / "module.txt").write_text("module")
    go_data.chmod(0o555)

    retention.drop_caches(folder, _store(tmp_path), GITHUB_COM)

    assert not any(cache.exists() for cache in caches)


def test_finishing_leaves_the_folder_a_link_in_the_issue_points_to(
    tmp_path: Path,
    github: FakeGitHub,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    kept = outside / "kept.txt"
    kept.write_text("keep")
    outside.chmod(0o555)
    mode = outside.stat().st_mode
    folder = _finished_issue(tmp_path)
    cache = folder / ".go-cache"
    cache.mkdir()
    (cache / "module").symlink_to(outside, target_is_directory=True)
    cache.chmod(0o555)

    try:
        retention.finish(issue_at(folder))

        assert not folder.exists()
        assert kept.read_text() == "keep"
        assert outside.stat().st_mode == mode
    finally:
        outside.chmod(0o755)


def test_finishing_deletes_the_previous_layouts_caches_of_the_code_it_ran(
    tmp_path: Path,
    github: FakeGitHub,
) -> None:
    caches = _caches(tmp_path, "gadgets")
    folder = _finished_issue(tmp_path)
    write_log(folder, {**read_log(folder), "repository": "acme/gadgets"})

    retention.finish(issue_at(folder))

    assert not folder.exists()
    assert not any(cache.exists() for cache in caches)


def test_finishing_with_zero_retention_forgets_the_records_too(
    tmp_path: Path,
    github: FakeGitHub,
) -> None:
    configure(ZERO)
    folder = _finished_issue(tmp_path)

    retention.finish(issue_at(folder))

    assert not folder.exists()
    assert read_log(folder) is None
    assert not StoredPlan(folder).exists()


@pytest.mark.parametrize("status", ["pr_open", "failed"])
def test_finishing_never_touches_an_unfinished_issue(
    tmp_path: Path, github: FakeGitHub, status: str
) -> None:
    configure(ZERO)
    folder = _finished_issue(tmp_path, status)

    retention.finish(issue_at(folder))

    assert (folder / "repo").exists()
    assert read_log(folder)["status"] == status


def test_finishing_keeps_the_clone_while_clone_days_last(
    tmp_path: Path, github: FakeGitHub
) -> None:
    configure("[retention]\nclone_days = 1\n")
    folder = _finished_issue(tmp_path)

    retention.finish(issue_at(folder))

    assert (folder / "repo").exists()


def test_a_merge_is_learned_from_before_its_clone_goes(
    tmp_path: Path, github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _finished_issue(tmp_path, "merged")
    seen: list[bool] = []

    def learn(workspace: object, log: object) -> bool:
        seen.append((folder / "repo").exists())
        return len(seen) > 1

    monkeypatch.setattr(retention, "learn_merged", learn)

    retention.finish(issue_at(folder))
    assert (folder / "repo").exists()

    retention.finish(issue_at(folder))
    assert seen == [True, True]
    assert not folder.exists()


def test_a_failed_deletion_while_finishing_is_logged_and_left_to_clean(
    tmp_path: Path,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    configure(ZERO)
    folder = _finished_issue(tmp_path)

    def refuse(path: Path, **_options: object) -> None:
        raise PermissionError(f"Permission denied: {path}")

    monkeypatch.setattr(shutil, "rmtree", refuse)
    retention.finish(issue_at(folder))

    assert folder.exists()
    assert read_log(folder)["status"] == "closed"
    assert (
        f"Could not delete folder {folder} and left it to `wonka clean`" in caplog.text
    )
