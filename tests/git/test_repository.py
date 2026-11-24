from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from helpers import commit_file, git

from wonka.git import GitError, Identity, Repository, process


def test_clone_creates_parent_folders_and_checks_out_the_default_branch(
    repository: Repository,
) -> None:
    assert repository.exists()
    assert repository.default_branch() == "main"
    assert repository.current_branch() == "main"
    assert (repository.path / "app.py").is_file()


def test_open_or_clone_clones_once_and_then_reuses_the_clone(
    origin: Path, tmp_path: Path
) -> None:
    path = tmp_path / "workspace" / "repo"

    first = Repository.open_or_clone(str(origin), path)
    (path / "local.txt").write_text("kept", encoding="utf-8")
    second = Repository.open_or_clone(str(tmp_path / "nowhere"), path)

    assert first.path == second.path == path
    assert (path / "app.py").is_file()
    assert (path / "local.txt").read_text(encoding="utf-8") == "kept"


def test_clone_reports_an_unreachable_remote(tmp_path: Path) -> None:
    with pytest.raises(GitError, match="git failed"):
        Repository.clone(str(tmp_path / "nowhere"), tmp_path / "repo")


def test_create_branch_switches_to_it(repository: Repository) -> None:
    repository.create_branch("42-add-a-feature")

    assert repository.current_branch() == "42-add-a-feature"
    assert repository.branch_exists("42-add-a-feature")
    assert not repository.branch_exists("43-other")


def test_branches_include_remote_ones_once(
    repository: Repository, origin: Path
) -> None:
    git(origin, "branch", "7-remote-only", "main")
    repository.fetch()

    assert repository.branches() == ["7-remote-only", "main"]


def test_changed_files_and_commits_ahead_compare_with_the_default_branch(
    repository: Repository,
) -> None:
    repository.create_branch("42-add-a-feature")
    assert repository.changed_files() == []
    assert repository.commits_ahead() == 0

    commit_file(repository.path, "my file.py", "")
    (repository.path / "new.py").write_text("", encoding="utf-8")

    assert repository.changed_files() == ["my file.py", "new.py"]
    assert repository.commits_ahead() == 1


def test_an_identity_signs_new_commits_and_recommits_rebased_ones(
    origin: Path, tmp_path: Path, push_to_origin: Callable[..., None]
) -> None:
    repository = Repository.clone(str(origin), tmp_path / "clone")
    repository.create_branch("42-add-a-feature")
    commit_file(repository.path, "human.py", "")
    signed = Repository(
        repository.path, identity=Identity("robot", "robot@example.com")
    )
    (signed.path / "robot.py").write_text("", encoding="utf-8")
    signed.commit("feat: add robot")
    push_to_origin("remote.py", "")

    signed.update_onto_base()

    log = git(signed.path, "log", "--format=%s: %an <%ae> / %cn", "origin/main..HEAD")
    assert log.splitlines() == [
        "feat: add robot: robot <robot@example.com> / robot",
        "Add human.py: Test <test@example.com> / robot",
    ]


def test_discard_changes_returns_to_the_last_commit_but_keeps_ignored_files(
    repository: Repository,
) -> None:
    commit_file(repository.path, ".gitignore", ".venv/\n")
    (repository.path / ".venv").mkdir()
    (repository.path / ".venv" / "pyvenv.cfg").write_text("", encoding="utf-8")
    (repository.path / "app.py").write_text("answer = 43\n", encoding="utf-8")
    (repository.path / "pkg").mkdir()
    (repository.path / "pkg" / "new.py").write_text("NEW = 1\n", encoding="utf-8")
    repository.changed_files()

    repository.discard_changes()

    assert not repository.has_changes()
    assert (repository.path / "app.py").read_text(encoding="utf-8") == "answer = 42\n"
    assert not (repository.path / "pkg").exists()
    assert (repository.path / ".venv" / "pyvenv.cfg").is_file()


def test_diff_covers_committed_modified_and_new_files(repository: Repository) -> None:
    repository.create_branch("42-add-a-feature")
    commit_file(repository.path, "committed.py", "COMMITTED = 1\n")
    (repository.path / "app.py").write_text("answer = 43\n", encoding="utf-8")
    (repository.path / "new.py").write_text("NEW = 1\n", encoding="utf-8")

    diff = repository.diff()

    assert "+COMMITTED = 1" in diff
    assert "+answer = 43" in diff
    assert "+NEW = 1" in diff


def test_find_branch_matches_local_and_remote_names_by_prefix(
    repository: Repository, origin: Path
) -> None:
    git(origin, "branch", "42-old-title", "main")
    repository.fetch()

    assert repository.find_branch("42-") == "42-old-title"
    assert repository.find_branch("43-") is None


def test_files_lists_tracked_and_new_files_but_not_ignored_or_deleted_ones(
    repository: Repository,
) -> None:
    commit_file(repository.path, ".gitignore", "dist/\n")
    commit_file(repository.path, "gone.py", "")
    (repository.path / "gone.py").unlink()
    (repository.path / "new.py").write_text("", encoding="utf-8")
    (repository.path / "dist").mkdir()
    (repository.path / "dist" / "wheel.whl").write_text("", encoding="utf-8")

    assert repository.files() == [
        Path(".gitignore"),
        Path("app.py"),
        Path("new.py"),
        Path("uv.lock"),
    ]


def test_pull_request_template_is_found_in_the_usual_places(tmp_path: Path) -> None:
    repository = Repository(tmp_path)
    assert repository.pull_request_template() is None

    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "PULL_REQUEST_TEMPLATE.md").write_text("## Docs")
    assert repository.pull_request_template() == "## Docs"

    (tmp_path / ".github").mkdir()
    (tmp_path / ".github" / "pull_request_template.md").write_text("## What")
    assert repository.pull_request_template() == "## What"


def test_pull_request_template_ignores_a_link(tmp_path: Path) -> None:
    (tmp_path / "outside.md").write_text("outside secret", encoding="utf-8")
    clone = tmp_path / "repo"
    clone.mkdir()
    (clone / "pull_request_template.md").symlink_to(tmp_path / "outside.md")

    assert Repository(clone).pull_request_template() is None


def test_missing_program_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "")

    with pytest.raises(GitError, match="git is not installed"):
        process.run(["git", "--version"], timeout=5)


def linked_github_folder(tmp_path: Path) -> Path:
    """Return a clone whose `.github` links to a folder outside it."""
    outside = tmp_path / "host-only-fixture"
    outside.mkdir()
    (outside / "CONTRIBUTING.md").write_text("outside text", encoding="utf-8")
    (outside / "pull_request_template.md").write_text("outside", encoding="utf-8")
    clone = tmp_path / "repo"
    clone.mkdir()
    (clone / ".github").symlink_to(outside)
    return clone


def test_guidelines_skip_a_file_under_a_linked_folder(tmp_path: Path) -> None:
    clone = linked_github_folder(tmp_path)
    (clone / "AGENTS.md").write_text("Run make test.", encoding="utf-8")

    assert Repository(clone).guidelines() == [("AGENTS.md", "Run make test.")]


def test_pull_request_template_skips_a_linked_folder(tmp_path: Path) -> None:
    clone = linked_github_folder(tmp_path)
    (clone / "docs").mkdir()
    (clone / "docs" / "pull_request_template.md").write_text("## Docs")

    assert Repository(clone).pull_request_template() == "## Docs"
