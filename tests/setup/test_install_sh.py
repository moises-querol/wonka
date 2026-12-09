"""Tests for install.sh, run with fake package managers, sudo, and uv on PATH."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

INSTALL_SH = Path(__file__).parents[2] / "install.sh"
BASH_COMPLETION = Path(".local/share/bash-completion/completions/wonka")
FROM_GITHUB = "git+https://github.com/moises-querol/wonka"
UV_INSTALL = "uv tool install --force --reinstall-package wonka-factory"
# Real commands the script needs besides the ones each test fakes.
REAL = ("bash", "basename", "dirname", "grep")
ALL_TOOLS = ("git", "gh", "curl", "make", "podman", "pasta", "apt-get")


class Machine:
    """A PATH holding only fake commands, each logging its argv to one file."""

    def __init__(self, tmp_path: Path, tools: tuple[str, ...]) -> None:
        self.tmp_path = tmp_path
        self.bin = tmp_path / "bin"
        self.tool_bin = tmp_path / "tools"
        self.log = tmp_path / "log"
        self.bin.mkdir()
        self.tool_bin.mkdir()
        self.log.touch()
        for name in REAL:
            real = shutil.which(name)
            assert real, name
            (self.bin / name).symlink_to(real)
        self.fake("id", "echo 1000")
        self.fake("sudo", '"$@"')
        self.fake("uv", f'[ "$1 $2" = "tool dir" ] && echo "{self.tool_bin}"; exit 0')
        for tool in tools:
            self.fake(tool)
        self.wonka('echo "wonka $*" >> "{log}"')

    def fake(self, name: str, body: str = "") -> None:
        path = self.bin / name
        path.write_text(f'#!/bin/sh\necho "{name} $*" >> "{self.log}"\n{body}\n')
        path.chmod(0o755)

    def wonka(self, body: str) -> None:
        path = self.tool_bin / "wonka"
        path.write_text(f"#!/bin/sh\n{body.format(log=self.log)}\n")
        path.chmod(0o755)

    def env(self, **extra: str) -> dict[str, str]:
        env = {"PATH": str(self.bin), "HOME": str(self.tmp_path / "home"), **extra}
        if "PYTHONPATH" in os.environ:
            env["PYTHONPATH"] = os.environ["PYTHONPATH"]
        return env

    def pipe(self, **env: str) -> subprocess.CompletedProcess[str]:
        """Run install.sh as `curl ... | bash` does, from a folder with no checkout."""
        return subprocess.run(
            ["bash"],
            input=INSTALL_SH.read_text("utf-8"),
            cwd=self.tmp_path,
            capture_output=True,
            text=True,
            timeout=60,
            env=self.env(**env),
        )

    def run(self, script: Path, **env: str) -> subprocess.CompletedProcess[str]:
        """Run a copy of install.sh by its path, as `make install` does."""
        return subprocess.run(
            ["bash", str(script)],
            stdin=subprocess.DEVNULL,
            cwd=self.tmp_path,
            capture_output=True,
            text=True,
            timeout=60,
            env=self.env(**env),
        )

    def calls(self) -> list[str]:
        return self.log.read_text().splitlines()


def _copy_into(folder: Path, project: str) -> Path:
    folder.mkdir()
    (folder / "pyproject.toml").write_text(f'[project]\nname = "{project}"\n')
    script = folder / "install.sh"
    shutil.copy(INSTALL_SH, script)
    return script


def test_piped_from_github_it_installs_wonka_from_github(tmp_path: Path) -> None:
    machine = Machine(tmp_path, ALL_TOOLS)

    result = machine.pipe()

    assert result.returncode == 0, result.stderr
    assert f"{UV_INSTALL} {FROM_GITHUB}" in machine.calls()
    assert "make" not in result.stdout
    assert "ok: podman" in result.stdout
    assert "ok: pasta" in result.stdout


def test_from_a_checkout_it_installs_the_checkout(tmp_path: Path) -> None:
    machine = Machine(tmp_path, ALL_TOOLS)

    result = machine.run(INSTALL_SH)

    assert result.returncode == 0, result.stderr
    assert f"{UV_INSTALL} ." in machine.calls()
    assert "ok: make" in result.stdout


def test_a_copy_beside_another_project_installs_from_github(tmp_path: Path) -> None:
    machine = Machine(tmp_path, ALL_TOOLS)
    script = _copy_into(tmp_path / "other", "other-project")

    result = machine.run(script)

    assert result.returncode == 0, result.stderr
    assert f"{UV_INSTALL} {FROM_GITHUB}" in machine.calls()


def test_running_it_again_upgrades_wonka(tmp_path: Path) -> None:
    machine = Machine(tmp_path, ALL_TOOLS)
    script = _copy_into(tmp_path / "wonka", "wonka-factory")

    first = machine.run(script)
    again = machine.run(script)

    assert (first.returncode, again.returncode) == (0, 0)
    assert machine.calls().count(f"{UV_INSTALL} .") == 2


@pytest.mark.parametrize("manager", ["apt-get", "dnf"])
def test_it_installs_podman_and_passt_when_missing(
    tmp_path: Path, manager: str
) -> None:
    machine = Machine(tmp_path, ("git", "gh", "curl", manager))

    result = machine.pipe()

    assert result.returncode == 0, result.stderr
    assert "missing: podman" in result.stdout
    assert "missing: pasta" in result.stdout
    installs = [c for c in machine.calls() if c.startswith(f"sudo {manager} install")]
    assert installs == [f"sudo {manager} install -y podman passt"]


def test_on_homebrew_a_missing_pasta_does_not_stop_the_install(tmp_path: Path) -> None:
    machine = Machine(tmp_path, ("git", "gh", "curl", "brew"))

    result = machine.pipe()

    assert result.returncode == 0, result.stderr
    assert "brew install podman" in machine.calls()
    pasta = [line for line in result.stdout.splitlines() if "pasta" in line]
    assert pasta == [
        "missing: pasta; the sandbox needs a Podman machine, which provides it:"
        " podman machine init && podman machine start"
    ]
    assert f"{UV_INSTALL} {FROM_GITHUB}" in machine.calls()


def test_without_a_package_manager_it_names_what_to_install(tmp_path: Path) -> None:
    machine = Machine(tmp_path, ("git", "gh", "curl"))

    result = machine.pipe()

    assert result.returncode == 1
    assert "Install these by hand, then run this script again: podman passt" in (
        result.stderr
    )
    assert not any(c.startswith("uv tool install") for c in machine.calls())


def test_with_every_tool_present_it_needs_no_package_manager(tmp_path: Path) -> None:
    machine = Machine(tmp_path, ("git", "gh", "curl", "podman", "pasta"))

    result = machine.pipe()

    assert result.returncode == 0, result.stderr
    assert not any("sudo" in c for c in machine.calls())


def test_on_a_terminal_setup_reads_the_terminal_and_offers_completion() -> None:
    script = INSTALL_SH.read_text("utf-8")
    start = script.index("    if terminal; then")
    terminal = script[start : script.index("    else\n", start)]

    assert '"$(uv tool dir --bin)/wonka" setup < /dev/tty' in terminal
    assert "--install" not in terminal


def test_without_a_terminal_it_skips_setup_and_installs_completion(
    tmp_path: Path,
) -> None:
    machine = Machine(tmp_path, ALL_TOOLS)
    machine.wonka(f'exec "{sys.executable}" -m wonka.cli "$@"')

    result = machine.pipe(SHELL="/bin/bash")

    assert result.returncode == 0, result.stderr
    assert "Setup skipped: standard input is not a terminal." in result.stdout
    assert "Wrote Tab completion for bash" in result.stdout
    assert (tmp_path / "home" / BASH_COMPLETION).is_file()


def test_wonka_no_completion_skips_completion(tmp_path: Path) -> None:
    machine = Machine(tmp_path, ALL_TOOLS)

    result = machine.pipe(SHELL="/bin/bash", WONKA_NO_COMPLETION="1")

    assert result.returncode == 0, result.stderr
    assert not any(c.startswith("wonka completion") for c in machine.calls())
    assert "Tab completion" not in result.stdout
