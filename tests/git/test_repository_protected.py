"""Workflow changes that code run in the clone makes are never staged or published."""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
from helpers import commit_file, git

from wonka.git import Identity, ProtectedChangeError, Repository

WORKFLOW = ".github/workflows/ci.yml"
BRANCH = "42-add-a-feature"


@pytest.fixture
def clone(
    origin: Path, tmp_path: Path, push_to_origin: Callable[..., None]
) -> Repository:
    """A clone on the issue's branch, whose base branch has a workflow."""
    push_to_origin(WORKFLOW, "on: push\n")
    repository = Repository.clone(
        str(origin),
        tmp_path / "clone",
        identity=Identity("wonka", "wonka@example.com"),
    )
    repository.create_branch(BRANCH)
    return repository


def refused(*paths: str) -> str:
    return re.escape(", ".join(paths))


def staged(repository: Repository) -> str:
    return git(repository.path, "diff", "--cached", "--name-only")


def commit_as(repository: Repository, author: str, name: str, content: str) -> None:
    """Commit a file under an author's name and `<author>@example.com`."""
    target = repository.path / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    environment = {
        **os.environ,
        "GIT_AUTHOR_NAME": author,
        "GIT_AUTHOR_EMAIL": f"{author}@example.com",
    }
    for arguments in (["add", "--all"], ["commit", "--message", f"Add {name}"]):
        subprocess.run(
            ["git", *arguments], cwd=repository.path, env=environment, check=True
        )


def test_a_new_workflow_stops_the_commit_before_anything_is_staged(
    clone: Repository,
) -> None:
    head = clone.head_commit()
    (clone.path / "feature.py").write_text("", encoding="utf-8")
    (clone.path / ".github/workflows/leak.yml").write_text("on: push\n", "utf-8")

    with pytest.raises(ProtectedChangeError, match=".github/workflows/leak.yml"):
        clone.commit("feat: add a feature")

    assert clone.head_commit() == head
    assert staged(clone) == ""


def test_a_modified_workflow_is_refused(clone: Repository) -> None:
    (clone.path / WORKFLOW).write_text("on: pull_request_target\n", "utf-8")

    assert clone.protected_changes() == [WORKFLOW]
    with pytest.raises(ProtectedChangeError, match=refused(WORKFLOW)):
        clone.check_protected()


def test_a_deleted_workflow_is_refused(clone: Repository) -> None:
    (clone.path / WORKFLOW).unlink()

    with pytest.raises(ProtectedChangeError, match=refused(WORKFLOW)):
        clone.working_tree()

    assert staged(clone) == ""


def test_a_renamed_workflow_names_both_paths(clone: Repository) -> None:
    (clone.path / WORKFLOW).rename(clone.path / ".github/workflows/renamed.yml")

    assert clone.protected_changes() == [".github/workflows/renamed.yml", WORKFLOW]


def test_a_workflow_folder_replaced_by_a_link_is_refused(
    clone: Repository, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "ci.yml").write_text("on: push\n", encoding="utf-8")
    folder = clone.path / ".github/workflows"
    (folder / "ci.yml").unlink()
    folder.rmdir()
    folder.symlink_to(outside)

    assert ".github/workflows" in clone.protected_changes()


def test_a_workflow_change_already_staged_is_refused(clone: Repository) -> None:
    (clone.path / WORKFLOW).write_text("changed\n", "utf-8")
    git(clone.path, "add", "--all")

    with pytest.raises(ProtectedChangeError, match=refused(WORKFLOW)):
        clone.uncommitted_files()


def test_a_workflow_in_wonkas_own_commit_is_never_pushed(
    clone: Repository, origin: Path
) -> None:
    commit_as(clone, "wonka", ".github/workflows/leak.yml", "on: push\n")

    with pytest.raises(ProtectedChangeError, match=".github/workflows/leak.yml"):
        clone.push()

    assert BRANCH not in git(origin, "branch", "--list", BRANCH)


def test_a_workflow_in_wonkas_own_commit_is_not_squashed(clone: Repository) -> None:
    commit_as(clone, "wonka", ".github/workflows/leak.yml", "on: push\n")
    commit_file(clone.path, "feature.py", "")
    head = clone.head_commit()

    with pytest.raises(ProtectedChangeError):
        clone.squash("feat: add a feature")

    assert clone.head_commit() == head


def test_a_workflow_a_person_committed_to_the_branch_is_theirs(
    clone: Repository, origin: Path
) -> None:
    commit_as(clone, "maintainer", WORKFLOW, "on: [push, pull_request]\n")
    (clone.path / "feature.py").write_text("", encoding="utf-8")

    assert clone.protected_changes() == []
    clone.commit("feat: add a feature")
    clone.push()

    assert git(origin, "log", "--format=%s", "-1", BRANCH) == "feat: add a feature"


def test_ordinary_changes_commit_and_push(clone: Repository, origin: Path) -> None:
    (clone.path / "feature.py").write_text("", encoding="utf-8")
    (clone.path / ".github/dependabot.yml").write_text("version: 2\n", "utf-8")

    clone.commit("feat: add a feature")
    clone.push()

    assert git(origin, "log", "--format=%s", "-1", BRANCH) == "feat: add a feature"


def test_a_merge_may_bring_the_base_branchs_workflow_changes(
    clone: Repository, push_to_origin: Callable[..., None]
) -> None:
    commit_file(clone.path, "app.py", "answer = 1\n")
    push_to_origin("app.py", "answer = 2\n")
    push_to_origin(WORKFLOW, "on: [push, workflow_dispatch]\n")
    clone.fetch()

    conflict = clone.start_update("merge")
    assert conflict is not None
    (clone.path / "app.py").write_text("answer = 3\n", encoding="utf-8")

    assert clone.continue_update() is None
    assert (clone.path / WORKFLOW).read_text("utf-8") == (
        "on: [push, workflow_dispatch]\n"
    )


def test_a_workflow_written_during_a_merge_is_refused(
    clone: Repository, push_to_origin: Callable[..., None]
) -> None:
    commit_file(clone.path, "app.py", "answer = 1\n")
    push_to_origin("app.py", "answer = 2\n")
    clone.fetch()
    clone.start_update("merge")
    (clone.path / "app.py").write_text("answer = 3\n", encoding="utf-8")
    (clone.path / WORKFLOW).write_text("changed\n", "utf-8")

    with pytest.raises(ProtectedChangeError, match=refused(WORKFLOW)):
        clone.continue_update()


def test_a_clone_without_commits_counts_every_workflow_as_new(tmp_path: Path) -> None:
    git(tmp_path, "init", "--initial-branch", "main")
    (tmp_path / ".github/workflows").mkdir(parents=True)
    (tmp_path / WORKFLOW).write_text("on: push\n", encoding="utf-8")

    assert Repository(tmp_path).protected_changes(committed=False) == [WORKFLOW]
