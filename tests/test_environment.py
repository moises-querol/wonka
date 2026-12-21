from __future__ import annotations

import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from helpers import (
    GO_DEFAULTS,
    GO_IMAGE,
    NODE_DEFAULTS,
    PYTHON_DEFAULTS,
    PYTHON_IMAGE,
    SANDBOX_IMAGE,
    own_files,
    podman_exits,
    podman_variables,
    sandbox,
)

from wonka import environment
from wonka.environment import install_dependencies, recording
from wonka.redact import OUTPUT_TAIL_CHARS
from wonka.sandbox import SandboxError, podman
from wonka.toolchain import Toolchain
from wonka.workspace.log import CodeStep


def sandboxed(toolchain: Toolchain = PYTHON_DEFAULTS) -> Toolchain:
    """Return the toolchain with the test's sandbox image."""
    return replace(toolchain, image=SANDBOX_IMAGE)


@pytest.fixture
def uv_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_run(arguments: list[str], **kwargs: object) -> object:
        calls.append({"arguments": arguments, **kwargs})
        return subprocess.CompletedProcess(arguments, 0, "", "")

    monkeypatch.setattr(environment.subprocess, "run", fake_run)
    return calls


@pytest.fixture
def clone(tmp_path: Path) -> Path:
    """A clone in its issue's folder, with the repository's caches beside it."""
    clone = tmp_path / "acme" / "widgets" / "7" / "repo"
    clone.mkdir(parents=True)
    return clone


def command(call: dict[str, Any], image: str = PYTHON_IMAGE) -> list[str]:
    """Return the command a podman call runs in the container of `image`."""
    arguments: list[str] = call["arguments"]
    assert arguments[:2] == ["podman", "run"]
    return arguments[arguments.index(image) + 1 :]


def workdir(call: dict[str, Any]) -> Path:
    """Return the folder a podman call's command runs in."""
    arguments: list[str] = call["arguments"]
    return Path(arguments[arguments.index("--workdir") + 1])


def variables(call: dict[str, Any]) -> dict[str, str]:
    """Return every variable a podman call's container starts with."""
    return podman_variables(call["arguments"])


