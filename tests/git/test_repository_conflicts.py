from __future__ import annotations

import logging
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
from helpers import commit_file, git

from wonka.git import GitError, Repository


def conflicting_branch(
    repository: Repository, push_to_origin: Callable[..., None]
) -> list[str]:
    """Commit two changes to app.py on a branch that conflict with main's."""
    repository.create_branch("42-add-a-feature")
    commit_file(repository.path, "app.py", "answer = 1\n")
    commit_file(repository.path, "app.py", "answer = 1\nextra = True\n")
    commit_file(repository.path, "feature.py", "FEATURE = 1\n")
    push_to_origin("app.py", "answer = 2\n")
    repository.fetch()
    return git(repository.path, "log", "--format=%H", "-3", "--reverse").split()


def test_a_rebase_stops_on_each_conflicting_commit_until_it_is_resolved(
    repository: Repository, push_to_origin: Callable[..., None]
) -> None:
    first, second, _ = conflicting_branch(repository, push_to_origin)
    app = repository.path / "app.py"

    conflict = repository.start_update()

    assert conflict is not None
    assert (conflict.commit, conflict.subject, conflict.files) == (
        first,
        "Add app.py",
        ("app.py",),
    )
    assert repository.conflict_markers(["app.py", "missing.py"]) == ["app.py"]
    assert "+answer = 1" in repository.commit_patch(first, conflict.files)
    assert "+answer = 2" in repository.base_changes(conflict.files)
    app.write_text("answer = 3\n", encoding="utf-8")
    assert repository.conflict_markers(["app.py"]) == []

    conflict = repository.continue_update()

    assert conflict is not None
    assert conflict.commit == second
    assert "+answer = 2" in repository.base_changes(conflict.files)
    app.write_text("answer = 3\nextra = True\n", encoding="utf-8")

    assert repository.continue_update() is None
    assert app.read_text(encoding="utf-8") == "answer = 3\nextra = True\n"
    assert (repository.path / "feature.py").is_file()
    assert repository.commits_ahead() == 3


def test_a_commit_the_resolution_empties_is_dropped(
    repository: Repository, push_to_origin: Callable[..., None]
) -> None:
    conflicting_branch(repository, push_to_origin)
    repository.start_update()
    (repository.path / "app.py").write_text("answer = 2\n", encoding="utf-8")
    repository.continue_update()
    (repository.path / "app.py").write_text("answer = 2\n", encoding="utf-8")

    assert repository.continue_update() is None

    assert repository.commits_ahead() == 1
    assert (repository.path / "feature.py").is_file()


def test_aborting_a_rebase_returns_the_branch_to_where_it_was(
    repository: Repository, push_to_origin: Callable[..., None]
) -> None:
    conflicting_branch(repository, push_to_origin)
    before = repository.head_commit()
    repository.start_update()

    repository.abort_update()

    assert repository.head_commit() == before
    assert not repository.has_changes()


def leave_a_rebase(repository: Repository, push_to_origin: Callable[..., None]) -> str:
    """Stop a rebase partway with a conflict, as an interrupted call would."""
    repository.create_branch("42-add-a-feature")
    commit_file(repository.path, "app.py", "answer = 1\n")
    (repository.path / "notes.txt").write_text("in progress\n", encoding="utf-8")
    before = repository.head_commit()
    push_to_origin("app.py", "answer = 2\n")
    git(repository.path, "fetch", "origin")
    with pytest.raises(subprocess.CalledProcessError):
        git(repository.path, "rebase", "--autostash", "origin/main")
    assert (repository.path / ".git" / "rebase-merge").is_dir()
    return before


