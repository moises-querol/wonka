from __future__ import annotations

import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from helpers import configure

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


SANDBOX_IMAGE = "localhost/wonka-python"
# The container's own HOME, a tmpfs inside it, never a folder of the host.
SANDBOX_HOME = "/tmp"  # noqa: S108
# What a container starts with: the image's own folders, never the host's PATH.
SANDBOX_PATH = "/usr/local/bin:/usr/bin:/bin"


def sandbox(image: str = SANDBOX_IMAGE) -> None:
    """Run this test's clones in a sandbox of the given image."""
    configure(f'[sandbox]\nimage = "{image}"\n')


def sandbox_arguments(
    repository: Path,
    *command: str,
    variables: list[tuple[str, str]],
    network: bool = False,
    cache: Path | None = None,
) -> list[str]:
    """Return the whole `podman run` command the sandbox is expected to use."""
    arguments = ["podman", "run", "--rm", "--init", "--read-only"]
    arguments += ["--userns=keep-id"]
    if not network:
        arguments.append("--network=none")
    arguments += [
        "--memory=4g",
        "--cpus=2",
        "--pids-limit=512",
        "--tmpfs",
        SANDBOX_HOME,
        "--volume",
        f"{repository}:{repository}:rw",
        "--volume",
        f"{repository / '.git'}:{repository / '.git'}:ro",
    ]
    if cache is not None:
        arguments += ["--volume", f"{cache}:{cache}:rw"]
    arguments += ["--workdir", str(repository)]
    for name, value in variables:
        arguments += ["--env", f"{name}={value}"]
    arguments.append(SANDBOX_IMAGE)
    return [*arguments, *command]


def test_install_dependencies_syncs_in_the_sandbox_with_the_only_network(
    tmp_path: Path,
    uv_calls: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "uv.lock").write_text("", encoding="utf-8")
    sandbox()
    monkeypatch.setenv("GH_TOKEN", "secret")
    cache = tmp_path.parent / ".uv-cache"

    install_dependencies(tmp_path, 60)

    (call,) = uv_calls
    assert call["arguments"] == sandbox_arguments(
        tmp_path,
        "uv",
        "sync",
        "--frozen",
        variables=[
            ("HOME", SANDBOX_HOME),
            ("PATH", SANDBOX_PATH),
            ("PYTHONDONTWRITEBYTECODE", "1"),
            ("UV_CACHE_DIR", str(cache)),
            ("UV_PYTHON_DOWNLOADS", "never"),
        ],
        network=True,
        cache=cache,
    )
    assert cache.is_dir()
    assert "env" not in call
    assert all("secret" not in argument for argument in call["arguments"])


def test_modules_run_in_the_sandbox_with_the_clones_own_python(
    tmp_path: Path, uv_calls: list[dict[str, Any]]
) -> None:
    sandbox()
    (tmp_path / ".venv" / "bin").mkdir(parents=True)

    environment.run_module(tmp_path, ["ruff", "check"], 30)

    (call,) = uv_calls
    assert call["arguments"] == sandbox_arguments(
        tmp_path,
        str(tmp_path / ".venv" / "bin" / "python"),
        "-m",
        "ruff",
        "check",
        variables=[
            ("HOME", SANDBOX_HOME),
            ("PATH", f"{tmp_path / '.venv' / 'bin'}:{SANDBOX_PATH}"),
            ("PYTHONDONTWRITEBYTECODE", "1"),
        ],
    )
    assert sys.executable not in call["arguments"]


def test_modules_without_a_clone_environment_use_the_images_python(
    tmp_path: Path, uv_calls: list[dict[str, Any]]
) -> None:
    sandbox()

    environment.run_module(tmp_path, ["pytest"], 30)

    (call,) = uv_calls
    assert call["arguments"] == sandbox_arguments(
        tmp_path,
        "python",
        "-m",
        "pytest",
        variables=[
            ("HOME", SANDBOX_HOME),
            ("PATH", SANDBOX_PATH),
            ("PYTHONDONTWRITEBYTECODE", "1"),
        ],
    )
    assert sys.executable not in call["arguments"]


def test_programs_run_in_the_sandbox_with_the_clones_tools_first(
    tmp_path: Path, uv_calls: list[dict[str, Any]]
) -> None:
    sandbox()
    (tmp_path / ".venv" / "bin").mkdir(parents=True)

    environment.run_program(tmp_path, ["make", "lint"], 30)

    (call,) = uv_calls
    assert call["arguments"] == sandbox_arguments(
        tmp_path,
        "make",
        "lint",
        variables=[
            ("HOME", SANDBOX_HOME),
            ("PATH", f"{tmp_path / '.venv' / 'bin'}:{SANDBOX_PATH}"),
            ("PYTHONDONTWRITEBYTECODE", "1"),
            ("UV_FROZEN", "1"),
        ],
    )


@pytest.mark.parametrize("returncode", [125, 127])
def test_podmans_own_failure_is_an_error_not_a_test_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, returncode: int
) -> None:
    sandbox("missing:1")
    monkeypatch.setattr(
        environment.subprocess,
        "run",
        lambda arguments, **kwargs: subprocess.CompletedProcess(
            arguments, returncode, "", "Error: missing:1: image not known"
        ),
    )

    with pytest.raises(ValueError, match="image not known"):
        environment.run_pytest(tmp_path, 60)


@pytest.mark.parametrize(
    "run",
    [
        lambda repository: install_dependencies(repository, 60),
        lambda repository: environment.run_module(repository, ["pytest"], 30),
        lambda repository: environment.run_program(repository, ["make", "lint"], 30),
    ],
)
def test_a_missing_podman_is_an_error_not_a_test_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run: Callable[[Path], object]
) -> None:
    (tmp_path / "uv.lock").write_text("", encoding="utf-8")
    sandbox()

    def missing(arguments: list[str], **kwargs: object) -> None:
        raise FileNotFoundError(arguments[0])

    monkeypatch.setattr(environment.subprocess, "run", missing)

    with pytest.raises(ValueError, match="podman is required"):
        run(tmp_path)


def image_present(image: str) -> bool:
    """Whether podman already holds the image; the test below never pulls one."""
    podman = shutil.which("podman")
    if podman is None:
        return False
    result = subprocess.run(
        [podman, "image", "exists", image], capture_output=True, check=False
    )
    return result.returncode == 0


def test_a_real_sandbox_has_no_network_and_cannot_write_git(tmp_path: Path) -> None:
    if shutil.which("podman") is None or not image_present(SANDBOX_IMAGE):
        pytest.skip(
            f"podman or the local image {SANDBOX_IMAGE} is missing; "
            "run make image-python"
        )
    (tmp_path / ".git").mkdir()
    sandbox()
    probe = (
        "import pathlib, socket\n"
        "try:\n"
        "    socket.create_connection(('1.1.1.1', 443), timeout=5)\n"
        "except OSError:\n"
        "    print('offline')\n"
        "else:\n"
        "    print('online')\n"
        "try:\n"
        "    pathlib.Path('.git/probe').write_text('x')\n"
        "except OSError:\n"
        "    print('git read-only')\n"
        "else:\n"
        "    print('git writable')\n"
    )

    result = environment.run_program(tmp_path, ["python", "-c", probe], 120)

    assert result.stdout.splitlines() == ["offline", "git read-only"]
    assert not (tmp_path / ".git" / "probe").exists()