def test_install_dependencies_syncs_a_locked_clone_in_the_built_in_image(
    clone: Path, uv_calls: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    (clone / "uv.lock").write_text("", encoding="utf-8")
    monkeypatch.setenv("GH_TOKEN", "secret")

    install_dependencies(clone, (PYTHON_DEFAULTS,), 60, ())

    (call,) = uv_calls
    assert command(call) == ["uv", "sync", "--frozen"]
    assert workdir(call) == clone
    assert all("secret" not in argument for argument in call["arguments"])


def test_install_dependencies_runs_the_go_install_command(
    clone: Path, uv_calls: list[dict[str, Any]]
) -> None:
    (clone / "go.mod").write_text("module example.com/widgets\n", encoding="utf-8")

    install_dependencies(clone, (GO_DEFAULTS,), 60, (own_files(clone),))

    (call,) = uv_calls
    assert command(call, GO_IMAGE) == ["go", "mod", "download"]


def test_install_dependencies_runs_an_overridden_install_command(
    clone: Path, uv_calls: list[dict[str, Any]]
) -> None:
    toolchain = replace(PYTHON_DEFAULTS, install="make install")

    install_dependencies(clone, (toolchain,), 60, ())

    (call,) = uv_calls
    assert command(call) == ["make", "install"]


def test_an_overridden_test_command_runs_instead_of_pytest(
    clone: Path, uv_calls: list[dict[str, Any]]
) -> None:
    toolchain = replace(PYTHON_DEFAULTS, test="make test")

    environment.run_tests(clone, toolchain, "make test", 60)

    (call,) = uv_calls
    assert command(call) == ["make", "test"]


def test_an_overridden_pytest_keeps_its_flags(
    clone: Path, uv_calls: list[dict[str, Any]]
) -> None:
    python = _clone_python(clone, "pytest")

    environment.run_tests(
        clone, replace(PYTHON_DEFAULTS, test="pytest -q"), "pytest -q", 60
    )

    (call,) = uv_calls
    assert command(call) == [str(python), "-m", "pytest", "-q"]


def test_the_baseline_runs_an_overridden_test_command(
    clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    podman_exits(monkeypatch, 5, "exit five")

    with pytest.raises(ValueError, match="exit five"):
        environment.check_baseline(
            clone, (replace(PYTHON_DEFAULTS, test="make test"),), 60
        )


def test_install_dependencies_reports_a_failed_sync(
    clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    podman_exits(monkeypatch, 1, "no solution found")

    with pytest.raises(ValueError, match="uv sync --frozen failed: no solution found"):
        install_dependencies(clone, (PYTHON_DEFAULTS,), 60, ())


def test_modules_always_run_with_the_clone_environment(
    clone: Path, uv_calls: list[dict[str, Any]]
) -> None:
    environment.run_module(clone, PYTHON_DEFAULTS, ["ruff", "check"], 30)

    (call,) = uv_calls
    target_python = clone / ".venv" / "bin" / "python"
    assert command(call) == [str(target_python), "-m", "ruff", "check"]


def test_programs_find_the_clone_environment_tools_first(
    clone: Path, uv_calls: list[dict[str, Any]]
) -> None:
    (clone / ".venv" / "bin").mkdir(parents=True)
    (clone / ".venv" / "bin" / "python").touch()

    environment.run_program(clone, PYTHON_DEFAULTS, ["make", "lint"], 30)

    (call,) = uv_calls
    assert command(call) == ["make", "lint"]
    assert variables(call)["PATH"].split(":")[0] == str(clone / ".venv" / "bin")
    assert variables(call)["UV_FROZEN"] == "1"


def test_programs_receive_the_variables_of_their_toolchain(
    clone: Path, uv_calls: list[dict[str, Any]]
) -> None:
    toolchain = replace(GO_DEFAULTS, test_variables={"GOFLAGS": "-mod=mod"})

    environment.run_program(
        clone,
        toolchain,
        ["go", "test", "./..."],
        30,
        toolchain.test_variables,
    )

    (call,) = uv_calls
    assert variables(call)["GOFLAGS"] == "-mod=mod"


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
    clone: Path,
    uv_calls: list[dict[str, Any]],
    packages: tuple[str, ...],
    arguments: list[str],
) -> None:
    python = _clone_python(clone, *packages)

    environment.run_pytest(clone, PYTHON_DEFAULTS, "pytest", 60)

    (call,) = uv_calls
    assert command(call) == [str(python), "-m", *arguments]


def _suite_result(
    monkeypatch: pytest.MonkeyPatch, returncode: int, stdout: str = "", stderr: str = ""
) -> None:
    monkeypatch.setattr(
        environment,
        "run_pytest",
        lambda repository, toolchain, test, timeout: subprocess.CompletedProcess(
            [], returncode, stdout, stderr
        ),
    )


@pytest.mark.parametrize("returncode", [0, 5])
def test_baseline_accepts_a_passing_or_empty_suite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, returncode: int
) -> None:
    _suite_result(monkeypatch, returncode)

    environment.check_baseline(tmp_path, (PYTHON_DEFAULTS,), 60)


def test_baseline_reports_tests_that_already_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _suite_result(monkeypatch, 1, stdout="1 failed in 0.1s")

    with pytest.raises(ValueError, match=r"before any change.*\n1 failed in 0\.1s"):
        environment.check_baseline(tmp_path, (PYTHON_DEFAULTS,), 60)


def test_baseline_reports_a_repository_without_pytest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _suite_result(monkeypatch, 1, stderr="/usr/bin/python: No module named pytest")

    with pytest.raises(ValueError, match="Wonka needs a uv project"):
        environment.check_baseline(tmp_path, (PYTHON_DEFAULTS,), 60)


def test_baseline_reports_a_go_failure_with_its_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        environment,
        "run_tests",
        lambda repository, toolchain, test, timeout: subprocess.CompletedProcess(
            [], 1, "FAIL\texample.com/widgets\t0.2s\n", ""
        ),
    )

    with pytest.raises(ValueError, match=r"before any change.*\nFAIL"):
        environment.check_baseline(tmp_path, (GO_DEFAULTS,), 60)


def test_baseline_reports_a_type_check_that_already_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checked: list[str] = []

    def type_error(
        repository: Path, toolchain: Toolchain, test: str, timeout: int
    ) -> subprocess.CompletedProcess[str]:
        checked.append(test)
        failing = test == toolchain.typecheck
        return subprocess.CompletedProcess([], int(failing), "error TS2741", "")

    monkeypatch.setattr(environment, "run_tests", type_error)
    web = replace(
        NODE_DEFAULTS, typecheck="npx --no-install tsc --noEmit", folder="web"
    )

    with pytest.raises(
        ValueError,
        match=r"type check \(npx --no-install tsc --noEmit in web/\) fails before "
        r"any change.*a typecheck script in web/package\.json.*\nerror TS2741",
    ):
        environment.check_baseline(tmp_path, (web,), 60)
    assert checked == ["npm test", "npx --no-install tsc --noEmit"]


def test_baseline_reports_a_suite_that_times_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def times_out(
        repository: Path, toolchain: Toolchain, test: str, timeout: int
    ) -> None:
        raise subprocess.TimeoutExpired("pytest", timeout)

    monkeypatch.setattr(environment, "run_pytest", times_out)

    with pytest.raises(ValueError, match="did not finish within 60 seconds"):
        environment.check_baseline(tmp_path, (PYTHON_DEFAULTS,), 60)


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


