from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest
from fake_github import FakeGitHub
from helpers import commit_file, configure, git

from wonka import settings
from wonka.git import GitError, GitHub, Repository
from wonka.repository_settings import (
    Loaded,
    comment,
    load,
    record,
    report,
)
from wonka.repository_settings import (
    configure as configure_step,
)
from wonka.toolchain import Toolchain

GOOD = "version: 1\npull_requests:\n  draft: never\n"


@pytest.fixture
def seed(origin: Path, tmp_path: Path) -> Path:
    """A clone of the remote to push commits from."""
    path = tmp_path / "pusher"
    git(tmp_path, "clone", str(origin), str(path))
    return path


@pytest.fixture
def clone(origin: Path, tmp_path: Path) -> Callable[[], Repository]:
    """Clone the remote for a step, as fetched at the time of the call."""

    def make() -> Repository:
        repository = Repository.clone(str(origin), tmp_path / "clone")
        repository.fetch()
        return repository

    return make


def push(seed: Path, name: str, content: str, branch: str = "main") -> None:
    commit_file(seed, name, content)
    git(seed, "push", "origin", f"HEAD:{branch}")


def test_no_file_leaves_the_operators_settings(
    clone: Callable[[], Repository],
) -> None:
    assert load(clone(), "acme/widgets", settings.config()) == Loaded()


def test_the_file_is_read_from_the_default_branch(
    seed: Path, clone: Callable[[], Repository]
) -> None:
    push(seed, ".wonka.yaml", GOOD)

    loaded = load(clone(), "acme/widgets", settings.config())

    assert loaded.file is not None
    assert loaded.file.draft == "never"
    assert loaded.name == ".wonka.yaml"
    assert loaded.blob == git(seed, "rev-parse", "HEAD:.wonka.yaml")
    assert not loaded.problems


def test_a_pull_request_that_edits_the_file_keeps_the_default_branchs(
    seed: Path, clone: Callable[[], Repository]
) -> None:
    push(seed, ".wonka.yaml", GOOD)
    git(seed, "switch", "--create", "wonka/42-change")
    push(seed, ".wonka.yaml", GOOD.replace("never", "always"), "wonka/42-change")
    repository = clone()
    git(repository.path, "switch", "wonka/42-change")
    # Even an uncommitted change in the clone is not read.
    (repository.path / ".wonka.yaml").write_text("version: 1\nnope: 1\n")

    loaded = load(repository, "acme/widgets", settings.config())

    assert loaded.file is not None
    assert loaded.file.draft == "never"


def test_the_yml_name_is_read_too(seed: Path, clone: Callable[[], Repository]) -> None:
    push(seed, ".wonka.yml", GOOD)

    loaded = load(clone(), "acme/widgets", settings.config())

    assert loaded.name == ".wonka.yml"
    assert loaded.file is not None


def test_with_both_names_yaml_wins_and_the_log_notes_yml(
    seed: Path, clone: Callable[[], Repository]
) -> None:
    push(seed, ".wonka.yaml", GOOD)
    push(seed, ".wonka.yml", "version: 1\npull_requests:\n  draft: always\n")

    loaded = load(clone(), "acme/widgets", settings.config())
    log: Any = {}
    record(log, loaded)

    assert loaded.file is not None
    assert loaded.file.draft == "never"
    assert log["settings"]["notes"] == [
        ".wonka.yml was ignored: .wonka.yaml is there too."
    ]


def test_the_log_says_which_settings_file_was_ignored(
    seed: Path, clone: Callable[[], Repository], caplog: pytest.LogCaptureFixture
) -> None:
    push(seed, ".wonka.yaml", GOOD)
    push(seed, ".wonka.yml", GOOD)

    with settings.repository_scope():
        configure_step(clone(), "acme/widgets")

    (record,) = caplog.records
    assert (record.levelname, record.getMessage()) == (
        "WARNING",
        "Ignored the settings file .wonka.yml because .wonka.yaml is there too",
    )


def test_a_symbolic_link_is_refused_unread(
    seed: Path, clone: Callable[[], Repository]
) -> None:
    (seed / ".wonka.yaml").symlink_to("/etc/passwd")
    git(seed, "add", "--all")
    git(seed, "commit", "--message", "Link the file")
    git(seed, "push", "origin", "HEAD:main")

    loaded = load(clone(), "acme/widgets", settings.config())

    assert loaded.file is None
    assert loaded.problems == (
        ".wonka.yaml: is a symbolic link, which Wonka never follows",
    )


def test_a_file_over_64_kib_is_refused_unread(
    seed: Path, clone: Callable[[], Repository]
) -> None:
    push(seed, ".wonka.yaml", GOOD + "#" * (64 * 1024))

    loaded = load(clone(), "acme/widgets", settings.config())

    assert loaded.file is None
    assert "more than the 65,536 Wonka reads" in loaded.problems[0]


def test_a_file_that_is_not_utf8_is_an_error(
    seed: Path, clone: Callable[[], Repository]
) -> None:
    (seed / ".wonka.yaml").write_bytes(b"version: 1\n# \xff\n")
    git(seed, "add", "--all")
    git(seed, "commit", "--message", "Add bytes")
    git(seed, "push", "origin", "HEAD:main")

    loaded = load(clone(), "acme/widgets", settings.config())

    assert loaded.problems == (".wonka.yaml: is not UTF-8 text",)


def test_an_invalid_file_applies_nothing(
    seed: Path, clone: Callable[[], Repository]
) -> None:
    configure('[github]\ndraft = "always"\n')
    push(seed, ".wonka.yaml", GOOD + "  squash: perhaps\n")

    with settings.repository_scope():
        loaded = configure_step(clone(), "acme/widgets")

        assert settings.draft_mode() == "always"
        assert settings.repository_file() is None
    assert loaded.problems == (
        ".wonka.yaml: pull_requests.squash: must be true or false, not 'perhaps'",
    )


