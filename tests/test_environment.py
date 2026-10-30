from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from helpers import configure

from wonka import environment
from wonka.environment import (
    install_dependencies,
    recording,
    subprocess_environment,
)
from wonka.redact import OUTPUT_TAIL_CHARS
from wonka.sandbox import SandboxError, podman
from wonka.workspace import CodeStep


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


@pytest.fixture(autouse=True)
def twelve_cpus(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "cpu_count", lambda: 12)


@pytest.mark.parametrize(
    ("cpus", "workers", "limit"),
    [(12, 2, 6), (12, 1, 12), (12, 4, 3), (2, 2, 2), (None, 2, 2)],
)
def test_a_container_gets_the_hosts_share_per_issue_at_once(
    cpus: int | None, workers: int, limit: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "cpu_count", lambda: cpus)
    configure(f"[serve]\nworkers = {workers}\n")

    assert podman._cpu_limit() == limit


def sandbox(image: str = SANDBOX_IMAGE) -> None:
    """Run this test's clones in a sandbox of the given image."""
    configure(f'[sandbox]\nimage = "{image}"\n')


def sandbox_arguments(
    repository: Path,
    *command: str,
    variables: list[tuple[str, str]],
    timeout: int,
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
        "--pids-limit=512",
        "--cpus=6",
        "--http-proxy=false",
        f"--timeout={timeout}",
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
    clone = tmp_path / "acme" / "widgets" / "7" / "repo"
    clone.mkdir(parents=True)
    (clone / "uv.lock").write_text("", encoding="utf-8")
    sandbox()
    monkeypatch.setenv("GH_TOKEN", "secret")
    cache = tmp_path / "acme" / "widgets" / ".uv-cache"

    install_dependencies(clone, 60)

    (call,) = uv_calls
    assert call["arguments"] == sandbox_arguments(
        clone,
        "uv",
        "sync",
        "--frozen",
        variables=[
            ("HOME", SANDBOX_HOME),
            ("PATH", SANDBOX_PATH),
            ("PYTHONDONTWRITEBYTECODE", "1"),
            ("PYTEST_XDIST_AUTO_NUM_WORKERS", "6"),
            ("UV_CACHE_DIR", str(cache)),
            ("UV_PYTHON_DOWNLOADS", "never"),
        ],
        timeout=60,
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
            ("PYTEST_XDIST_AUTO_NUM_WORKERS", "6"),
        ],
        timeout=30,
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
            ("PYTEST_XDIST_AUTO_NUM_WORKERS", "6"),
        ],
        timeout=30,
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
            ("PYTEST_XDIST_AUTO_NUM_WORKERS", "6"),
            ("UV_FROZEN", "1"),
        ],
        timeout=30,
    )


def podman_exits(
    monkeypatch: pytest.MonkeyPatch, returncode: int, stderr: str = ""
) -> None:
    """Make every podman call return at once with this exit code."""
    monkeypatch.setattr(
        environment.subprocess,
        "run",
        lambda arguments, **kwargs: subprocess.CompletedProcess(
            arguments, returncode, "", stderr
        ),
    )


@pytest.mark.parametrize(
    ("returncode", "stderr"),
    [
        (125, "Error: missing:1: image not known"),
        (1, "ERROR (catatonit:7): failed to exec pid1: No such file or directory"),
    ],
)
def test_podmans_own_failure_is_an_error_not_a_test_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, returncode: int, stderr: str
) -> None:
    sandbox("missing:1")
    podman_exits(monkeypatch, returncode, stderr)

    with pytest.raises(SandboxError, match=re.escape(stderr)):
        environment.run_pytest(tmp_path, 60)


@pytest.mark.parametrize("returncode", [1, 126, 127])
def test_the_codes_own_exit_code_is_its_result_not_a_podman_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, returncode: int
) -> None:
    sandbox()
    podman_exits(monkeypatch, returncode, "sh: tool: not found")

    result = environment.run_program(tmp_path, ["./check.sh"], 30)

    assert result.returncode == returncode