def test_every_kind_of_step_is_recorded_in_the_built_in_image(
    clone: Path, uv_calls: list[dict[str, Any]]
) -> None:
    steps = Steps()

    with recording(steps.record):
        install_dependencies(clone, (PYTHON_DEFAULTS,), 60, ())
        environment.run_module(clone, PYTHON_DEFAULTS, ["pytest"], 30)
        environment.run_program(clone, PYTHON_DEFAULTS, ["make", "lint"], 30)

    assert [
        (step["step"], step["command"], step["image"]) for step in steps.entries
    ] == [
        ("install", ["uv", "sync", "--frozen"], PYTHON_IMAGE),
        ("module", ["pytest"], PYTHON_IMAGE),
        ("program", ["make", "lint"], PYTHON_IMAGE),
    ]
    assert steps.finished == steps.entries
    assert [step["exit_code"] for step in steps.entries] == [0, 0, 0]
    assert all(command(call)[0] != sys.executable for call in uv_calls)


def test_every_kind_of_step_is_recorded_in_the_configured_image(
    clone: Path, uv_calls: list[dict[str, Any]]
) -> None:
    sandbox()
    toolchain = sandboxed()
    steps = Steps()

    with recording(steps.record):
        install_dependencies(clone, (toolchain,), 60, ())
        environment.run_module(clone, toolchain, ["pytest"], 30)
        environment.run_program(clone, toolchain, ["make", "lint"], 30)

    assert [(step["step"], step["image"]) for step in steps.entries] == [
        ("install", SANDBOX_IMAGE),
        ("module", SANDBOX_IMAGE),
        ("program", SANDBOX_IMAGE),
    ]


def test_a_failed_step_saves_at_most_the_redacted_end_of_its_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sandbox()
    podman_exits(monkeypatch, 3, "x" * 10_000 + " password=hunter2")
    steps = Steps()

    with recording(steps.record):
        environment.run_module(tmp_path, sandboxed(), ["pytest"], 30)

    (step,) = steps.entries
    assert step["exit_code"] == 3
    assert step["timed_out"] is False
    assert len(step["output_tail"]) == OUTPUT_TAIL_CHARS
    assert step["output_tail"].endswith("password=<redacted>")


def test_a_failed_install_is_recorded_before_it_stops_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone = tmp_path / "a" / "b" / "1" / "repo"
    clone.mkdir(parents=True)
    sandbox()
    podman_exits(monkeypatch, 1, "no solution")
    steps = Steps()

    with (
        pytest.raises(ValueError, match="uv sync --frozen failed"),
        recording(steps.record),
    ):
        install_dependencies(clone, (sandboxed(),), 60, ())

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
        environment.run_module(tmp_path, sandboxed(), ["pytest"], 30)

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
        environment.run_module(tmp_path, sandboxed(), ["pytest"], 30)

    (step,) = steps.finished
    assert "image not known" in step.get("error", "")
    assert step["exit_code"] is None


def test_nothing_is_recorded_outside_a_recording_block(tmp_path: Path) -> None:
    steps = Steps()

    with recording(steps.record):
        pass
    environment.run_module(tmp_path, PYTHON_DEFAULTS, ["pytest"], 30)

    assert steps.entries == []


def test_each_toolchain_installs_in_its_own_folder(
    clone: Path, uv_calls: list[dict[str, Any]]
) -> None:
    web = replace(PYTHON_DEFAULTS, install="make install", folder="web")

    install_dependencies(clone, (PYTHON_DEFAULTS, web), 60, ())

    assert [(command(call), workdir(call)) for call in uv_calls] == [
        (["uv", "sync", "--frozen"], clone),
        (["make", "install"], clone / "web"),
    ]


def test_a_folders_commands_run_there_with_its_own_environment(
    clone: Path, uv_calls: list[dict[str, Any]]
) -> None:
    web = replace(PYTHON_DEFAULTS, folder="web")
    python = _clone_python(clone / "web", "pytest")

    environment.run_module(clone, web, ["pytest"], 30)
    environment.run_program(clone, web, ["make", "lint"], 30)

    module, program = uv_calls
    assert command(module) == [str(python), "-m", "pytest"]
    assert workdir(module) == workdir(program) == clone / "web"
    assert variables(program)["PATH"].startswith(str(python.parent))


def test_the_baseline_runs_every_toolchain_with_tests_and_names_the_failing_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[str] = []

    def run_tests(
        repository: Path, toolchain: Toolchain, test: str, timeout: int
    ) -> subprocess.CompletedProcess[str]:
        ran.append(f"{test}{toolchain.place}")
        return subprocess.CompletedProcess([], 1 if toolchain.folder == "api" else 0)

    monkeypatch.setattr(environment, "run_tests", run_tests)
    untested = replace(GO_DEFAULTS, test=None, folder="web")
    api = replace(GO_DEFAULTS, folder="api")

    with pytest.raises(ValueError, match="before any change"):
        environment.check_baseline(tmp_path, (PYTHON_DEFAULTS, untested, api), 60)

    assert ran == ["pytest", "go test ./... in api/"]
