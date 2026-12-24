"""Submodule changes and repositories made in the clone are never published."""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
from helpers import commit_file, git

from wonka.git import Identity, Repository, SubmoduleChangeError

LIB = "vendor/lib"
BRANCH = "42-add-a-feature"


def pointer(repository: Path, commit: str, author: str = "wonka") -> None:
    """Commit a move of the submodule's pointer under an author's name."""
    git(repository, "update-index", "--add", "--cacheinfo", f"160000,{commit},{LIB}")
    environment = {**os.environ, "GIT_AUTHOR_EMAIL": f"{author}@example.com"}
    subprocess.run(
        ["git", "commit", "--message", "Move lib"],
        cwd=repository,
        env=environment,
        check=True,
    )


def push_pointer(clone: Repository, commit: str) -> None:
    """Move the pointer on the remote base branch, as a person would."""
    git(clone.path, "switch", "main")
    pointer(clone.path, commit, "maintainer")
    git(clone.path, "push", "origin", "main")
    git(clone.path, "switch", BRANCH)


def check_out(clone: Repository) -> None:
    git(
        clone.path,
        *("-c", "protocol.file.allow=always", "submodule", "update", "--init"),
    )


def make_repository(folder: Path, *, commit: bool = True) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    git(folder, "init")
    if commit:
        commit_file(folder, "file.txt", "text\n")


@pytest.fixture
def library(tmp_path: Path) -> Path:
    """The submodule's repository, with three commits."""
    path = tmp_path / "library"
    make_repository(path)
    commit_file(path, "file.txt", "second\n")
    commit_file(path, "file.txt", "third\n")
    return path


@pytest.fixture
def commits(library: Path) -> list[str]:
    return git(library, "rev-list", "--reverse", "HEAD").split()


@pytest.fixture
def clone(
    origin: Path,
    tmp_path: Path,
    library: Path,
    commits: list[str],
    push_to_origin: Callable[..., None],
) -> Repository:
    """A clone on the issue's branch, whose base branch has a submodule."""
    push_to_origin(
        ".gitmodules", f'[submodule "{LIB}"]\n\tpath = {LIB}\n\turl = {library}\n'
    )
    push_to_origin(".gitignore", "ignored/\n")
    push_to_origin("docs/page.md", "text\n")
    seed = Repository.clone(str(origin), tmp_path / "pointer-seed")
    pointer(seed.path, commits[0], "maintainer")
    git(seed.path, "push", "origin", "HEAD:main")
    repository = Repository.clone(
        str(origin),
        tmp_path / "clone",
        identity=Identity("wonka", "wonka@example.com"),
    )
    repository.create_branch(BRANCH)
    return repository


def assert_stops(clone: Repository, path: str, reason: str) -> None:
    """A commit fails naming the path, before anything is staged."""
    head = clone.head_commit()
    (clone.path / "feature.py").write_text("", encoding="utf-8")
    with pytest.raises(SubmoduleChangeError, match=re.escape(f"{path}: {reason}")):
        clone.commit("feat: add a feature")
    assert clone.head_commit() == head
    assert git(clone.path, "diff", "--cached", "--name-only") == ""


def test_an_untouched_submodule_stops_nothing(clone: Repository, origin: Path) -> None:
    (clone.path / "feature.py").write_text("", encoding="utf-8")

    assert clone.submodules() == [LIB]
    clone.commit("feat: add a feature")
    clone.push()

    assert git(origin, "log", "--format=%s", "-1", BRANCH) == "feat: add a feature"


def test_an_untouched_checkout_stops_nothing(clone: Repository) -> None:
    check_out(clone)
    assert (clone.path / LIB / "file.txt").is_file()

    assert clone.submodule_changes() == {}
    clone.discard_changes()

    assert (clone.path / LIB / "file.txt").is_file()


def test_a_file_written_where_a_submodule_is_not_checked_out(clone: Repository) -> None:
    (clone.path / LIB / "deep").mkdir()
    assert clone.submodule_changes() == {}
    (clone.path / LIB / "deep/new.txt").write_text("text\n", encoding="utf-8")

    assert_stops(clone, LIB, "files inside this submodule")


@pytest.mark.parametrize("change", ["add", "edit", "delete"])
def test_a_change_in_a_checked_out_submodule(clone: Repository, change: str) -> None:
    check_out(clone)
    file = clone.path / LIB / ("new.txt" if change == "add" else "file.txt")
    if change == "delete":
        file.unlink()
    else:
        file.write_text("changed\n", encoding="utf-8")

    assert_stops(clone, LIB, "files inside this submodule")


def test_a_commit_made_in_a_submodule(clone: Repository) -> None:
    check_out(clone)
    commit_file(clone.path / LIB, "file.txt", "changed\n")

    assert_stops(clone, LIB, "the commit this submodule points to changed")


def test_a_removed_submodule(clone: Repository) -> None:
    (clone.path / LIB).rmdir()

    assert_stops(clone, LIB, "this submodule was removed")


def test_a_submodule_replaced_by_a_link(clone: Repository, tmp_path: Path) -> None:
    (clone.path / LIB).rmdir()
    (clone.path / LIB).symlink_to(tmp_path)

    assert_stops(clone, LIB, "this submodule was removed")


def test_a_submodule_added_to_the_index(clone: Repository, commits: list[str]) -> None:
    (clone.path / "other").mkdir()
    entry = f"160000,{commits[0]},other"
    git(clone.path, "update-index", "--add", "--cacheinfo", entry)

    with pytest.raises(SubmoduleChangeError, match="other: a submodule was added"):
        clone.commit("feat: add a feature")


