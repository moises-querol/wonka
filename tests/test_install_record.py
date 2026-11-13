from __future__ import annotations

import shutil
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest
from helpers import SANDBOX_IMAGE

from wonka import environment
from wonka.environment import install_dependencies, recording
from wonka.toolchain import GO_DEFAULTS, NODE_DEFAULTS, PYTHON_DEFAULTS, Toolchain
from wonka.workspace.log import CodeStep


class Installs:
    """A fake install on the host that makes what the real one would."""

    def __init__(self, exit_code: int = 0) -> None:
        self.exit_code = exit_code
        self.commands: list[list[str]] = []

    def __call__(
        self, arguments: list[str], **kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        self.commands.append(arguments)
        cwd = Path(str(kwargs["cwd"]))
        if self.exit_code == 0:
            if arguments[0] == "npm":
                (cwd / "node_modules").mkdir(exist_ok=True)
            else:
                python = cwd / ".venv" / "bin" / "python"
                python.parent.mkdir(parents=True, exist_ok=True)
                python.write_text("", encoding="utf-8")
        return subprocess.CompletedProcess(arguments, self.exit_code, "", "failed")


@pytest.fixture
def installs(monkeypatch: pytest.MonkeyPatch) -> Installs:
    fake = Installs()
    monkeypatch.setattr(environment.subprocess, "run", fake)
    return fake


@pytest.fixture
def clone(tmp_path: Path) -> Path:
    """A clone of a Python project, with its git folder."""
    (tmp_path / ".git").mkdir()
    (tmp_path / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    return tmp_path


def install(clone: Path, toolchain: Toolchain = PYTHON_DEFAULTS) -> list[str]:
    """Install the toolchain in the clone; return the steps it recorded."""
    steps: list[str] = []

    @contextmanager
    def record(entry: CodeStep) -> Iterator[None]:
        steps.append(entry["step"])
        yield

    with recording(record):
        install_dependencies(clone, (toolchain,), 60)
    return steps


def test_an_unchanged_install_is_skipped_and_records_no_step(
    clone: Path, installs: Installs
) -> None:
    assert install(clone) == ["install"]

    assert install(clone) == []

    assert len(installs.commands) == 1


@pytest.mark.parametrize("changed", ["uv.lock", "pyproject.toml", ".python-version"])
def test_a_changed_file_the_install_reads_installs_again(
    clone: Path, installs: Installs, changed: str
) -> None:
    install(clone)
    (clone / changed).write_text("changed\n", encoding="utf-8")

    assert install(clone) == ["install"]


def test_a_changed_image_installs_again(
    clone: Path, installs: Installs, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(clone)
    (clone / ".venv" / "bin" / "python").unlink()
    (clone / ".venv" / "bin" / "python").symlink_to("/image/only/python")
    sandboxed = replace(PYTHON_DEFAULTS, image=SANDBOX_IMAGE)
    ran: list[str] = []

    def sandbox_install(
        repository: Path,
        image: str,
        command: list[str],
        toolchain: Toolchain,
        timeout: int,
    ) -> subprocess.CompletedProcess[str]:
        ran.append(image)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(environment.sandbox, "install", sandbox_install)

    install(clone, sandboxed)
    install(clone, sandboxed)

    assert ran == [SANDBOX_IMAGE]


def test_an_environment_removed_since_installs_again(
    clone: Path, installs: Installs
) -> None:
    install(clone)
    shutil.rmtree(clone / ".venv")

    assert install(clone) == ["install"]


def test_a_new_clone_installs_again(clone: Path, installs: Installs) -> None:
    install(clone)
    shutil.rmtree(clone / ".git")
    (clone / ".git").mkdir()

    assert install(clone) == ["install"]


def test_a_failed_install_is_not_taken_for_the_last_good_one(
    clone: Path, installs: Installs
) -> None:
    install(clone)
    (clone / "uv.lock").write_text("version = 2\n", encoding="utf-8")
    installs.exit_code = 1
    with pytest.raises(ValueError, match="failed"):
        install(clone)
    (clone / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    installs.exit_code = 0

    assert install(clone) == ["install"]


def test_a_node_folder_is_skipped_while_its_modules_are_there(
    clone: Path, installs: Installs
) -> None:
    web = replace(NODE_DEFAULTS, image=None, folder="web")
    (clone / "web").mkdir()
    (clone / "web" / "package-lock.json").write_text("{}", encoding="utf-8")

    install(clone, web)
    install(clone, web)
    shutil.rmtree(clone / "web" / "node_modules")
    install(clone, web)

    assert installs.commands == [["npm", "ci"], ["npm", "ci"]]


@pytest.mark.parametrize(
    "toolchain",
    [replace(GO_DEFAULTS, image=None), replace(PYTHON_DEFAULTS, install="make")],
    ids=["go", "custom install"],
)
def test_an_install_that_may_read_other_files_always_runs(
    clone: Path, installs: Installs, toolchain: Toolchain
) -> None:
    install(clone, toolchain)

    assert install(clone, toolchain) == ["install"]
