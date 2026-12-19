from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from helpers import commit_file, git

from wonka.git import GitError, Repository, process


def test_squash_folds_the_branch_and_its_merges_into_one_commit(
    repository: Repository, push_to_origin: Callable[..., None]
) -> None:
    repository.create_branch("42-add-a-feature")
    commit_file(repository.path, "one.py", "ONE = 1\n")
    push_to_origin("remote.py", "REMOTE = 1\n")
    repository.fetch()
    git(repository.path, "merge", "--no-edit", "origin/main")
    commit_file(repository.path, "two.py", "TWO = 2\n")
    tree = git(repository.path, "rev-parse", "HEAD^{tree}")

    assert repository.squash("feat: add a feature (#42)")

    assert git(repository.path, "log", "--format=%s", "origin/main..HEAD") == (
        "feat: add a feature (#42)"
    )
    assert git(repository.path, "rev-parse", "HEAD^") == git(
        repository.path, "rev-parse", "origin/main"
    )
    assert git(repository.path, "rev-parse", "HEAD^{tree}") == tree


def test_squash_leaves_one_commit_or_someone_elses_alone(
    repository: Repository,
) -> None:
    repository.create_branch("42-add-a-feature")
    commit_file(repository.path, "one.py", "ONE = 1\n")
    assert not repository.squash("feat: add a feature (#42)")

    git(
        repository.path,
        "commit",
        "--allow-empty",
        "--author",
        "Person <person@example.com>",
        "--message",
        "Tweak it",
    )
    assert not repository.squash("feat: add a feature (#42)")
    assert git(repository.path, "log", "--format=%s", "origin/main..HEAD") == (
        "Tweak it\nAdd one.py"
    )


def test_has_foreign_commit_finds_whether_others_wrote_the_branch_s_commits(
    repository: Repository,
) -> None:
    repository.create_branch("42-add-a-feature")
    assert not repository.has_foreign_commit()

    commit_file(repository.path, "one.py", "ONE = 1\n")
    assert not repository.has_foreign_commit()

    git(
        repository.path,
        "commit",
        "--allow-empty",
        "--author",
        "Person <person@example.com>",
        "--message",
        "Tweak it",
    )

    assert repository.has_foreign_commit()


def test_has_foreign_commit_counts_a_head_the_clone_does_not_hold(
    repository: Repository,
) -> None:
    repository.create_branch("42-add-a-feature")
    commit_file(repository.path, "one.py", "ONE = 1\n")
    head = git(repository.path, "rev-parse", "HEAD")

    assert not repository.has_foreign_commit(head)
    assert repository.has_foreign_commit("f" * 40)


def test_switching_to_the_current_branch_moves_it_to_the_remote_and_drops_local_work(
    repository: Repository, push_to_origin: Callable[..., None]
) -> None:
    commit_file(repository.path, "local.py", "LOCAL = 1\n")
    (repository.path / "app.py").write_text("answer = 43\n", encoding="utf-8")
    push_to_origin("remote.py", "REMOTE = 1\n")

    repository.switch_to_branch(repository.current_branch())

    assert repository.head_commit() == git(repository.path, "rev-parse", "origin/main")
    assert (repository.path / "remote.py").is_file()
    assert not (repository.path / "local.py").exists()
    assert not repository.has_changes()


def test_switching_to_a_branch_never_pushed_leaves_it_and_its_unfinished_work(
    repository: Repository,
) -> None:
    repository.create_branch("42-add-a-feature")
    before = repository.head_commit()
    (repository.path / "feature.py").write_text("FEATURE = 1\n", encoding="utf-8")

    repository.switch_to_branch(repository.current_branch())

    assert repository.head_commit() == before
    assert (repository.path / "feature.py").is_file()


def test_commit_and_push_publish_the_branch(
    repository: Repository, origin: Path
) -> None:
    repository.create_branch("42-add-a-feature")
    (repository.path / "feature.py").write_text("FEATURE = 1\n", encoding="utf-8")
    assert repository.has_changes()

    repository.commit("feat: add feature (#42)")
    commit = repository.head_commit()
    repository.push()

    assert not repository.has_changes()
    assert git(origin, "rev-parse", "42-add-a-feature") == commit
    assert git(origin, "log", "-1", "--format=%s", commit) == "feat: add feature (#42)"


