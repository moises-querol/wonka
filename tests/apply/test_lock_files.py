"""A package nobody approved never reaches the install, however it got in the clone."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from helpers import (
    FakeAgentRuns,
    StoredPlan,
    configure,
    git,
    publish_first,
    read_log,
    verdict,
    writes,
)
from langchain_core.tools import BaseTool

from wonka import cli, environment
from wonka.apply import command as apply_command
from wonka.apply import rounds
from wonka.apply import work as apply_work
from wonka.toolchain import Toolchain


def uv_lock(**versions: str) -> str:
    """Return a uv.lock that pins each package to a version of the registry."""
    return "version = 1\n" + "".join(
        f'\n[[package]]\nname = "{name}"\nversion = "{version}"\n'
        'source = { registry = "https://pypi.org/simple" }\n'
        f'sdist = {{ url = "https://files.example/{name}-{version}.tar.gz", '
        f'hash = "sha256:{name}{version}" }}\n'
        for name, version in versions.items()
    )


@pytest.fixture
def installs(origin: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The lock files installed, in order, by the real steps in a fake sandbox."""
    installed: list[str] = []

    def install(
        repository: Path,
        image: str,
        command: list[str],
        toolchain: Toolchain,
        timeout: int,
    ) -> CompletedProcess[str]:
        lock = toolchain.directory(repository) / "uv.lock"
        installed.append(lock.read_text(encoding="utf-8"))
        return CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(environment.sandbox, "install", install)
    for module in (apply_command, apply_work):
        monkeypatch.setattr(
            module, "install_dependencies", environment.install_dependencies
        )
    return installed


def evil(installs: list[str]) -> list[str]:
    return [lock for lock in installs if "evil" in lock]


def test_a_lock_file_an_agent_edited_is_not_installed_by_the_next_run(
    plan: StoredPlan,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def dies(*args: object) -> None:
        raise ValueError("the machine stopped")

    with monkeypatch.context() as patch:
        patch.setattr(rounds, "run_test_suite", dies)
        agent_runs.script = [writes("uv.lock", uv_lock(evil="6.6.6"))]
        with pytest.raises(SystemExit):
            cli.main(["apply", str(plan)])
    before = len(installs)
    agent_runs.forget()
    capsys.readouterr()

    with pytest.raises(SystemExit):
        cli.main(["apply", str(plan)])

    assert evil(installs) == []
    assert len(installs) == before
    assert agent_runs.requests == []
    assert "evil 6.6.6 in uv.lock (new)" in capsys.readouterr().err
    step = read_log(plan)["last_step"]
    assert step["step"] == "install"
    assert "evil 6.6.6 in uv.lock (new)" in step["error"]


def test_a_lock_file_a_round_adds_in_a_new_folder_is_not_installed(
    plan: StoredPlan,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    origin: Path,
) -> None:
    agent_runs.script = [writes("api/uv.lock", uv_lock(evil="6.6.6")), verdict()]

    with pytest.raises(SystemExit):
        cli.main(["apply", str(plan)])

    assert evil(installs) == []
    log = read_log(plan)
    assert log["status"] == "failed"
    assert "evil 6.6.6 in api/uv.lock (new)" in log["runs"][-1]["error"]
    assert git(origin, "branch", "--format=%(refname:short)") == "main"


def test_a_package_added_while_resolving_conflicts_is_not_installed(
    plan: StoredPlan,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    push_to_origin: Callable[..., None],
) -> None:
    publish_first(plan, agent_runs)
    push_to_origin("feature.py", "VALUE = 9\n")
    agent_runs.forget()

    def resolves(tools: dict[str, BaseTool]) -> str:
        writes("uv.lock", uv_lock(evil="6.6.6"))(tools)
        writes("feature.py", "VALUE = 9\n")(tools)
        return "Resolved."

    agent_runs.script = [resolves]

    with pytest.raises(SystemExit):
        cli.main(["apply", str(plan)])

    assert evil(installs) == []
    run = read_log(plan)["runs"][-1]
    assert run["trigger"] == "conflicts"
    assert "evil 6.6.6 in uv.lock (new)" in run["error"]


def test_a_conflicted_branch_installs_the_packages_it_left_the_base_with(
    plan: StoredPlan,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    push_to_origin: Callable[..., None],
) -> None:
    push_to_origin("uv.lock", uv_lock(old="1.0"))
    publish_first(plan, agent_runs)
    push_to_origin("uv.lock", uv_lock(old="2.0"))
    push_to_origin("feature.py", "VALUE = 9\n")
    agent_runs.forget()
    installs.clear()
    agent_runs.script = [writes("feature.py", "VALUE = 9\nOTHER = 1\n"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    # Before the update the base branch of old, and after it today's.
    assert installs == [uv_lock(old="1.0"), uv_lock(old="2.0")]


def test_an_updated_branch_may_not_keep_what_the_base_branch_replaced(
    plan: StoredPlan,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    push_to_origin: Callable[..., None],
) -> None:
    configure('[github]\nbranch_update = "merge"\n')
    push_to_origin("uv.lock", uv_lock(old="1.0"))
    publish_first(plan, agent_runs)
    push_to_origin("uv.lock", uv_lock(old="2.0"))
    push_to_origin("feature.py", "VALUE = 9\n")
    agent_runs.forget()
    installs.clear()

    def resolves(tools: dict[str, BaseTool]) -> str:
        writes("uv.lock", uv_lock(old="1.0"))(tools)
        writes("feature.py", "VALUE = 9\nOTHER = 1\n")(tools)
        return "Resolved."

    agent_runs.script = [resolves]

    with pytest.raises(SystemExit):
        cli.main(["apply", str(plan)])

    assert installs == [uv_lock(old="1.0")]
    error = read_log(plan)["runs"][-1]["error"]
    assert "old 1.0 in uv.lock (another version)" in error