def test_a_base_branch_the_repository_lacks_is_an_error(
    seed: Path, clone: Callable[[], Repository]
) -> None:
    push(seed, ".wonka.yaml", "version: 1\npull_requests:\n  base_branch: dev\n")

    loaded = load(clone(), "acme/widgets", settings.config())

    assert loaded.problems == (
        ".wonka.yaml: pull_requests.base_branch: acme/widgets has no branch 'dev'",
    )


def test_the_base_branch_of_the_file_becomes_the_clones(
    origin: Path, seed: Path, clone: Callable[[], Repository]
) -> None:
    git(origin, "branch", "develop", "main")
    push(seed, ".wonka.yaml", "version: 1\npull_requests:\n  base_branch: develop\n")

    with settings.repository_scope():
        repository = clone()
        configure_step(repository, "acme/widgets")

        assert repository.base_branch() == "develop"


def test_the_log_records_each_setting_and_its_source(
    seed: Path, clone: Callable[[], Repository]
) -> None:
    configure('[github]\nsquash = false\nauto_merge = "S"\n')
    push(
        seed,
        ".wonka.yaml",
        "version: 1\npull_requests:\n  draft: never\nmerging:\n  auto_merge: M\n",
    )
    log: Any = {}

    with settings.repository_scope():
        loaded = configure_step(clone(), "acme/widgets")
        toolchain = Toolchain("python", "ghcr.io/x/uv", "uv sync", "pytest")
        record(log, loaded, [toolchain])

    entry = log["settings"]
    assert entry["file"] == ".wonka.yaml"
    values = entry["values"]
    assert values["pull_requests.draft"] == {"value": "never", "source": "repository"}
    assert values["pull_requests.squash"] == {"value": False, "source": "config"}
    # Capped at the operator's value, which is what applies.
    assert values["merging.auto_merge"] == {"value": "S", "source": "config"}
    assert values["merging.skip_checks"] == {
        "value": [".github/dependabot.yml"],
        "source": "default",
    }
    assert values["roles.implement"]["source"] == "default"
    assert entry["toolchains"] == [
        {
            "folder": ".",
            "toolchain": "python",
            "image": "ghcr.io/x/uv",
            "source": "default",
        }
    ]


def problem(blob: str = "b1") -> Loaded:
    return Loaded(
        name=".wonka.yaml",
        blob=blob,
        problems=(".wonka.yaml: merging.auto_merge: yolo is the operator's alone",),
    )


def test_the_error_is_commented_once_until_the_file_changes() -> None:
    github = FakeGitHub()
    client = cast(GitHub, github)
    log: Any = {}

    report(client, log, problem(), "acme/widgets", 42)
    report(client, log, problem(), "acme/widgets", 42)

    assert [number for number, _ in github.replies] == [42]
    assert "merging.auto_merge: yolo" in github.replies[0][1]
    assert log["repository_file_reported"] == "b1"

    report(client, log, problem("b2"), "acme/widgets", 7)

    assert [number for number, _ in github.replies] == [42, 7]


def test_a_valid_file_is_never_commented() -> None:
    github = FakeGitHub()
    client = cast(GitHub, github)

    report(client, {}, Loaded(name=".wonka.yaml", blob="b1"), "acme/widgets", 42)

    assert github.replies == []


def test_a_failed_comment_is_tried_by_the_next_step() -> None:
    github = FakeGitHub()
    client = cast(GitHub, github)
    github.write_failures["comment"] = GitError("gh failed: HTTP 502")
    log: Any = {}

    report(client, log, problem(), "acme/widgets", 42)

    assert "repository_file_reported" not in log


def test_the_comment_fences_the_errors_whatever_they_hold() -> None:
    loaded = Loaded(name=".wonka.yaml", problems=("x: ```` and ``",))

    assert "`````text\nx: ```` and ``\n`````" in comment(loaded)


def test_steps_on_two_repositories_at_once_apply_their_own_files(
    tmp_path: Path,
) -> None:
    configure('[github]\nauto_merge = "M"\n')
    clones = {}
    for name, draft in (("widgets", "never"), ("gadgets", "always")):
        seed = tmp_path / f"{name}-seed"
        seed.mkdir()
        git(seed, "init", "--initial-branch", "main")
        commit_file(
            seed,
            ".wonka.yaml",
            f"version: 1\npull_requests:\n  draft: {draft}\n"
            f"merging:\n  skip_checks: [{name}]\n",
        )
        remote = tmp_path / f"{name}.git"
        git(tmp_path, "clone", "--bare", str(seed), str(remote))
        clones[name] = Repository.clone(str(remote), tmp_path / f"{name}-clone")
    both = threading.Barrier(2)
    seen: dict[str, tuple[object, ...]] = {}
    errors: list[BaseException] = []

    def step(name: str) -> None:
        try:
            with settings.repository_scope():
                repository = clones[name]
                repository.fetch()
                configure_step(repository, f"acme/{name}")
                # Both steps have applied their file before either reads one.
                both.wait(timeout=10)
                seen[name] = (settings.draft_mode(), settings.skipped_checks())
                both.wait(timeout=10)
        except BaseException as error:
            errors.append(error)

    threads = [threading.Thread(target=step, args=(name,)) for name in clones]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors
    assert seen == {
        "widgets": ("never", ("widgets",)),
        "gadgets": ("always", ("gadgets",)),
    }
    assert settings.repository_file() is None
