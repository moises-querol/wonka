from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from helpers import commit_file, git

from wonka.git import GitError, Repository, process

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
