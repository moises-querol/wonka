from __future__ import annotations

import logging
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from helpers import commit_file, git

from wonka.git import GitError, Identity, Repository, process


@pytest.fixture
def repository(origin: Path, tmp_path: Path) -> Repository:
    return Repository.clone(str(origin), tmp_path / "workspace" / "repo")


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


def test_switching_to_the_current_branch_brings_remote_commits_and_keeps_local_work(
    repository: Repository, push_to_origin: Callable[..., None]
) -> None:
    commit_file(repository.path, "local.py", "LOCAL = 1\n")
    (repository.path / "app.py").write_text("answer = 43\n", encoding="utf-8")
    push_to_origin("remote.py", "REMOTE = 1\n")

    repository.switch_to_branch(repository.current_branch())

    assert (repository.path / "remote.py").is_file()
    assert (repository.path / "local.py").is_file()
    assert (repository.path / "app.py").read_text(encoding="utf-8") == "answer = 43\n"


def test_switching_to_a_branch_never_pushed_leaves_it(repository: Repository) -> None:
    repository.create_branch("42-add-a-feature")
    before = repository.head_commit()

    repository.switch_to_branch(repository.current_branch())

    assert repository.head_commit() == before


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


def test_a_conflict_when_pulling_the_branch_s_remote_is_reported(
    repository: Repository, origin: Path, tmp_path: Path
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

    with pytest.raises(GitError, match="Could not rebase 42-add-a-feature") as error:
        repository.switch_to_branch(repository.current_branch())

    commits = str(error.value).splitlines()[-2:]
    assert sorted((line[0], line.split()[-1]) for line in commits) == [
        ("<", "Ours"),
        (">", "Theirs"),
    ]
    assert (repository.path / "app.py").read_text(encoding="utf-8") == "answer = 3\n"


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
    with pytest.raises(GitError) as raised:
        repository._rebase("origin/missing")

    assert "invalid upstream" in str(raised.value)
    assert "Resolve the conflicts" not in str(raised.value)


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


def test_switch_to_branch_keeps_its_own_push_rebased_onto_a_newer_default(
    repository: Repository, push_to_origin: Callable[..., None]
) -> None:
    pushed = _push_feature(repository)
    push_to_origin("remote.py", "REMOTE = 1\n")
    assert repository.update_onto_base()
    rebased = repository.head_commit()

    repository.switch_to_branch("42-add-a-feature", pushed)

    assert repository.head_commit() == rebased
    assert (repository.path / "remote.py").is_file()


def test_switch_to_branch_pulls_what_others_pushed_after_wonka(
    repository: Repository, push_to_origin: Callable[..., None]
) -> None:
    pushed = _push_feature(repository)
    push_to_origin("review.py", "FIX = 1\n", branch="42-add-a-feature")

    repository.switch_to_branch("42-add-a-feature", pushed)

    assert (repository.path / "review.py").is_file()


def test_switch_to_branch_catches_up_with_its_own_push(repository: Repository) -> None:
    pushed = _push_feature(repository)
    git(repository.path, "reset", "--hard", "HEAD~1")

    repository.switch_to_branch("42-add-a-feature", pushed)

    assert repository.head_commit() == pushed


def _rebase_after_a_person_pushed(
    repository: Repository, push_to_origin: Callable[..., None]
) -> str:
    """Leave a resolved rebase unpushed under a push Wonka did not record.

    Returns the commit Wonka last pushed. The conflict makes the rebased commit
    differ from the pushed one, so replaying either on the other conflicts.
    """
    repository.create_branch("42-add-a-feature")
    commit_file(repository.path, "app.py", "answer = 1\n")
    git(repository.path, "push", "origin", "42-add-a-feature")
    pushed = repository.head_commit()
    push_to_origin("review.py", "FIX = 1\n", branch="42-add-a-feature")
    repository.switch_to_branch("42-add-a-feature", pushed)
    push_to_origin("app.py", "answer = 2\n")
    repository.fetch()
    assert repository.start_update() is not None
    (repository.path / "app.py").write_text("answer = 3\n", encoding="utf-8")
    git(repository.path, "add", "app.py")
    git(repository.path, "-c", "core.editor=true", "rebase", "--continue")
    return pushed


def test_switch_to_branch_keeps_an_unpushed_rebase_after_a_person_pushed(
    repository: Repository, origin: Path, push_to_origin: Callable[..., None]
) -> None:
    pushed = _rebase_after_a_person_pushed(repository, push_to_origin)
    rebased = repository.head_commit()

    repository.switch_to_branch("42-add-a-feature", pushed)

    assert repository.head_commit() == rebased
    repository.push()
    assert git(origin, "rev-parse", "42-add-a-feature") == rebased


def test_switch_to_branch_keeps_new_commits_on_an_unpushed_rebase(
    repository: Repository, push_to_origin: Callable[..., None]
) -> None:
    pushed = _rebase_after_a_person_pushed(repository, push_to_origin)
    commit_file(repository.path, "new.py", "NEW = 1\n")
    head = repository.head_commit()

    repository.switch_to_branch("42-add-a-feature", pushed)

    assert repository.head_commit() == head


def test_switch_to_branch_drops_an_unpushed_rebase_when_a_person_pushes_again(
    repository: Repository, push_to_origin: Callable[..., None]
) -> None:
    pushed = _rebase_after_a_person_pushed(repository, push_to_origin)
    push_to_origin("again.py", "AGAIN = 1\n", branch="42-add-a-feature")
    (repository.path / "notes.txt").write_text("kept", encoding="utf-8")

    repository.switch_to_branch("42-add-a-feature", pushed)

    assert repository.head_commit() == git(
        repository.path, "rev-parse", "origin/42-add-a-feature"
    )
    assert (repository.path / "again.py").is_file()
    assert (repository.path / "notes.txt").read_text(encoding="utf-8") == "kept"


def test_switch_to_branch_refuses_to_overwrite_uncommitted_changes_it_would_lose(
    repository: Repository, push_to_origin: Callable[..., None]
) -> None:
    pushed = _rebase_after_a_person_pushed(repository, push_to_origin)
    rebased = repository.head_commit()
    push_to_origin("again.py", "AGAIN = 1\n", branch="42-add-a-feature")
    (repository.path / "app.py").write_text("answer = 4\n", encoding="utf-8")

    with pytest.raises(GitError, match="git failed"):
        repository.switch_to_branch("42-add-a-feature", pushed)

    assert repository.head_commit() == rebased
    assert (repository.path / "app.py").read_text(encoding="utf-8") == "answer = 4\n"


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


HELPER = "!gh auth git-credential"


def _record_commands(
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[list[str], dict[str, str]]]:
    """Record the arguments and environment of each command, then run it."""
    calls: list[tuple[list[str], dict[str, str]]] = []
    real_run = process.subprocess.run

    def recording_run(arguments: list[str], **kwargs: Any) -> Any:
        calls.append((arguments, kwargs["env"]))
        return real_run(arguments, **kwargs)

    monkeypatch.setattr(process.subprocess, "run", recording_run)
    return calls


def _authenticated(environment: dict[str, str]) -> bool:
    """Whether git in this environment asks only gh for credentials."""
    count = int(environment["GIT_CONFIG_COUNT"])
    helpers = [
        environment[f"GIT_CONFIG_VALUE_{index}"]
        for index in range(count)
        if environment[f"GIT_CONFIG_KEY_{index}"] == "credential.helper"
    ]
    return helpers == ["", HELPER]


def test_every_git_command_authenticates_through_gh_without_prompting(
    repository: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _record_commands(monkeypatch)

    repository.fetch()
    repository.current_branch()

    assert len(calls) == 2
    for arguments, environment in calls:
        assert _authenticated(environment)
        assert environment["GIT_TERMINAL_PROMPT"] == "0"
        assert not any("credential" in argument for argument in arguments)


def test_a_rebase_and_a_merge_can_download_missing_objects_with_the_token(
    repository: Repository,
    push_to_origin: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository.credentials = lambda: {"GH_TOKEN": "app-secret"}
    repository.create_branch("42-add-a-feature")
    commit_file(repository.path, "feature.py", "FEATURE = 1\n")
    push_to_origin("remote.py", "REMOTE = 1\n")
    repository.fetch()
    calls = _record_commands(monkeypatch)

    assert repository.start_update("rebase") is None
    assert repository.start_update("merge") is None
    repository.has_foreign_commit()

    commands = {arguments[1] for arguments, _ in calls}
    assert {"rebase", "merge", "cat-file"} <= commands
    for arguments, environment in calls:
        assert _authenticated(environment)
        assert environment["GH_TOKEN"] == "app-secret"
        assert not any("credential" in argument for argument in arguments)
        assert not any("app-secret" in argument for argument in arguments)
    config = (repository.path / ".git" / "config").read_text(encoding="utf-8")
    assert "credential" not in config
    assert "app-secret" not in config


def test_a_partial_clone_reads_a_file_it_had_not_downloaded(
    origin: Path, tmp_path: Path, push_to_origin: Callable[..., None]
) -> None:
    git(origin, "config", "uploadpack.allowFilter", "true")
    repository = Repository.clone(origin.as_uri(), tmp_path / "repo")
    push_to_origin("app.py", "answer = 43\n")
    repository.fetch()
    missing = git(
        repository.path, "rev-list", "--objects", "--missing=print", "origin/main"
    )
    assert any(line.startswith("?") for line in missing.splitlines())

    assert repository.update_onto_base("merge")

    assert (repository.path / "app.py").read_text(encoding="utf-8") == ("answer = 43\n")


def test_the_hosts_git_configuration_cannot_reroute_the_remote(
    repository: Repository,
    origin: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Like `url.git@github.com:.insteadOf https://github.com/`, which sends
    # pushes over the user's SSH key instead of the account's token.
    host_config = tmp_path / "gitconfig"
    host_config.write_text(
        f'[url "{tmp_path / "elsewhere.git"}"]\n\tinsteadOf = {origin}\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(host_config))
    repository.create_branch("feature")
    commit_file(repository.path, "feature.py", "x = 1\n")

    repository.fetch()
    repository.push()

    assert "refs/heads/feature" in git(origin, "show-ref")


def test_network_commands_receive_the_enterprise_account_environment(
    repository: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository.credentials = lambda: {
        "GH_HOST": "ghe.example.com",
        "GH_ENTERPRISE_TOKEN": "enterprise-secret",
    }
    calls: list[tuple[list[str], dict[str, str]]] = []
    real_run = process.run

    def recording(arguments: list[str], **kwargs: Any) -> str:
        calls.append((arguments, kwargs["environment"]))
        return real_run(arguments, **kwargs)

    monkeypatch.setattr("wonka.git.repository.run", recording)

    repository.fetch()
    repository.push()

    network = [call for call in calls if call[0][1] in {"fetch", "push"}]
    assert len(network) == 2
    for arguments, environment in network:
        assert _authenticated(environment)
        assert environment["GH_HOST"] == "ghe.example.com"
        assert environment["GH_ENTERPRISE_TOKEN"] == "enterprise-secret"
        assert all("enterprise-secret" not in argument for argument in arguments)


def test_missing_program_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "")

    with pytest.raises(GitError, match="git is not installed"):
        process.run(["git", "--version"], timeout=5)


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


def test_switching_to_a_branch_keeps_a_merge_commit_not_pushed_yet(
    repository: Repository, origin: Path, tmp_path: Path
) -> None:
    repository.create_branch("42-add-a-feature")
    commit_file(repository.path, "feature.py", "FEATURE = 1\n")
    repository.push()
    other = tmp_path / "other"
    git(tmp_path, "clone", str(origin), str(other))
    commit_file(other, "upstream.py", "UPSTREAM = 1\n")
    git(other, "push", "origin", "main")
    git(other, "switch", "42-add-a-feature")
    commit_file(other, "review.py", "REVIEW = 1\n")
    git(other, "push", "origin", "42-add-a-feature")
    assert repository.update_onto_base("merge")

    repository.switch_to_branch(repository.current_branch())

    assert git(repository.path, "rev-list", "--merges", "--count", "HEAD") == "1"
    for name in ("feature.py", "upstream.py", "review.py"):
        assert (repository.path / name).is_file()


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    waited: list[float] = []
    monkeypatch.setattr(process, "sleep", waited.append)
    return waited


def _failing_first(
    monkeypatch: pytest.MonkeyPatch, failure: str, *, leaves: Path | None = None
) -> list[list[str]]:
    """Make the first network command fail with `failure`, then run for real."""
    calls: list[list[str]] = []
    real_run = process.run

    def flaky(arguments: list[str], **kwargs: Any) -> str:
        if arguments[1] in {"clone", "fetch", "push"}:
            calls.append(arguments)
            if len(calls) == 1:
                if leaves:
                    (leaves / ".git").mkdir(parents=True)
                raise GitError(failure)
        return real_run(arguments, **kwargs)

    monkeypatch.setattr("wonka.git.repository.run", flaky)
    return calls


def test_a_network_failure_of_a_push_is_retried(
    repository: Repository,
    origin: Path,
    monkeypatch: pytest.MonkeyPatch,
    waits: list[float],
) -> None:
    calls = _failing_first(
        monkeypatch, "git failed: Could not resolve host: github.com"
    )
    repository.create_branch("42-add-a-feature")
    commit_file(repository.path, "feature.py", "FEATURE = 1\n")

    repository.push()

    assert len(calls) == 2
    assert len(waits) == 1
    assert git(origin, "rev-parse", "42-add-a-feature") == repository.head_commit()


def test_a_rejected_push_is_not_retried(
    repository: Repository, monkeypatch: pytest.MonkeyPatch, waits: list[float]
) -> None:
    calls = _failing_first(monkeypatch, "git failed: ! [rejected] (stale info)")
    repository.create_branch("42-add-a-feature")

    with pytest.raises(GitError, match="stale info"):
        repository.push()

    assert len(calls) == 1
    assert waits == []


def test_a_clone_killed_at_its_limit_starts_over(
    origin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "clone"
    calls = _failing_first(
        monkeypatch, "git did not finish within 300 seconds.", leaves=path
    )

    repository = Repository.clone(str(origin), path)

    assert len(calls) == 2
    assert repository.exists()
    assert (path / "app.py").is_file()