def test_opening_a_clone_aborts_a_rebase_left_behind(
    repository: Repository,
    push_to_origin: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    before = leave_a_rebase(repository, push_to_origin)
    caplog.set_level(logging.DEBUG, logger="wonka")

    opened = Repository.open_or_clone("unused", repository.path)

    assert not (repository.path / ".git" / "rebase-merge").exists()
    assert opened.current_branch() == "42-add-a-feature"
    assert opened.head_commit() == before
    assert (repository.path / "notes.txt").read_text() == "in progress\n"
    assert "update: aborting one left behind by an interrupted call" in caplog.text
    opened.switch_to_base()


def test_a_rebase_that_fails_without_conflicts_reports_git_s_error(
    repository: Repository,
) -> None:
    git(repository.path, "update-ref", "-d", "refs/remotes/origin/main")

    with pytest.raises(GitError) as raised:
        repository.start_update()

    assert "invalid upstream" in str(raised.value)
    assert "Resolve the conflicts" not in str(raised.value)


def _parents(repository: Repository, commit: str = "HEAD") -> list[str]:
    return git(repository.path, "log", "-1", "--format=%P", commit).split()


def test_a_merge_update_ends_in_a_merge_commit_pushed_without_force(
    repository: Repository, origin: Path, push_to_origin: Callable[..., None]
) -> None:
    repository.create_branch("42-add-a-feature")
    commit_file(repository.path, "feature.py", "FEATURE = 1\n")
    repository.push()
    pushed = repository.head_commit()
    push_to_origin("upstream.py", "UPSTREAM = 1\n")

    assert repository.update_onto_base("merge")

    upstream = git(origin, "rev-parse", "main")
    assert _parents(repository) == [pushed, upstream]
    repository.push()
    remote = git(origin, "rev-parse", "42-add-a-feature")
    assert remote == repository.head_commit()
    git(origin, "merge-base", "--is-ancestor", pushed, remote)


def test_conflict_hunks_show_each_conflict_with_the_lines_around_it(
    repository: Repository,
) -> None:
    lines = [f"line {number}" for number in range(1, 21)]
    lines[5:5] = ["<<<<<<< HEAD", "ours", "=======", "theirs", ">>>>>>> commit"]
    lines[11:11] = ["<<<<<<< HEAD", "near", "=======", "by", ">>>>>>> commit"]
    lines[-2:-2] = ["<<<<<<< HEAD", "never closed"]
    (repository.path / "app.py").write_text("\n".join(lines), encoding="utf-8")

    hunks = repository.conflict_hunks(["app.py", "missing.py"])

    joined, unclosed = hunks.split("\n\n")
    assert joined.splitlines()[0] == "app.py, lines 3 to 19:"
    assert joined.splitlines()[1] == "line 3"
    assert joined.splitlines()[-1] == "line 9"
    assert unclosed.splitlines()[0] == "app.py, lines 26 to 32:"
    assert unclosed.splitlines()[-1] == "line 20"


def test_a_commit_patch_lists_every_file_and_shows_only_the_conflicted_ones(
    repository: Repository,
) -> None:
    (repository.path / "one.py").write_text("one = 1\n", encoding="utf-8")
    (repository.path / "two.py").write_text("two = 2\n", encoding="utf-8")
    repository.commit("Add two files")

    patch = repository.commit_patch(repository.head_commit(), ["one.py"])

    assert patch.startswith("Add two files")
    assert "two.py" in patch
    assert "+one = 1" in patch
    assert "+two = 2" not in patch


def test_a_range_diff_shows_how_a_rebase_changed_the_commits(
    repository: Repository, push_to_origin: Callable[..., None]
) -> None:
    before, *_ = conflicting_branch(repository, push_to_origin)
    head = repository.head_commit()

    conflict = repository.start_update()
    assert conflict is not None
    (repository.path / "app.py").write_text("answer = 3\n", encoding="utf-8")
    conflict = repository.continue_update()
    assert conflict is not None
    (repository.path / "app.py").write_text("answer = 4\n", encoding="utf-8")
    assert repository.continue_update() is None

    assert before != head
    assert "+answer = 3" in repository.range_diff(head)


def test_a_conflicting_merge_stops_once_and_is_committed_when_resolved(
    repository: Repository, push_to_origin: Callable[..., None]
) -> None:
    *_, head = conflicting_branch(repository, push_to_origin)
    app = repository.path / "app.py"

    conflict = repository.start_update("merge")

    assert conflict is not None
    assert conflict.files == ("app.py",)
    assert conflict.subject == "Merge main into 42-add-a-feature"
    assert "+answer = 2" in repository.base_changes(conflict.files)
    assert "+extra = True" in repository.branch_changes(conflict.files)
    app.write_text("answer = 3\nextra = True\n", encoding="utf-8")

    assert repository.continue_update() is None

    assert _parents(repository)[0] == head
    assert app.read_text(encoding="utf-8") == "answer = 3\nextra = True\n"
    assert not repository.has_changes()


def test_aborting_a_merge_returns_the_branch_to_where_it_was(
    repository: Repository, push_to_origin: Callable[..., None]
) -> None:
    conflicting_branch(repository, push_to_origin)
    before = repository.head_commit()

    assert repository.update_onto_base("merge") is False

    assert repository.head_commit() == before
    assert not (repository.path / ".git" / "MERGE_HEAD").exists()


def test_opening_a_clone_aborts_a_merge_left_in_it(
    repository: Repository, push_to_origin: Callable[..., None]
) -> None:
    conflicting_branch(repository, push_to_origin)
    before = repository.head_commit()
    repository.start_update("merge")

    opened = Repository.open_or_clone("unused", repository.path)

    assert opened.head_commit() == before
    assert not (repository.path / ".git" / "MERGE_HEAD").exists()


def test_conflicts_are_not_read_through_a_linked_folder(tmp_path: Path) -> None:
    outside = tmp_path / "host-only-fixture"
    outside.mkdir()
    (outside / "app.py").write_text("<<<<<<< HEAD\nsecret\n>>>>>>> x\n")
    clone = tmp_path / "repo"
    clone.mkdir()
    (clone / "linked").symlink_to(outside)
    repository = Repository(clone)

    assert repository.conflict_markers(["linked/app.py"]) == []
    assert repository.conflict_hunks(["linked/app.py"]) == ""


def test_a_conflict_with_the_base_branch_is_found_without_changing_the_branch(
    repository: Repository, push_to_origin: Callable[..., None]
) -> None:
    conflicting_branch(repository, push_to_origin)
    (repository.path / "notes.txt").write_text("in progress\n", encoding="utf-8")
    before = repository.head_commit()

    assert repository.conflicts_with_base()

    assert repository.head_commit() == before
    assert repository.dirty_files() == {"notes.txt"}
    assert not (repository.path / ".git" / "rebase-merge").exists()
    assert not (repository.path / ".git" / "MERGE_HEAD").exists()


def test_a_branch_that_merges_cleanly_has_no_conflict_with_the_base_branch(
    repository: Repository, push_to_origin: Callable[..., None]
) -> None:
    repository.create_branch("42-add-a-feature")
    commit_file(repository.path, "feature.py", "FEATURE = 1\n")
    push_to_origin("upstream.py", "UPSTREAM = 1\n")
    repository.fetch()
    before = repository.head_commit()

    assert not repository.conflicts_with_base()

    assert repository.head_commit() == before
    assert not (repository.path / "upstream.py").exists()
