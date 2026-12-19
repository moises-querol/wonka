from __future__ import annotations

import shutil
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest
from helpers import (
    GO_DEFAULTS,
    NODE_DEFAULTS,
    PYTHON_DEFAULTS,
    PYTHON_IMAGE,
    SANDBOX_IMAGE,
    own_files,
)

from wonka import environment
from wonka.environment import install_dependencies, recording
from wonka.install_record import fingerprint
from wonka.toolchain import Toolchain
from wonka.workspace.log import CodeStep


class Installs:
    """A fake install in the sandbox that makes what the real one would.

    The clone's python links to an interpreter of the image, which does not
    resolve outside the container.
    """

    def __init__(self, exit_code: int = 0) -> None:
        self.exit_code = exit_code
        self.commands: list[list[str]] = []
        self.images: list[str] = []

    def __call__(
        self,
        repository: Path,
        image: str,
        command: list[str],
        toolchain: Toolchain,
        timeout: int,
    ) -> subprocess.CompletedProcess[str]:
        self.commands.append(command)
        self.images.append(image)
        directory = toolchain.directory(repository)
        if self.exit_code == 0:
            if command[0] == "npm":
                (directory / "node_modules").mkdir(exist_ok=True)
            else:
                python = directory / ".venv" / "bin" / "python"
                python.parent.mkdir(parents=True, exist_ok=True)
                python.unlink(missing_ok=True)
                python.symlink_to("/usr/local/bin/python3.14")
        return subprocess.CompletedProcess(command, self.exit_code, "", "failed")


@pytest.fixture
def installs(monkeypatch: pytest.MonkeyPatch) -> Installs:
    fake = Installs()
    monkeypatch.setattr(environment.sandbox, "install", fake)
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
        install_dependencies(clone, (toolchain,), 60, (own_files(clone),))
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
    (clone / changed).write_text("# changed\n", encoding="utf-8")

    assert install(clone) == ["install"]


def test_a_changed_image_installs_again(clone: Path, installs: Installs) -> None:
    sandboxed = replace(PYTHON_DEFAULTS, image=SANDBOX_IMAGE)

    install(clone)
    install(clone, sandboxed)
    install(clone, sandboxed)

    assert installs.images == [PYTHON_IMAGE, SANDBOX_IMAGE]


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
    web = replace(NODE_DEFAULTS, folder="web")
    (clone / "web").mkdir()
    (clone / "web" / "package-lock.json").write_text(
        '{"lockfileVersion": 3, "packages": {}}', encoding="utf-8"
    )

    install(clone, web)
    install(clone, web)
    shutil.rmtree(clone / "web" / "node_modules")
    install(clone, web)

    assert installs.commands == [["npm", "ci"], ["npm", "ci"]]


@pytest.mark.parametrize(
    "toolchain",
    [GO_DEFAULTS, replace(PYTHON_DEFAULTS, install="make")],
    ids=["go", "custom install"],
)
def test_an_install_that_may_read_other_files_always_runs(
    clone: Path, installs: Installs, toolchain: Toolchain
) -> None:
    install(clone, toolchain)

    assert install(clone, toolchain) == ["install"]


def test_a_linked_lock_file_is_fingerprinted_as_missing(tmp_path: Path) -> None:
    outside = tmp_path / "host-only-fixture"
    outside.mkdir()
    (outside / "uv.lock").write_text("dummy host-only text\n", encoding="utf-8")
    clone = tmp_path / "repo"
    clone.mkdir()
    linked = fingerprint(clone, PYTHON_DEFAULTS)
    (clone / "uv.lock").symlink_to(outside / "uv.lock")

    assert fingerprint(clone, PYTHON_DEFAULTS) == linked
