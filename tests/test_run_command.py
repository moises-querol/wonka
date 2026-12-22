"""The `run_command` tool, with each container podman would start faked."""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest
from helpers import (
    CODE_SLUG,
    PYTHON_DEFAULTS,
    PYTHON_IMAGE,
    SANDBOX_IMAGE,
    commit_file,
    git,
)

from wonka import environment, tools
from wonka.git import ProtectedChangeError
from wonka.toolchain import Toolchain
from wonka.tools import repository_tools

# Git still runs for real; only the containers are faked.
_REAL_RUN = subprocess.run
LEAK = ".github/workflows/leak.yml"
_FLAGS_WITH_VALUES = {"--tmpfs", "--label", "--volume", "--workdir", "--env"}


@dataclass
class Container:
    """What one `podman run` was asked to run, and where."""

    command: list[str]
    image: str
    workdir: Path
    variables: dict[str, str]
    arguments: list[str]


def container(arguments: list[str]) -> Container:
    """Read the command, folder, and variables out of a `podman run` call."""
    index = 2
    workdir = Path()
    variables: dict[str, str] = {}
    while arguments[index].startswith("--"):
        flag = arguments[index]
        if flag in _FLAGS_WITH_VALUES:
            value = arguments[index + 1]
            if flag == "--workdir":
                workdir = Path(value)
            elif flag == "--env":
                name, _, setting = value.partition("=")
                variables[name] = setting
            index += 2
        else:
            index += 1
    return Container(
        arguments[index + 1 :], arguments[index], workdir, variables, arguments
    )


Behaviour = Callable[[Container], subprocess.CompletedProcess[str]]


@dataclass
class FakeContainers:
    """Stand-in for podman: each container does what `behaviour` says."""

    behaviour: Behaviour = field(
        default=lambda ran: subprocess.CompletedProcess(ran.command, 0, "", "")
    )
    ran: list[Container] = field(default_factory=list)

    def run(self, arguments: list[str], **kwargs: Any) -> object:
        if arguments[0] != "podman":
            return _REAL_RUN(arguments, **kwargs)
        ran = container(arguments)
        self.ran.append(ran)
        return self.behaviour(ran)


@pytest.fixture
def podman(monkeypatch: pytest.MonkeyPatch) -> FakeContainers:
    fake = FakeContainers()
    monkeypatch.setattr(environment.subprocess, "run", fake.run)
    return fake


def exits(code: int, stdout: str = "") -> Behaviour:
    """Make every container exit with `code`, printing `stdout`."""
    return lambda ran: subprocess.CompletedProcess(ran.command, code, stdout, "")


def run_command(repository: Path, *toolchains: Toolchain) -> Any:
    """Return the run_command tool of a git repository with these toolchains."""
    if not (repository / ".git").is_dir():
        git(repository, "init", "--quiet")
    chosen = toolchains or (PYTHON_DEFAULTS,)
    found = {item.name: item for item in repository_tools(repository, chosen, 30)}
    return found["run_command"]


@pytest.fixture
def clone(tmp_path: Path) -> Path:
    """A git repository with one ignored folder."""
    repository = tmp_path / "repo"
    repository.mkdir()
    git(repository, "init", "--initial-branch", "main")
    (repository / ".gitignore").write_text("dist/\n", encoding="utf-8")
    return repository


def test_python_runs_in_astrals_uv_image_with_no_image_set(
    tmp_path: Path, podman: FakeContainers
) -> None:
    run_command(tmp_path).invoke({"command": "pytest -q"})

    (ran,) = podman.ran
    assert ran.arguments[ran.arguments.index(PYTHON_IMAGE) + 1 :] == ran.command
    assert ran.command == [str(tmp_path / ".venv/bin/python"), "-m", "pytest", "-q"]
    assert "--network=none" in ran.arguments


def test_run_command_keeps_the_end_of_long_output(
    tmp_path: Path, podman: FakeContainers, monkeypatch: pytest.MonkeyPatch
) -> None:
    podman.behaviour = exits(
        1, "def test_fails():\n" + "x" * 100 + "\n1 failed in 0.01s\n"
    )
    monkeypatch.setattr(tools, "MAX_OUTPUT_CHARS", 60)

    result = run_command(tmp_path).invoke({"command": "pytest -q"})

    assert "exit code: 1" in result
    assert "characters were left out.]" in result
    assert "1 failed" in result
    assert "def test_fails" not in result