def test_a_rebased_branch_is_pushed_with_force_and_only_then(
    repository: Repository,
    origin: Path,
    push_to_origin: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pushes: list[list[str]] = []
    run = process.run

    def recording(arguments: list[str], **kwargs: Any) -> str:
        if "push" in arguments:
            pushes.append(arguments[arguments.index("push") :])
        return run(arguments, **kwargs)

    monkeypatch.setattr("wonka.git.repository.run", recording)
    repository.create_branch("42-add-a-feature")
    commit_file(repository.path, "feature.py", "FEATURE = 1\n")
    repository.push()
    first = repository.head_commit()
    commit_file(repository.path, "more.py", "MORE = 1\n")
    repository.push()
    push_to_origin("remote.py", "REMOTE = 1\n")
    second = repository.head_commit()
    repository.update_onto_base()
    repository.push()

    plain = ["push", "--set-upstream", "origin", "42-add-a-feature"]
    assert (repository.path / "remote.py").is_file()
    assert git(origin, "rev-parse", "42-add-a-feature") == repository.head_commit()
    assert first != second
    assert pushes == [
        plain,
        plain,
        [*plain, f"--force-with-lease=42-add-a-feature:{second}"],
    ]


def test_a_forced_push_is_refused_when_the_remote_branch_moved_since_the_fetch(
    repository: Repository, origin: Path, push_to_origin: Callable[..., None]
) -> None:
    repository.create_branch("42-add-a-feature")
    commit_file(repository.path, "feature.py", "FEATURE = 1\n")
    repository.push()
    push_to_origin("remote.py", "REMOTE = 1\n")
    repository.update_onto_base()
    push_to_origin("theirs.py", "THEIRS = 1\n", branch="42-add-a-feature")
    theirs = git(origin, "rev-parse", "42-add-a-feature")

    with pytest.raises(GitError, match="git failed"):
        repository.push()

    assert git(origin, "rev-parse", "42-add-a-feature") == theirs


def test_update_onto_base_leaves_an_up_to_date_branch_unchanged(
    repository: Repository,
) -> None:
    repository.create_branch("42-add-a-feature")
    before = repository.head_commit()

    repository.update_onto_base()

    assert repository.head_commit() == before


def test_a_update_onto_base_that_conflicts_is_aborted(
    repository: Repository, push_to_origin: Callable[..., None]
) -> None:
    repository.create_branch("42-add-a-feature")
    commit_file(repository.path, "app.py", "answer = 1\n")
    before = repository.head_commit()
    push_to_origin("app.py", "answer = 2\n")

    assert repository.update_onto_base() is False

    assert repository.head_commit() == before
    assert repository.current_branch() == "42-add-a-feature"
    assert not repository.has_changes()


def test_switching_to_a_branch_that_diverged_takes_the_remote_and_logs_what_it_drops(
    repository: Repository,
    origin: Path,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    repository.create_branch("42-add-a-feature")
    commit_file(repository.path, "app.py", "answer = 1\n")
    repository.push()
    other = tmp_path / "other"
    git(tmp_path, "clone", "--branch", "42-add-a-feature", str(origin), str(other))
    (other / "app.py").write_text("answer = 2\n", encoding="utf-8")
    git(other, "commit", "--all", "--message", "Theirs")
    git(other, "push", "origin", "42-add-a-feature")
    (repository.path / "app.py").write_text("answer = 3\n", encoding="utf-8")
    git(repository.path, "commit", "--all", "--message", "Ours")
    ours = git(repository.path, "rev-parse", "--short", "HEAD")

    with caplog.at_level(logging.INFO, logger="wonka.git.repository"):
        repository.switch_to_branch(repository.current_branch())

    assert repository.head_commit() == git(origin, "rev-parse", "42-add-a-feature")
    assert (repository.path / "app.py").read_text(encoding="utf-8") == "answer = 2\n"
    assert (
        "Dropped commits that only the clone held, to match branch "
        f"origin/42-add-a-feature:\n{ours} Ours"
    ) in caplog.messages


def test_switch_to_branch_creates_a_new_branch_from_the_updated_default(
    repository: Repository, push_to_origin: Callable[..., None]
) -> None:
    repository.create_branch("other-work")
    push_to_origin("remote.py", "REMOTE = 1\n")

    repository.switch_to_branch("42-add-a-feature")

    assert repository.current_branch() == "42-add-a-feature"
    assert (repository.path / "remote.py").is_file()
    assert repository.commits_ahead() == 0


def test_switch_to_branch_pulls_a_branch_that_exists_on_the_remote(
    repository: Repository, origin: Path, push_to_origin: Callable[..., None]
) -> None:
    git(origin, "branch", "42-add-a-feature", "main")
    push_to_origin("feature.py", "FEATURE = 1\n", branch="42-add-a-feature")

    repository.switch_to_branch("42-add-a-feature")

    assert repository.current_branch() == "42-add-a-feature"
    assert (repository.path / "feature.py").is_file()


def _push_feature(repository: Repository) -> str:
    """Commit a feature on its own branch, push it, and return the pushed commit."""
    repository.create_branch("42-add-a-feature")
    commit_file(repository.path, "feature.py", "FEATURE = 1\n")
    git(repository.path, "push", "origin", "42-add-a-feature")
    return repository.head_commit()


def test_switch_to_branch_at_its_remote_keeps_its_unfinished_work(
    repository: Repository,
) -> None:
    pushed = _push_feature(repository)
    (repository.path / "feature.py").write_text("FEATURE = 2\n", encoding="utf-8")

    repository.switch_to_branch("42-add-a-feature")

    assert repository.head_commit() == pushed
    assert (repository.path / "feature.py").read_text(encoding="utf-8") == (
        "FEATURE = 2\n"
    )


def test_switch_to_branch_pulls_what_others_pushed_after_wonka(
    repository: Repository, push_to_origin: Callable[..., None]
) -> None:
    _push_feature(repository)
    push_to_origin("review.py", "FIX = 1\n", branch="42-add-a-feature")

    repository.switch_to_branch("42-add-a-feature")

    assert repository.head_commit() == git(
        repository.path, "rev-parse", "origin/42-add-a-feature"
    )
    assert (repository.path / "review.py").is_file()


def test_switch_to_branch_catches_up_with_its_own_push(repository: Repository) -> None:
    pushed = _push_feature(repository)
    git(repository.path, "reset", "--hard", "HEAD~1")

    repository.switch_to_branch("42-add-a-feature")

    assert repository.head_commit() == pushed


def _rewrite_on_the_remote(
    origin: Path, tmp_path: Path, *commands: tuple[str, ...]
) -> str:
    """Run git commands in another clone of the feature branch, force-push it.

    Returns the commit the remote branch ends at.
    """
    other = tmp_path / "rewriter"
    git(tmp_path, "clone", "--branch", "42-add-a-feature", str(origin), str(other))
    git(other, "config", "user.email", "person@example.com")
    git(other, "config", "user.name", "Person")
    for command in commands:
        git(other, *command)
    git(other, "push", "--force", "origin", "42-add-a-feature")
    return git(other, "rev-parse", "HEAD")


def test_switch_to_branch_goes_on_from_a_reworded_commit(
    repository: Repository, origin: Path, tmp_path: Path
) -> None:
    _push_feature(repository)
    rewritten = _rewrite_on_the_remote(
        origin,
        tmp_path,
        ("commit", "--amend", "--message", "fix: added ci workflow for web"),
    )

    repository.switch_to_branch("42-add-a-feature")

    assert repository.head_commit() == rewritten
    assert not repository.has_changes()


def test_switch_to_branch_goes_on_from_a_rewrite_rebased_onto_a_newer_base(
    repository: Repository,
    origin: Path,
    tmp_path: Path,
    push_to_origin: Callable[..., None],
) -> None:
    _push_feature(repository)
    commit_file(repository.path, "local.py", "LOCAL = 1\n")
    push_to_origin("upstream.py", "UPSTREAM = 1\n")
    rewritten = _rewrite_on_the_remote(
        origin,
        tmp_path,
        ("commit", "--amend", "--message", "feat: add a feature"),
        ("rebase", "origin/main"),
    )
    (repository.path / "feature.py").write_text("FEATURE = 2\n", encoding="utf-8")
    (repository.path / "notes.txt").write_text("draft", encoding="utf-8")

    repository.switch_to_branch("42-add-a-feature")

    assert repository.head_commit() == rewritten
    assert (repository.path / "upstream.py").is_file()
    assert not (repository.path / "local.py").exists()
    assert not (repository.path / "notes.txt").exists()
    assert not repository.has_changes()


def test_switch_to_branch_from_another_drops_uncommitted_changes(
    repository: Repository, origin: Path, push_to_origin: Callable[..., None]
) -> None:
    pushed = _push_feature(repository)
    repository.checkout("main")
    push_to_origin("feature.py", "FEATURE = 2\n", branch="42-add-a-feature")
    (repository.path / "feature.py").write_text("FEATURE = 3\n", encoding="utf-8")

    repository.switch_to_branch("42-add-a-feature")

    assert repository.head_commit() != pushed
    assert repository.head_commit() == git(origin, "rev-parse", "42-add-a-feature")
    assert not repository.has_changes()


@pytest.mark.parametrize("method", ["rebase", "merge"])
def test_a_branch_only_updated_with_the_base_holds_nothing_new_to_push(
    repository: Repository, push_to_origin: Callable[..., None], method: str
) -> None:
    repository.create_branch("42-add-a-feature")
    commit_file(repository.path, "feature.py", "FEATURE = 1\n")
    assert not repository.is_pushed()
    repository.push()
    push_to_origin("remote.py", "REMOTE = 1\n")
    repository.fetch()
    repository.update_onto_base(method)  # type: ignore[arg-type]

    assert repository.is_pushed()
    commit_file(repository.path, "more.py", "MORE = 1\n")
    assert not repository.is_pushed()