@pytest.mark.parametrize("returncode", [0, 1, 137, 255])
def test_a_container_stopped_at_its_limit_is_a_timeout_whatever_its_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, returncode: int
) -> None:
    sandbox()
    podman_exits(monkeypatch, returncode)
    clock = iter([100.0, 130.0])
    monkeypatch.setattr(podman.time, "monotonic", lambda: next(clock))

    with pytest.raises(subprocess.TimeoutExpired):
        environment.run_pytest(tmp_path, 30)


def test_the_codes_own_exit_255_before_the_limit_is_its_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sandbox()
    podman_exits(monkeypatch, 255)

    assert environment.run_pytest(tmp_path, 30).returncode == 255


def test_debug_logging_shows_a_container_start_and_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    sandbox()
    podman_exits(monkeypatch, 3)
    clock = iter([100.0, 102.5])
    monkeypatch.setattr(podman.time, "monotonic", lambda: next(clock))

    with caplog.at_level(logging.DEBUG, logger="wonka.sandbox.podman"):
        environment.run_module(tmp_path, ["pytest"], 30)

    started, ended = [
        record.getMessage()
        for record in caplog.records
        if "podman" in record.getMessage() or "sandbox:" in record.getMessage()
    ]
    assert started.startswith("$ podman run ")
    assert "--network=none" in started
    assert ended == "sandbox: container ended after 2.5 seconds, exit code 3"


def test_podman_gets_longer_than_the_container_it_stops(
    tmp_path: Path, uv_calls: list[dict[str, Any]]
) -> None:
    sandbox()

    environment.run_module(tmp_path, ["pytest"], 30)

    (call,) = uv_calls
    assert "--timeout=30" in call["arguments"]
    assert call["timeout"] > 30


def venv_linked_to_the_image(clone: Path, xdist: bool) -> None:
    """Give a clone the `.venv` a sandboxed install leaves, from the host's view."""
    bin_folder = clone / ".venv" / "bin"
    bin_folder.mkdir(parents=True)
    (bin_folder / "python").symlink_to("/nonexistent/image/python3")
    if xdist:
        package = clone / ".venv/lib/python3.12/site-packages/xdist"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text("", encoding="utf-8")


@pytest.mark.parametrize("xdist", [True, False])
def test_the_sandboxed_tests_use_xdist_only_when_the_clone_has_it(
    tmp_path: Path, uv_calls: list[dict[str, Any]], xdist: bool
) -> None:
    sandbox()
    venv_linked_to_the_image(tmp_path, xdist)

    environment.run_pytest(tmp_path, 30)

    (call,) = uv_calls
    assert ("-n" in call["arguments"]) is xdist


def test_the_sandbox_never_asks_wonkas_interpreter_about_xdist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sandbox()
    monkeypatch.setattr(environment.importlib.util, "find_spec", lambda name: object())

    assert environment.has_xdist(tmp_path) is False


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

    with pytest.raises(SandboxError, match="podman is required"):
        run(tmp_path)


class Steps:
    """A recorder that keeps each step and says when it was open."""

    def __init__(self) -> None:
        self.entries: list[CodeStep] = []
        self.finished: list[CodeStep] = []

    @contextmanager
    def record(self, entry: CodeStep) -> Iterator[None]:
        self.entries.append(entry)
        try:
            yield
        finally:
            self.finished.append(entry)