@pytest.mark.parametrize("commit", [True, False])
@pytest.mark.parametrize("folder", ["tool", "src/tool", "docs"])
def test_a_repository_made_in_the_clone(
    clone: Repository, folder: str, commit: bool
) -> None:
    make_repository(clone.path / folder, commit=commit)

    assert_stops(clone, folder, "an untracked git repository")


def test_a_repository_git_ignores_stops_nothing(clone: Repository) -> None:
    make_repository(clone.path / "ignored/tool")

    assert clone.submodule_changes() == {}


def test_every_path_is_named(clone: Repository) -> None:
    (clone.path / LIB / "new.txt").write_text("text\n", encoding="utf-8")
    make_repository(clone.path / "tool")

    with pytest.raises(SubmoduleChangeError) as caught:
        clone.check_protected(committed=False)

    assert caught.value.paths == ("tool", LIB)


def test_a_pointer_in_wonkas_own_commit_is_never_pushed(
    clone: Repository, commits: list[str], origin: Path
) -> None:
    pointer(clone.path, commits[1])

    with pytest.raises(SubmoduleChangeError, match=LIB):
        clone.push()

    assert git(origin, "branch", "--list", BRANCH) == ""


def test_a_pointer_a_person_committed_is_theirs(
    clone: Repository, commits: list[str], origin: Path
) -> None:
    pointer(clone.path, commits[1], "maintainer")
    (clone.path / "feature.py").write_text("", encoding="utf-8")

    clone.commit("feat: add a feature")
    clone.push()

    assert git(origin, "rev-parse", f"{BRANCH}:{LIB}") == commits[1]


@pytest.mark.parametrize("method", ["merge", "rebase"])
@pytest.mark.parametrize("mover", ["base", "person"])
def test_an_update_may_bring_a_moved_pointer(
    clone: Repository,
    commits: list[str],
    push_to_origin: Callable[..., None],
    method: str,
    mover: str,
) -> None:
    if mover == "person":
        # One commit moves the pointer and conflicts.
        (clone.path / "app.py").write_text("answer = 1\n", encoding="utf-8")
        git(clone.path, "add", "app.py")
        pointer(clone.path, commits[1], "maintainer")
    else:
        commit_file(clone.path, "app.py", "answer = 1\n")
        push_pointer(clone, commits[1])
    push_to_origin("app.py", "answer = 2\n")
    clone.fetch()

    assert clone.start_update("merge" if method == "merge" else "rebase") is not None
    clone.check_protected(committed=False)
    (clone.path / "app.py").write_text("answer = 3\n", encoding="utf-8")

    assert clone.continue_update() is None
    clone.check_protected()
    assert git(clone.path, "rev-parse", f"HEAD:{LIB}") == commits[1]


def test_a_conflict_over_the_pointer_stops(
    clone: Repository, commits: list[str]
) -> None:
    pointer(clone.path, commits[1], "maintainer")
    push_pointer(clone, commits[2])
    clone.fetch()
    conflict = clone.start_update("merge")
    assert conflict is not None

    clone.remove_deleted(conflict)
    with pytest.raises(SubmoduleChangeError, match=f"{LIB}: the branch and the base"):
        clone.continue_update()


@pytest.mark.parametrize("folder", ["tool", "src/tool", "docs", LIB])
def test_discarding_removes_repositories(clone: Repository, folder: str) -> None:
    make_repository(clone.path / folder)
    make_repository(clone.path / "ignored/tool")

    clone.discard_changes()

    assert not (clone.path / folder / ".git").exists()
    assert (clone.path / "ignored/tool/file.txt").is_file()
    assert (clone.path / "docs/page.md").is_file()
    assert clone.submodule_changes() == {}
    assert git(clone.path, "status", "--porcelain") == ""


def test_discarding_removes_files_left_in_a_submodule(clone: Repository) -> None:
    (clone.path / LIB / "new.txt").write_text("text\n", encoding="utf-8")

    clone.discard_changes()

    assert list((clone.path / LIB).iterdir()) == []


def test_discarding_never_follows_a_link(clone: Repository, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    make_repository(outside / "lib")
    (clone.path / LIB).rmdir()
    (clone.path / "vendor").rmdir()
    (clone.path / "vendor").symlink_to(outside)
    assert clone.submodule_changes() == {LIB: "this submodule was removed"}

    clone.discard_changes()

    assert (outside / "lib/file.txt").is_file()
    assert (outside / "lib/.git").is_dir()
    assert list((clone.path / LIB).iterdir()) == []


def test_following_the_remote_removes_repositories(
    clone: Repository, push_to_origin: Callable[..., None]
) -> None:
    make_repository(clone.path / "tool")
    make_repository(clone.path / "ignored/tool")
    git(clone.path, "switch", "main")
    push_to_origin("app.py", "answer = 2\n")

    clone.switch_to_base()

    assert not (clone.path / "tool").exists()
    assert (clone.path / "ignored/tool").is_dir()


def test_restoring_removes_a_repository(clone: Repository) -> None:
    make_repository(clone.path / "tool")

    clone.restore(clone.dirty_files())

    assert not (clone.path / "tool").exists()


def test_a_repository_in_a_submodules_folder_runs_no_program(
    clone: Repository, tmp_path: Path
) -> None:
    """Git would start `core.fsmonitor` of a repository it looks into."""
    ran = tmp_path / "ran"
    make_repository(clone.path / LIB)
    git(clone.path / LIB, "config", "core.fsmonitor", f"touch {ran}; false")
    (clone.path / LIB / "file.txt").write_text("changed\n", encoding="utf-8")
    git(
        clone.path, "config", "--file", ".gitmodules", f"submodule.{LIB}.ignore", "none"
    )

    clone.dirty_files()
    clone.has_changes()
    with pytest.raises(SubmoduleChangeError, match=LIB):
        clone.check_protected()
    clone.fetch()
    clone.discard_changes()

    assert not ran.exists()
