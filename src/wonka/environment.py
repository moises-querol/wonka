"""Running a cloned repository's own code: its install, tests, linter, and tools.

Every process that executes code from a clone goes through here, with an
environment that carries no credentials: on the host, or in a container of
`wonka.sandbox` when the repository's toolchain names an image. Each one is
reported to the recorder that `recording` sets, so a run's log shows them all.
"""

from __future__ import annotations

import importlib.util
import logging
import os
import shlex
import subprocess
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar
from functools import partial
from pathlib import Path

from wonka import install_record, sandbox
from wonka.redact import SECRET_SUFFIXES, log_tail
from wonka.toolchain import ROOT, Toolchain, in_folder, resolve
from wonka.workspace.log import CodeStep

logger = logging.getLogger(__name__)
# A forwarded SSH agent signs in as the user without any key in the environment.
_SECRET_NAMES = {"SSH_AUTH_SOCK"}
_ERROR_TAIL_CHARS = 2000
# pytest's exit code for a suite that has no tests yet.
_NO_TESTS_COLLECTED = 5


StepRecorder = Callable[[CodeStep], AbstractContextManager[None]]
_recorder: ContextVar[StepRecorder | None] = ContextVar("recorder", default=None)


@contextmanager
def recording(recorder: StepRecorder) -> Iterator[None]:
    """Report every process the block starts to `recorder`, which times it."""
    token = _recorder.set(recorder)
    try:
        yield
    finally:
        _recorder.reset(token)


def _recorded(
    step: str,
    command: list[str],
    image: str | None,
    run: Callable[[], subprocess.CompletedProcess[str]],
) -> subprocess.CompletedProcess[str]:
    """Run one step, reporting how it ended even when it raises."""
    entry: CodeStep = {
        "step": step,
        "command": command,
        "image": image,
        "exit_code": None,
        "timed_out": False,
        "output_tail": "",
    }
    recorder = _recorder.get()
    with recorder(entry) if recorder else nullcontext():
        try:
            result = run()
        except subprocess.TimeoutExpired:
            entry["timed_out"] = True
            raise
        except Exception as error:
            entry["error"] = log_tail(str(error))
            raise
        entry["exit_code"] = result.returncode
        if result.returncode:
            entry["output_tail"] = log_tail(f"{result.stdout}{result.stderr}")
    return result


def subprocess_environment() -> dict[str, str]:
    """Return the environment without credentials, for running repository code.

    Tests and build scripts of a cloned repository are untrusted, so they must
    not inherit the GitHub token or the model provider keys.
    """
    environment = {
        name: value
        for name, value in os.environ.items()
        if not name.endswith(SECRET_SUFFIXES) and name not in _SECRET_NAMES
    }
    # Wonka's own virtual environment must not leak into the target's tools.
    environment.pop("VIRTUAL_ENV", None)
    # Keep bytecode caches out of clones whose .gitignore does not cover them.
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    return environment


def _on_host(
    repository: Path, command: list[str], variables: dict[str, str], timeout: int
) -> subprocess.CompletedProcess[str]:
    """Run a command of a clone on this machine, with the given environment."""
    # uv and the guidelines' tools are looked up on PATH like every tool Wonka runs.
    return subprocess.run(  # noqa: S603
        command,
        cwd=repository,
        env=variables,
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )


def install_dependencies(
    repository: Path, toolchains: Sequence[Toolchain], timeout: int
) -> None:
    """Run each toolchain's install command in its folder of a clone.

    An install is skipped while what it reads is unchanged since the folder's
    last one, as `install_record` decides. The lock file is installed as
    committed and never rewritten, so installing leaves no change in the clone.
    """
    for toolchain in toolchains:
        _install(repository, toolchain, timeout)


def _install(repository: Path, toolchain: Toolchain, timeout: int) -> None:
    """Run one toolchain's install command in its folder of a clone."""
    command = shlex.split(toolchain.install)
    image = toolchain.image
    directory = toolchain.directory(repository)
    fingerprint = install_record.fingerprint(repository, toolchain)
    if install_record.is_current(repository, toolchain, fingerprint):
        logger.debug(
            "dependencies: skipped %s in %s; nothing it installs from changed",
            toolchain.install,
            directory,
        )
        return
    install_record.remember(repository, toolchain, None)
    logger.info("dependencies: running %s in %s", toolchain.install, directory)
    if image is None:
        run = partial(_on_host, directory, command, subprocess_environment(), timeout)
    else:
        run = partial(sandbox.install, repository, image, command, toolchain, timeout)
    try:
        result = _recorded("install", command, image, run)
    except FileNotFoundError as error:
        raise ValueError(
            f"{command[0]} is required to install the repository's dependencies."
        ) from error
    except subprocess.TimeoutExpired as error:
        raise ValueError(
            f"{toolchain.install}{toolchain.place} did not finish within "
            f"{timeout} seconds."
        ) from error
    if result.returncode:
        raise ValueError(
            f"{toolchain.install}{toolchain.place} failed: "
            f"{result.stderr[-_ERROR_TAIL_CHARS:]}"
        )
    install_record.remember(repository, toolchain, fingerprint)


def _clone_environment(directory: Path) -> Path | None:
    """Return a folder's own virtual environment, if it has one."""
    environment = directory / ".venv"
    return environment if (environment / "bin" / "python").is_file() else None