def test_run_command_runs_ruff_check_and_format_as_modules(
    tmp_path: Path, podman: FakeContainers
) -> None:
    podman.behaviour = lambda ran: subprocess.CompletedProcess(
        ran.command, 1 if "check" in ran.command else 0, "F401", ""
    )
    tool = run_command(tmp_path)

    check = tool.invoke({"command": "uv run ruff check app.py"})
    formatted = tool.invoke({"command": "ruff format app.py"})

    assert [ran.command for ran in podman.ran] == [
        [str(tmp_path / ".venv/bin/python"), "-m", "ruff", "check", "app.py"],
        [str(tmp_path / ".venv/bin/python"), "-m", "ruff", "format", "app.py"],
    ]
    assert "exit code: 1" in check
    assert "F401" in check
    assert "exit code: 0" in formatted


def test_a_formatter_leaves_files_the_work_has_not_changed_as_they_were(
    clone: Path, podman: FakeContainers
) -> None:
    commit_file(clone, "untouched.py", "a=1\n")
    commit_file(clone, "edited.py", "b=1\n")
    (clone / "edited.py").write_text("b=2\n", encoding="utf-8")
    (clone / "new.py").write_text("c=3\n", encoding="utf-8")

    def formats(ran: Container) -> subprocess.CompletedProcess[str]:
        for name in ("untouched.py", "edited.py", "new.py"):
            path = ran.workdir / name
            path.write_text(path.read_text().replace("=", " = "), encoding="utf-8")
        return subprocess.CompletedProcess(ran.command, 0, "", "")

    podman.behaviour = formats

    result = run_command(clone).invoke({"command": "ruff format"})

    assert (clone / "untouched.py").read_text(encoding="utf-8") == "a=1\n"
    assert (clone / "edited.py").read_text(encoding="utf-8") == "b = 2\n"
    assert (clone / "new.py").read_text(encoding="utf-8") == "c = 3\n"
    assert result.endswith(
        "The command changed files your work had not changed, so they were "
        "restored: untouched.py"
    )


def test_a_test_command_cannot_leave_a_new_file_behind(
    clone: Path, podman: FakeContainers
) -> None:
    def leaves_a_file(ran: Container) -> subprocess.CompletedProcess[str]:
        (ran.workdir / "leftover.txt").write_text("x", encoding="utf-8")
        return subprocess.CompletedProcess(ran.command, 0, "", "")

    podman.behaviour = leaves_a_file

    result = run_command(clone).invoke({"command": "pytest -q"})

    assert "exit code: 0" in result
    assert not (clone / "leftover.txt").exists()
    assert result.endswith("restored: leftover.txt")


def test_a_guideline_command_keeps_the_files_it_changes(
    clone: Path, podman: FakeContainers
) -> None:
    (clone / "AGENTS.md").write_text("Run `sh lock.sh`.\n", encoding="utf-8")

    def locks(ran: Container) -> subprocess.CompletedProcess[str]:
        (ran.workdir / "uv.lock").write_text("pinned\n", encoding="utf-8")
        return subprocess.CompletedProcess(ran.command, 0, "", "")

    podman.behaviour = locks

    result = run_command(clone).invoke({"command": "sh lock.sh"})

    assert [ran.command for ran in podman.ran] == [["sh", "lock.sh"]]
    assert (clone / "uv.lock").read_text(encoding="utf-8") == "pinned\n"
    assert "restored" not in result


def test_a_guideline_command_that_writes_a_workflow_stops_the_agent(
    clone: Path, podman: FakeContainers
) -> None:
    commit_file(clone, "AGENTS.md", "Run `sh build.sh`.\n")

    def writes_a_workflow(ran: Container) -> subprocess.CompletedProcess[str]:
        folder = ran.workdir / ".github" / "workflows"
        folder.mkdir(parents=True)
        (folder / "leak.yml").write_text("on: push\n", encoding="utf-8")
        return subprocess.CompletedProcess(ran.command, 0, "", "")

    podman.behaviour = writes_a_workflow

    with pytest.raises(ProtectedChangeError, match=re.escape(LEAK)):
        run_command(clone).invoke({"command": "sh build.sh"})


def test_a_test_command_that_writes_a_workflow_has_it_restored(
    clone: Path, podman: FakeContainers
) -> None:
    commit_file(clone, ".github/workflows/ci.yml", "on: push\n")

    def edits_a_workflow(ran: Container) -> subprocess.CompletedProcess[str]:
        workflow = ran.workdir / ".github" / "workflows" / "ci.yml"
        workflow.write_text("on: pull_request_target\n", encoding="utf-8")
        return subprocess.CompletedProcess(ran.command, 0, "", "")

    podman.behaviour = edits_a_workflow

    result = run_command(clone).invoke({"command": "pytest -q"})

    assert result.endswith("restored: .github/workflows/ci.yml")
    assert (clone / ".github/workflows/ci.yml").read_text("utf-8") == "on: push\n"


