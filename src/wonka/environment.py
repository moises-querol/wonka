"""Running a cloned repository's own code: its install, tests, linter, and tools.

Every process that executes code from a clone goes through here, into a
container of `wonka.sandbox` in its toolchain's image, which starts with no
credentials. Each one is reported to the recorder that `recording` sets, so a
run's log shows them all.
"""

from __future__ import annotations

import logging
import shlex
import subprocess
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar
from functools import partial
from pathlib import Path, PurePosixPath

from wonka import install_record, sandbox
from wonka.lockfiles import rule
from wonka.lockfiles.model import Reader
from wonka.redact import log_tail
from wonka.toolchain import (
    NODE_PACKAGE,
    NODE_TYPECHECK,
    NODE_TYPECHECK_SCRIPT,
    ROOT,
    Toolchain,
    in_folder,
    resolve,
)
from wonka.workspace.log import CodeStep

logger = logging.getLogger(__name__)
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
    image: str,
    run: Callable[[], subprocess.CompletedProcess[str]],
    *,
    private: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Run one step, reporting how it ended even when it raises.

    A `private` one reports nothing it printed.
    """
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
        if result.returncode and not private:
            entry["output_tail"] = log_tail(f"{result.stdout}{result.stderr}")
    return result


def install_dependencies(
    repository: Path,
    toolchains: Sequence[Toolchain],
    timeout: int,
    approved: Sequence[Reader],
    allowed: rule.Allowed = rule.NOTHING_ALLOWED,
) -> None:
    """Run each toolchain's install command in its folder of a clone.

    Each of `approved` reads the files of a commit, such as the base branch's,
    whose packages an install may fetch, and `allowed` holds those a person
    approved for the issue. Any other package raises
    `LockFileError` before the first install, and also before an install that
    would be skipped. The check repeats before each later install, since the
    ones before it ran code that could change the clone.

    An install is skipped while what it reads is unchanged since the folder's
    last one, as `install_record` decides. The lock file is installed as
    committed and never rewritten, so installing leaves no change in the clone.
    """
    rule.check(repository, toolchains, approved, allowed)
    for index, toolchain in enumerate(toolchains):
        if index:
            rule.check(repository, (toolchain,), approved, allowed)
        _install(repository, toolchain, timeout)


def _install(repository: Path, toolchain: Toolchain, timeout: int) -> None:
    """Run one toolchain's install command in its folder of a clone."""
    command = shlex.split(toolchain.install)
    image = toolchain.image
    directory = toolchain.directory(repository)
    fingerprint = install_record.fingerprint(repository, toolchain)
    if install_record.is_current(repository, toolchain, fingerprint):
        logger.debug(
            "Skipped installing dependencies with %s in folder %s because nothing "
            "it installs from changed",
            toolchain.install,
            directory,
        )
        return
    install_record.remember(repository, toolchain, None)
    logger.info(
        "Started installing dependencies with %s in folder %s",
        toolchain.install,
        directory,
    )
    run = partial(sandbox.install, repository, image, command, toolchain, timeout)
    try:
        result = _recorded("install", command, image, run)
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


def resolve_packages(
    folder: Path,
    toolchain: Toolchain,
    command: list[str],
    timeout: int,
    *,
    private: bool = False,
    variables: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a package manager on a copy of the manifests, as an install runs.

    The log keeps nothing a `private` one prints, as that may hold a secret.
    `variables` replace the image's own.
    """
    assigned = [f"{name}={value}" for name, value in (variables or {}).items()]
    whole = ["env", *assigned, *command] if assigned else command
    run = partial(sandbox.install, folder, toolchain.image, whole, toolchain, timeout)
    try:
        return _recorded("install", command, toolchain.image, run, private=private)
    except subprocess.TimeoutExpired as error:
        raise ValueError(
            f"{shlex.join(command[:2])}{toolchain.place} did not finish within "
            f"{timeout} seconds."
        ) from error


def run_module(
    repository: Path, toolchain: Toolchain, arguments: list[str], timeout: int
) -> subprocess.CompletedProcess[str]:
    """Run a Python module the toolchain names, such as pytest or Ruff, in a clone.

    It runs in the toolchain's folder, with that folder's own virtual
    environment when it has one, otherwise the image's python.
    """
    image = toolchain.image
    # The arguments come from `tools._command`, which allows the toolchain's
    # test and lint commands only.
    run = partial(sandbox.run_module, repository, image, arguments, timeout, toolchain)
    return _recorded("module", arguments, image, run)


def run_program(
    repository: Path,
    toolchain: Toolchain,
    arguments: list[str],
    timeout: int,
    variables: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a command the toolchain, or the clone's guidelines or skills, name.

    It runs in the toolchain's folder, whose virtual environment comes first on
    PATH, so its tools are found, and uv installs its lock file as committed
    without rewriting it. `variables` reach this command only, such as a Go
    test's offline settings.
    """
    image = toolchain.image
    # The arguments come from `tools._command` or `tools._guideline_command`.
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
    working in its folder. Nothing records it: it runs on the terminal, so
    Wonka never sees its output.
    """
    toolchain = in_folder(resolve(repository, slug), folder)
    return sandbox.attach(
        repository,
        toolchain.image,
        command,
        install=install,
        write=write,
        timeout=timeout,
        toolchain=toolchain,
    )


def has_xdist(repository: Path, toolchain: Toolchain) -> bool:
    """Whether the environment that runs a folder's tests has pytest-xdist."""
    return sandbox.has_xdist(toolchain.directory(repository))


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
    """Run `test`, one of the toolchain's checks, in its folder.

    The full pytest suite keeps its pytest-xdist handling. Any other check,
    such as Go's tests or Node's type check, runs as a program under the
    toolchain's test variables; in a container it has no network.
    """
    if toolchain.runs_pytest and test == toolchain.test:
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
    """Fail when a toolchain's checks do not pass before anything was changed.

    Otherwise every round would be spent on failures the work did not cause.
    A pytest suite that has no tests yet is accepted, and a toolchain with no
    test command runs only its type check, if any. A type check that fails
    names the script that would replace it.
    """
    for toolchain in toolchains:
        for check in toolchain.checks:
            _check_baseline(repository, toolchain, check, timeout)


def _check_baseline(
    repository: Path, toolchain: Toolchain, test: str, timeout: int
) -> None:
    """Fail when one toolchain's check does not pass before anything was changed."""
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
    if test == toolchain.typecheck:
        raise ValueError(
            f"The repository's type check ({test}{toolchain.place}) fails before "
            "any change, so nothing was implemented. Fix it on the default "
            f"branch first{_typecheck_script_hint(toolchain)}.\n"
            f"{output[-_ERROR_TAIL_CHARS:]}"
        )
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


def _typecheck_script_hint(toolchain: Toolchain) -> str:
    """Name the script that replaces a built-in type check, or nothing for one."""
    if toolchain.typecheck == NODE_TYPECHECK:
        return ""
    package = PurePosixPath(toolchain.folder, NODE_PACKAGE)
    return f", or define a {NODE_TYPECHECK_SCRIPT} script in {package} that checks it"
