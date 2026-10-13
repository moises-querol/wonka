from __future__ import annotations

import json
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from conftest import FakeAgentRuns
from langchain.agents.middleware.model_call_limit import ModelCallLimitExceededError

from wonka import cli, tools
from wonka.implement import command as implement_command
from wonka.tools import _pytest_command, reading_tools, repository_tools


@pytest.fixture
def tests_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        implement_command,
        "run_pytest",
        lambda repository, command_timeout: CompletedProcess([], 0, "", ""),
    )


def _plan_next_to_clone(tmp_path: Path) -> Path:
    folder = tmp_path / "42"
    (folder / "repo").mkdir(parents=True)
    plan = folder / "plan.md"
    plan.write_text("Implement it", encoding="utf-8")
    return plan


def test_implement_runs_the_agent_on_the_clone_next_to_the_plan(
    tmp_path: Path, agent_runs: FakeAgentRuns, tests_pass: None
) -> None:
    plan = _plan_next_to_clone(tmp_path)
    agent_runs.reply = "Changed app.py."

    assert cli.main(["implement", str(plan)]) == 0

    assert agent_runs.tool_names == [
        "list_files",
        "read_file",
        "write_file",
        "run_command",
    ]
    assert agent_runs.requests == [
        f"Repository: {plan.parent / 'repo'}\n\nImplementation plan:\nImplement it"
    ]
    assert (plan.parent / "report.md").read_text(encoding="utf-8") == "Changed app.py."
    assert json.loads((plan.parent / "usage.json").read_text(encoding="utf-8")) == {
        "models": {}
    }


def test_implement_writes_usage_when_the_agent_fails(
    tmp_path: Path, agent_runs: FakeAgentRuns, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = _plan_next_to_clone(tmp_path)
    (plan.parent / "usage.json").write_text('{"models": {"old": {}}}\n', "utf-8")
    agent_runs.error = ModelCallLimitExceededError(0, 5, None, 5)

    with pytest.raises(SystemExit, match="2"):
        cli.main(["implement", str(plan)])

    assert "Partial changes were kept" in capsys.readouterr().err
    assert json.loads((plan.parent / "usage.json").read_text(encoding="utf-8")) == {
        "models": {}
    }
    assert not (plan.parent / "report.md").exists()


def test_implement_reports_a_missing_clone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = tmp_path / "plan.md"
    plan.write_text("Implement it", encoding="utf-8")

    with pytest.raises(SystemExit, match="2"):
        cli.main(["implement", str(plan)])

    assert "Repository does not exist" in capsys.readouterr().err


def test_implement_returns_test_failure(
    tmp_path: Path,
    agent_runs: FakeAgentRuns,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    plan = tmp_path / "plan.md"
    plan.write_text("Implement it", encoding="utf-8")
    monkeypatch.setattr(
        implement_command,
        "run_pytest",
        lambda repository, command_timeout: CompletedProcess(
            [], 1, "failed test\n", ""
        ),
    )

    assert cli.main(["implement", str(plan), "--repository", str(repository)]) == 1
    assert "failed test" in capsys.readouterr().err


def test_reading_tools_cannot_change_the_repository(tmp_path: Path) -> None:
    assert [item.name for item in reading_tools(tmp_path)] == [
        "list_files",
        "read_file",
    ]


def test_read_file_rejects_a_link_that_leaves_the_repository(tmp_path: Path) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    (tmp_path / "outside.txt").write_text("outside secret", encoding="utf-8")
    (repository / "link.txt").symlink_to(tmp_path / "outside.txt")
    read_file = reading_tools(repository)[1]

    with pytest.raises(ValueError, match="within the repository"):
        read_file.invoke({"path": "link.txt"})


def test_repository_tools_reject_paths_outside_repository(tmp_path: Path) -> None:
    tools = {item.name: item for item in repository_tools(tmp_path, 10)}

    with pytest.raises(ValueError, match="within the repository"):
        tools["read_file"].invoke({"path": "../secret.txt"})


def test_repository_tools_write_and_run_pytest(tmp_path: Path) -> None:
    tools = {item.name: item for item in repository_tools(tmp_path, 10)}
    tools["write_file"].invoke(
        {"path": "test_sample.py", "content": "def test_ok():\n    assert True\n"}
    )

    output = tools["run_command"].invoke({"command": "pytest -q"})

    assert "exit code: 0" in output


def test_repository_tools_reject_non_pytest_command(tmp_path: Path) -> None:
    tools = {item.name: item for item in repository_tools(tmp_path, 10)}

    with pytest.raises(ValueError, match="Only pytest"):
        tools["run_command"].invoke({"command": "git status"})


def test_pytest_command_prefers_target_virtual_environment(tmp_path: Path) -> None:
    target_python = tmp_path / ".venv" / "bin" / "python"
    target_python.parent.mkdir(parents=True)
    target_python.touch()

    assert _pytest_command("pytest -q", tmp_path) == [
        str(target_python),
        "-m",
        "pytest",
        "-q",
    ]


def test_pytest_command_never_runs_uv(tmp_path: Path) -> None:
    command = _pytest_command("uv run pytest tests -q", tmp_path)

    assert command[1:] == ["-m", "pytest", "tests", "-q"]
    assert "uv" not in command


def test_repository_tools_reject_uv_commands_other_than_pytest(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError, match="Only pytest"):
        _pytest_command("uv run --with requests pytest", tmp_path)


def test_list_files_prunes_excluded_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("APP = 1\n", encoding="utf-8")
    (tmp_path / ".venv" / "lib").mkdir(parents=True)
    (tmp_path / ".venv" / "lib" / "dep.py").write_text("DEP = 1\n", "utf-8")
    visited: list[str] = []
    real_walk = tools.os.walk

    def recording_walk(root: Path) -> object:
        for current, directories, names in real_walk(root):
            visited.append(Path(current).name)
            yield current, directories, names

    monkeypatch.setattr(tools.os, "walk", recording_walk)
    listing = {item.name: item for item in repository_tools(tmp_path, 10)}[
        "list_files"
    ].invoke({"path": "."})

    assert listing.splitlines() == ["src", "src/app.py"]
    assert "lib" not in visited


def test_list_files_still_lists_lock_files(tmp_path: Path) -> None:
    (tmp_path / "uv.lock").write_text("lock", encoding="utf-8")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "mod.py").write_text("", encoding="utf-8")
    listing = {item.name: item for item in repository_tools(tmp_path, 10)}[
        "list_files"
    ].invoke({"path": "."})

    assert listing.splitlines() == ["pkg", "pkg/mod.py", "uv.lock"]