def run_module(
    repository: Path, toolchain: Toolchain, arguments: list[str], timeout: int
) -> subprocess.CompletedProcess[str]:
    """Run a Python module the toolchain names, such as pytest or Ruff, in a clone.

    It runs in the toolchain's folder, with that folder's own virtual
    environment when it has one, otherwise the interpreter Wonka runs on, or
    the image's python in a sandbox.
    """
    image = toolchain.image
    directory = toolchain.directory(repository)
    # The arguments come from `tools._command`, which allows the toolchain's
    # test and lint commands only.
    if image is None:
        environment = _clone_environment(directory)
        python = environment / "bin" / "python" if environment else sys.executable
        run = partial(
            _on_host,
            directory,
            [str(python), "-m", *arguments],
            subprocess_environment(),
            timeout,
        )
    else:
        run = partial(
            sandbox.run_module, repository, image, arguments, timeout, toolchain
        )
    return _recorded("module", arguments, image, run)


def run_program(
    repository: Path,
    toolchain: Toolchain,
    arguments: list[str],
    timeout: int,
    variables: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a command the toolchain or the clone's guidelines name, inside it.

    It runs in the toolchain's folder, whose virtual environment comes first on
    PATH, so its tools are found, and uv installs its lock file as committed
    without rewriting it. `variables` reach this command only, such as a Go
    test's offline settings.
    """
    image = toolchain.image
    directory = toolchain.directory(repository)
    # The arguments come from `tools._command` or `tools._guideline_command`.
    if image is None:
        environment = subprocess_environment()
        clone = _clone_environment(directory)
        if clone:
            environment["PATH"] = os.pathsep.join(
                [str(clone / "bin"), environment.get("PATH", "")]
            )
        environment["UV_FROZEN"] = "1"
        if variables:
            environment |= dict(variables)
        run = partial(_on_host, directory, arguments, environment, timeout)
    else:
        run = partial(
            sandbox.run_program,
            repository,
            image,
            arguments,
            timeout,
            toolchain=toolchain,
            variables=variables,
        )
    return _recorded("program", arguments, image, run)


def open_sandbox(
    repository: Path,
    slug: str,
    command: list[str],
    *,
    install: bool,
    write: bool,
    timeout: int,
    folder: str = ROOT,
) -> int:
    """Run a person's command in the container of a folder's toolchain.

    Returns its exit code. The container is the toolchain's, in its image,
    working in its folder. Only the sandbox opens one, never this machine, and
    nothing records it: it runs on the terminal, so Wonka never sees its output.
    """
    toolchain = in_folder(resolve(repository, slug), folder)
    image = toolchain.image
    if image is None:
        raise ValueError(
            "Python code runs on this machine: set [toolchains.python] image in "
            "the config file to open a sandbox."
        )
    return sandbox.attach(
        repository,
        image,
        command,
        install=install,
        write=write,
        timeout=timeout,
        toolchain=toolchain,
    )


def has_xdist(repository: Path, toolchain: Toolchain) -> bool:
    """Whether the environment that runs a folder's tests has pytest-xdist."""
    directory = toolchain.directory(repository)
    if toolchain.image is not None:
        return sandbox.has_xdist(directory)
    environment = _clone_environment(directory)
    if environment is None:
        return importlib.util.find_spec("xdist") is not None
    return any(environment.glob("lib/python*/site-packages/xdist/__init__.py"))


def run_pytest(
    repository: Path, toolchain: Toolchain, test: str, timeout: int
) -> subprocess.CompletedProcess[str]:
    """Run a folder's full pytest suite, on every CPU when pytest-xdist is there."""
    arguments = shlex.split(test)
    if has_xdist(repository, toolchain):
        arguments += ["-n", "auto"]
    logger.debug("tests: running %s%s", " ".join(arguments), toolchain.place)
    return run_module(repository, toolchain, arguments, timeout)


def run_tests(
    repository: Path, toolchain: Toolchain, test: str, timeout: int
) -> subprocess.CompletedProcess[str]:
    """Run `test`, the toolchain's full test command, in its folder.

    pytest keeps its pytest-xdist handling. Any other test command, such as Go's,
    runs as a program under the toolchain's test variables; in a container it
    has no network.
    """
    if toolchain.runs_pytest:
        return run_pytest(repository, toolchain, test, timeout)
    logger.debug("tests: running %s%s", test, toolchain.place)
    return run_program(
        repository,
        toolchain,
        shlex.split(test),
        timeout,
        toolchain.test_variables,
    )


def check_baseline(
    repository: Path, toolchains: Sequence[Toolchain], timeout: int
) -> None:
    """Fail when a toolchain's tests do not pass before anything was changed.

    Otherwise every round would be spent on failures the work did not cause.
    A pytest suite that has no tests yet is accepted, and a toolchain with no
    test command is skipped.
    """
    for toolchain in toolchains:
        if toolchain.test is not None:
            _check_baseline(repository, toolchain, toolchain.test, timeout)


def _check_baseline(
    repository: Path, toolchain: Toolchain, test: str, timeout: int
) -> None:
    """Fail when one toolchain's tests do not pass before anything was changed."""
    try:
        result = run_tests(repository, toolchain, test, timeout)
    except subprocess.TimeoutExpired as error:
        raise ValueError(
            f"The repository's tests ({test}{toolchain.place}) did not finish "
            f"within {timeout} seconds before any change. Raise "
            "command_timeout_seconds in [apply] of the config file."
        ) from error
    if result.returncode == 0 or (
        toolchain.runs_pytest and result.returncode == _NO_TESTS_COLLECTED
    ):
        return
    output = f"{result.stdout}{result.stderr}"
    if toolchain.runs_pytest and "No module named pytest" in output:
        raise ValueError(
            "pytest is not installed for the repository. Wonka needs a uv "
            "project: a uv.lock whose environment includes pytest."
        )
    raise ValueError(
        "The repository's tests fail before any change, so nothing was "
        "implemented. Fix them on the default branch first.\n"
        f"{output[-_ERROR_TAIL_CHARS:]}"
    )
