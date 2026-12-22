"""Commands that call no model start without importing a model SDK.

Each check runs in a fresh Python process, since this one has loaded the SDKs
already, and inspects its `sys.modules`.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from helpers import ISSUE_URL

import wonka

# The model SDKs and the LangChain packages that wrap them.
SDKS = (
    "anthropic",
    "openai",
    "langchain",
    "langchain_core",
    "langchain_anthropic",
    "langchain_openai",
    "langchain_google_genai",
    "google.genai",
)
# Prints the SDK modules loaded once the script given before it has run.
LOADED = f"""
import json, sys
sdks = {SDKS!r}
print(json.dumps(sorted(
    name for name in sys.modules
    if any(name == sdk or name.startswith(sdk + ".") for sdk in sdks)
)))
"""
# Runs `wonka.cli.main` on the arguments in argv, faking podman and gh as the
# tests' `no_real_gh` fixture does; prints its exit code on stderr.
RUN_CLI = """
import subprocess, sys
real_run = subprocess.run

def fake_run(arguments, *args, **kwargs):
    if arguments[0] == "gh":
        raise AssertionError(f"Tests must fake gh; it ran as {arguments}.")
    if arguments[0] == "podman":
        listing = arguments[1:2] in (["ps"], ["images"])
        return subprocess.CompletedProcess(
            arguments, 0, "[]" if listing else "ran\\n", ""
        )
    return real_run(arguments, *args, **kwargs)

subprocess.run = fake_run
from wonka import cli
try:
    code = cli.main(sys.argv[1:])
except SystemExit as exit:
    code = exit.code
print(f"exit {code}", file=sys.stderr)
"""


def _loaded_sdks(script: str, *argv: str) -> tuple[list[str], str]:
    """The SDK modules a fresh Python loads running `script`, and its stderr."""
    source = str(Path(wonka.__file__).parents[1])
    path = os.pathsep.join(filter(None, [source, os.environ.get("PYTHONPATH")]))
    finished = subprocess.run(
        [sys.executable, "-c", script + LOADED, *argv],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": path},
        timeout=60,
        check=True,
    )
    return json.loads(finished.stdout.splitlines()[-1]), finished.stderr


@pytest.mark.parametrize("module", ["wonka.config", "wonka.settings", "wonka.store"])
def test_reading_the_configuration_imports_no_model_sdk(module: str) -> None:
    loaded, _ = _loaded_sdks(f"import {module}")

    assert loaded == []


@pytest.mark.parametrize(
    "argv",
    [
        ["status"],
        ["usage"],
        ["status", ISSUE_URL],
        ["status", "--lessons", "acme/widgets"],
        ["db", "current"],
        ["clean"],
        ["--help"],
    ],
    ids=" ".join,
)
def test_a_command_that_calls_no_model_imports_no_model_sdk(argv: list[str]) -> None:
    loaded, err = _loaded_sdks(RUN_CLI, *argv)

    assert loaded == []
    # The log of an issue Wonka never took fails, after running all the same.
    expected = 2 if ISSUE_URL in argv else 0
    assert err.splitlines()[-1] == f"exit {expected}"


def test_a_command_that_calls_a_model_imports_its_sdks() -> None:
    loaded, _ = _loaded_sdks("import wonka.plan.command")

    assert "anthropic" in loaded
