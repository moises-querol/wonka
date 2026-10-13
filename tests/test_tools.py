from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from wonka import tools
from wonka.tools import _pytest_command, reading_tools, repository_tools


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


def test_write_file_rejects_workflow_files(tmp_path: Path) -> None:
    write_file = {item.name: item for item in repository_tools(tmp_path, 10)}[
        "write_file"
    ]

    with pytest.raises(ValueError, match="Workflow files"):
        write_file.invoke({"path": ".github/workflows/ci.yml", "content": "on: push"})

    assert not (tmp_path / ".github").exists()


def test_tests_run_without_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GH_TOKEN", "secret")
    (tmp_path / "test_env.py").write_text(
        "import os\n\n\ndef test_no_credentials():\n"
        "    assert 'GH_TOKEN' not in os.environ\n"
        "    assert 'OPENAI_API_KEY' not in os.environ\n",
        encoding="utf-8",
    )
    run_command = {item.name: item for item in repository_tools(tmp_path, 30)}[
        "run_command"
    ]

    assert "exit code: 0" in run_command.invoke({"command": "pytest -q"})
    assert tools.run_pytest(tmp_path, 30).returncode == 0
    assert not (tmp_path / "__pycache__").exists()


def test_run_command_reports_a_timeout_to_the_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def timed_out(arguments: list[str], **kwargs: object) -> object:
        raise subprocess.TimeoutExpired(arguments, 10)

    monkeypatch.setattr(tools.subprocess, "run", timed_out)
    run_command = {item.name: item for item in repository_tools(tmp_path, 10)}[
        "run_command"
    ]

    assert "did not finish within 10 seconds" in run_command.invoke(
        {"command": "pytest"}
    )