def test_every_kind_of_step_is_recorded_on_the_host(
    tmp_path: Path, uv_calls: list[dict[str, Any]]
) -> None:
    (tmp_path / "uv.lock").write_text("", encoding="utf-8")
    steps = Steps()

    with recording(steps.record):
        install_dependencies(tmp_path, 60)
        environment.run_module(tmp_path, ["pytest"], 30)
        environment.run_program(tmp_path, ["make", "lint"], 30)

    assert [
        (step["step"], step["command"], step["image"]) for step in steps.entries
    ] == [
        ("install", ["uv", "sync", "--frozen"], None),
        ("module", ["pytest"], None),
        ("program", ["make", "lint"], None),
    ]
    assert steps.finished == steps.entries
    assert [step["exit_code"] for step in steps.entries] == [0, 0, 0]


def test_every_kind_of_step_is_recorded_in_the_sandbox(
    tmp_path: Path, uv_calls: list[dict[str, Any]]
) -> None:
    clone = tmp_path / "acme" / "widgets" / "7" / "repo"
    clone.mkdir(parents=True)
    (clone / "uv.lock").write_text("", encoding="utf-8")
    sandbox()
    steps = Steps()

    with recording(steps.record):
        install_dependencies(clone, 60)
        environment.run_module(clone, ["pytest"], 30)
        environment.run_program(clone, ["make", "lint"], 30)

    assert [(step["step"], step["image"]) for step in steps.entries] == [
        ("install", SANDBOX_IMAGE),
        ("module", SANDBOX_IMAGE),
        ("program", SANDBOX_IMAGE),
    ]


def test_a_failed_step_keeps_the_end_of_its_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sandbox()
    podman_exits(monkeypatch, 3, "it broke")
    steps = Steps()

    with recording(steps.record):
        environment.run_module(tmp_path, ["pytest"], 30)

    (step,) = steps.entries
    assert step["exit_code"] == 3
    assert step["output_tail"] == "it broke"
    assert step["timed_out"] is False


def test_a_step_saves_at_most_the_redacted_end_of_its_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sandbox()
    podman_exits(monkeypatch, 3, "x" * 10_000 + " password=hunter2")
    steps = Steps()

    with recording(steps.record):
        environment.run_module(tmp_path, ["pytest"], 30)

    (step,) = steps.entries
    assert len(step["output_tail"]) == OUTPUT_TAIL_CHARS
    assert step["output_tail"].endswith("password=<redacted>")


def test_a_failed_install_is_recorded_before_it_stops_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone = tmp_path / "a" / "b" / "1" / "repo"
    clone.mkdir(parents=True)
    (clone / "uv.lock").write_text("", encoding="utf-8")
    sandbox()
    podman_exits(monkeypatch, 1, "no solution")
    steps = Steps()

    with pytest.raises(ValueError, match="uv sync failed"), recording(steps.record):
        install_dependencies(clone, 60)

    (step,) = steps.finished
    assert (step["step"], step["exit_code"]) == ("install", 1)
    assert step["output_tail"] == "no solution"


def test_a_step_that_times_out_is_recorded_as_timed_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sandbox()
    podman_exits(monkeypatch, 255)
    clock = iter([100.0, 130.0])
    monkeypatch.setattr(podman.time, "monotonic", lambda: next(clock))
    steps = Steps()

    with (
        pytest.raises(subprocess.TimeoutExpired),
        recording(steps.record),
    ):
        environment.run_module(tmp_path, ["pytest"], 30)

    (step,) = steps.finished
    assert step["timed_out"] is True
    assert step["exit_code"] is None


def test_a_podman_failure_is_recorded_as_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sandbox()
    podman_exits(monkeypatch, 125, "image not known")
    steps = Steps()

    with pytest.raises(SandboxError), recording(steps.record):
        environment.run_module(tmp_path, ["pytest"], 30)

    (step,) = steps.finished
    assert "image not known" in step.get("error", "")
    assert step["exit_code"] is None


def test_nothing_is_recorded_outside_a_recording_block(
    tmp_path: Path, uv_calls: list[dict[str, Any]]
) -> None:
    steps = Steps()

    with recording(steps.record):
        pass
    environment.run_module(tmp_path, ["pytest"], 30)

    assert steps.entries == []
