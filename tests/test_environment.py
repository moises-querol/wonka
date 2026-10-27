from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from wonka import environment
from wonka.environment import install_dependencies, subprocess_environment


def test_subprocess_environment_drops_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    credentials = {
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "GH_ENTERPRISE_TOKEN",
        "GITHUB_ENTERPRISE_TOKEN",
        "ANTHROPIC_API_KEY",
        "DB_PASSWORD",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "SSH_AUTH_SOCK",
    }
    for name in credentials:
        monkeypatch.setenv(name, "secret")
    monkeypatch.setenv("VIRTUAL_ENV", "/wonka/.venv")
    monkeypatch.setenv("WONKA_MODEL", "test-model")

    result = subprocess_environment()

    assert not (credentials | {"OPENAI_API_KEY"}) & {*result}
    assert "VIRTUAL_ENV" not in result
    assert result["WONKA_MODEL"] == "test-model"
    assert result["PATH"]
    assert result["PYTHONDONTWRITEBYTECODE"] == "1"


@pytest.fixture
def uv_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_run(arguments: list[str], **kwargs: object) -> object:
        calls.append({"arguments": arguments, **kwargs})
        return subprocess.CompletedProcess(arguments, 0, "", "")

    monkeypatch.setattr(environment.subprocess, "run", fake_run)
    return calls


def test_install_dependencies_syncs_a_locked_clone_without_credentials(
    tmp_path: Path, uv_calls: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "uv.lock").write_text("", encoding="utf-8")
    monkeypatch.setenv("GH_TOKEN", "secret")

    install_dependencies(tmp_path, 60)

    (call,) = uv_calls
    assert call["arguments"] == ["uv", "sync", "--frozen"]
    assert call["cwd"] == tmp_path
    assert "GH_TOKEN" not in call["env"]


def test_install_dependencies_skips_clones_without_a_lock_file(
    tmp_path: Path, uv_calls: list[dict[str, Any]]
) -> None:
    install_dependencies(tmp_path, 60)

    assert uv_calls == []


def test_install_dependencies_syncs_an_existing_environment_again(
    tmp_path: Path, uv_calls: list[dict[str, Any]]
) -> None:
    (tmp_path / "uv.lock").write_text("", encoding="utf-8")
    (tmp_path / ".venv").mkdir()

    install_dependencies(tmp_path, 60)
    assert [call["arguments"] for call in uv_calls] == [["uv", "sync", "--frozen"]]


def test_install_dependencies_reports_a_failed_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "uv.lock").write_text("", encoding="utf-8")
    monkeypatch.setattr(
        environment.subprocess,
        "run",
        lambda arguments, **kwargs: subprocess.CompletedProcess(
            arguments, 1, "", "no solution found"
        ),
    )

    with pytest.raises(ValueError, match="uv sync failed: no solution found"):
        install_dependencies(tmp_path, 60)


def test_modules_run_with_the_clone_environment_when_it_has_one(
    tmp_path: Path, uv_calls: list[dict[str, Any]]
) -> None:
    environment.run_module(tmp_path, ["ruff", "check"], 30)
    target_python = tmp_path / ".venv" / "bin" / "python"
    target_python.parent.mkdir(parents=True)
    target_python.touch()
    environment.run_module(tmp_path, ["ruff", "check"], 30)

    own, target = (call["arguments"] for call in uv_calls)
    assert own == [sys.executable, "-m", "ruff", "check"]
    assert target == [str(target_python), "-m", "ruff", "check"]


def test_programs_find_the_clone_environment_tools_first(
    tmp_path: Path, uv_calls: list[dict[str, Any]]
) -> None:
    (tmp_path / ".venv" / "bin").mkdir(parents=True)
    (tmp_path / ".venv" / "bin" / "python").touch()

    environment.run_program(tmp_path, ["make", "lint"], 30)

    (call,) = uv_calls
    assert call["arguments"] == ["make", "lint"]
    assert call["env"]["PATH"].split(":")[0] == str(tmp_path / ".venv" / "bin")
    assert call["env"]["UV_FROZEN"] == "1"


def test_run_pytest_runs_the_suite_without_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GH_TOKEN", "secret")
    (tmp_path / "test_env.py").write_text(
        "import os\n\n\ndef test_no_credentials():\n"
        "    assert 'GH_TOKEN' not in os.environ\n",
        encoding="utf-8",
    )

    result = environment.run_pytest(tmp_path, 60)

    assert result.returncode == 0
    assert "1 passed" in result.stdout


def _clone_python(repository: Path, *packages: str) -> Path:
    """Give a clone a virtual environment with the given packages installed."""
    python = repository / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.touch()
    for package in packages:
        site = repository / ".venv" / "lib" / "python3.13" / "site-packages" / package
        site.mkdir(parents=True)
        (site / "__init__.py").touch()
    return python


@pytest.mark.parametrize(
    ("packages", "arguments"),
    [(("xdist",), ["pytest", "-n", "auto"]), ((), ["pytest"])],
)
def test_run_pytest_uses_every_cpu_when_the_clone_has_xdist(
    tmp_path: Path,
    uv_calls: list[dict[str, Any]],
    packages: tuple[str, ...],
    arguments: list[str],
) -> None:
    python = _clone_python(tmp_path, *packages)

    environment.run_pytest(tmp_path, 60)

    (call,) = uv_calls
    assert call["arguments"] == [str(python), "-m", *arguments]


def _suite_result(
    monkeypatch: pytest.MonkeyPatch, returncode: int, stdout: str = "", stderr: str = ""
) -> None:
    monkeypatch.setattr(
        environment,
        "run_pytest",
        lambda repository, timeout: subprocess.CompletedProcess(
            [], returncode, stdout, stderr
        ),
    )


@pytest.mark.parametrize("returncode", [0, 5])
def test_baseline_accepts_a_passing_or_empty_suite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, returncode: int
) -> None:
    _suite_result(monkeypatch, returncode)

    environment.check_baseline(tmp_path, 60)


def test_baseline_reports_tests_that_already_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _suite_result(monkeypatch, 1, stdout="1 failed in 0.1s")

    with pytest.raises(ValueError, match=r"before any change.*\n1 failed in 0\.1s"):
        environment.check_baseline(tmp_path, 60)


def test_baseline_reports_a_repository_without_pytest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _suite_result(monkeypatch, 1, stderr="/usr/bin/python: No module named pytest")

    with pytest.raises(ValueError, match="Wonka needs a uv project"):
        environment.check_baseline(tmp_path, 60)


def test_baseline_reports_a_suite_that_times_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def times_out(repository: Path, timeout: int) -> None:
        raise subprocess.TimeoutExpired("pytest", timeout)

    monkeypatch.setattr(environment, "run_pytest", times_out)

    with pytest.raises(ValueError, match="did not finish within 60 seconds"):
        environment.check_baseline(tmp_path, 60)