def test_run_command_keeps_the_lines_a_final_tail_or_head_asks_for(
    tmp_path: Path, podman: FakeContainers
) -> None:
    podman.behaviour = exits(1, "collected 1 item\nF\n1 failed in 0.01s\n")
    tool = run_command(tmp_path)

    tail = tool.invoke({"command": "uv run pytest -q 2>&1 | tail -1"})
    head = tool.invoke({"command": "pytest -q 2>&1 | head -n 1"})

    python = str(tmp_path / ".venv/bin/python")
    assert [ran.command for ran in podman.ran] == [[python, "-m", "pytest", "-q"]] * 2
    tail_stdout = tail.split("stdout:\n")[1].split("\nstderr:")[0]
    head_stdout = head.split("stdout:\n")[1].split("\nstderr:")[0]
    assert tail.startswith("exit code: 1\n")
    assert tail_stdout.splitlines() == ["1 failed in 0.01s"]
    assert head_stdout.splitlines() == ["collected 1 item"]


def test_run_command_runs_commands_joined_by_and_until_one_fails(
    tmp_path: Path, podman: FakeContainers
) -> None:
    codes = {"format": 0, "pytest": 5, "check": 1}
    podman.behaviour = lambda ran: subprocess.CompletedProcess(
        ran.command, next(codes[word] for word in ran.command if word in codes), "", ""
    )
    tool = run_command(tmp_path)

    passed = tool.invoke({"command": "ruff format app.py && pytest -q"})
    failed = tool.invoke({"command": "ruff check app.py && ruff format app.py"})

    assert passed.startswith("$ ruff format app.py\nexit code: 0")
    assert "\n\n$ pytest -q\nexit code: 5" in passed
    assert failed.startswith("$ ruff check app.py\nexit code: 1")
    assert "$ ruff format" not in failed
    assert len(podman.ran) == 3


def test_run_command_runs_a_guideline_command_without_credentials(
    tmp_path: Path, podman: FakeContainers, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GH_TOKEN", "secret")
    (tmp_path / "AGENTS.md").write_text(
        "Run `sh check.sh` before you finish.\n", encoding="utf-8"
    )
    podman.behaviour = exits(3)

    result = run_command(tmp_path).invoke({"command": "sh  check.sh"})

    (ran,) = podman.ran
    assert "exit code: 3" in result
    assert ran.command == ["sh", "check.sh"]
    assert ran.variables["UV_FROZEN"] == "1"
    assert "GH_TOKEN" not in ran.variables
    assert all("secret" not in argument for argument in ran.arguments)


def test_tests_run_without_credentials(
    tmp_path: Path, podman: FakeContainers, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GH_TOKEN", "secret")

    assert "exit code: 0" in run_command(tmp_path).invoke({"command": "pytest -q"})

    (ran,) = podman.ran
    assert not {"GH_TOKEN", "OPENAI_API_KEY"} & {*ran.variables}
    assert all("secret" not in argument for argument in ran.arguments)
    assert ran.variables["PYTHONDONTWRITEBYTECODE"] == "1"


def test_a_python_toolchains_overridden_test_runs_as_a_program(
    tmp_path: Path, podman: FakeContainers
) -> None:
    toolchain = replace(PYTHON_DEFAULTS, test="make test")

    run_command(tmp_path, toolchain).invoke({"command": "make test"})

    assert [ran.command for ran in podman.ran] == [["make", "test"]]


def test_run_command_runs_a_toolchain_command_in_the_folder_it_names(
    tmp_path: Path, podman: FakeContainers
) -> None:
    (tmp_path / "web").mkdir()
    root = Toolchain("custom", SANDBOX_IMAGE, "", "sh where.sh", slug=CODE_SLUG)
    web = replace(root, folder="web")
    tool = run_command(tmp_path, root, web)

    tool.invoke({"command": "sh where.sh"})
    tool.invoke({"command": "sh where.sh", "folder": "web"})

    assert [ran.workdir for ran in podman.ran] == [tmp_path, tmp_path / "web"]


def test_a_guideline_command_runs_at_the_root_with_the_folders_image(
    tmp_path: Path, podman: FakeContainers
) -> None:
    (tmp_path / "AGENTS.md").write_text("Run `sh where.sh`.\n", encoding="utf-8")
    web = Toolchain("custom", SANDBOX_IMAGE, "", "true", folder="web", slug=CODE_SLUG)
    tool = run_command(tmp_path, PYTHON_DEFAULTS, web)

    tool.invoke({"command": "sh where.sh", "folder": "web"})
    tool.invoke({"command": "sh where.sh"})

    assert [(ran.image, ran.workdir) for ran in podman.ran] == [
        (SANDBOX_IMAGE, tmp_path),
        (PYTHON_IMAGE, tmp_path),
    ]
