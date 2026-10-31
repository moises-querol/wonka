#!/usr/bin/env python3
"""Open an issue's clone in the container Wonka would run its code in, to debug it.

The flags come from Wonka's own `_sandbox_command`, so they stay what a run uses.
Only three things differ: the container has no issue label, so `wonka work` never
removes it as a leftover; it has a terminal when there is one; and the command is
yours. It changes the clone, as a run does, so re-clone or `wonka clean` afterwards
when that matters.

    uv run scripts/sandbox_shell.py https://github.com/acme/widgets/issues/42
    uv run scripts/sandbox_shell.py acme/widgets/42 --mode install -- uv sync --frozen
    uv run scripts/sandbox_shell.py acme/widgets/42 --mode install --network pasta
"""

from __future__ import annotations

import argparse
import os
import shlex
import sys
from collections.abc import Sequence
from pathlib import Path

from wonka.git import IssueReference
from wonka.sandbox.podman import (
    _UV_CACHE_DIRECTORY,
    _sandbox_command,
    _sandbox_variables,
)
from wonka.settings import github_host, sandbox_image, workspace_root
from wonka.workspace import IssueWorkspace, lock_held

_DEFAULT_TIMEOUT_SECONDS = 3600


def issue_reference(issue: str) -> IssueReference:
    """Read an issue URL, or `<owner>/<repository>/<number>`."""
    pieces = issue.strip().split("/")
    if len(pieces) == 3 and pieces[2].isdigit():
        return IssueReference(pieces[0], pieces[1], int(pieces[2]), github_host())
    return IssueReference.parse(issue, github_host())


def container_command(
    repository: Path,
    image: str,
    command: Sequence[str],
    *,
    mode: str = "test",
    network: str | None = None,
    timeout: int = _DEFAULT_TIMEOUT_SECONDS,
    terminal: bool = False,
) -> list[str]:
    """Return the podman command, as Wonka builds it for that kind of step."""
    variables = _sandbox_variables(repository)
    cache = None
    if mode == "install":
        cache = repository.parent.parent / _UV_CACHE_DIRECTORY
        variables |= {"UV_CACHE_DIR": str(cache), "UV_PYTHON_DOWNLOADS": "never"}
    else:
        variables["UV_FROZEN"] = "1"
    built = _sandbox_command(
        image,
        list(command),
        variables,
        timeout=timeout,
        repository=repository,
        network=mode == "install",
        cache=cache,
    )
    label = built.index("--label")
    del built[label : label + 2]
    if network is not None:
        current = next(
            index for index, part in enumerate(built) if part.startswith("--network=")
        )
        built[current] = f"--network={network}"
    if terminal:
        built[2:2] = ["-it"]
    return built


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("issue", help="issue URL, or <owner>/<repository>/<number>")
    parser.add_argument(
        "--mode",
        choices=("test", "install"),
        default="test",
        help="test: no network, as tests run; install: an install's network and cache",
    )
    parser.add_argument(
        "--network", help="replace the network, such as none or pasta:--no-map-gw"
    )
    parser.add_argument("--image", help="image to use instead of [sandbox] image")
    parser.add_argument(
        "--timeout",
        type=int,
        default=_DEFAULT_TIMEOUT_SECONDS,
        help="seconds until podman stops the container",
    )
    parser.add_argument(
        "--force", action="store_true", help="go on while Wonka is working on the issue"
    )
    parser.add_argument(
        "--print", action="store_true", help="print the command instead of running it"
    )
    parser.add_argument(
        "command", nargs="*", help="command to run after --; a shell by default"
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        reference = issue_reference(args.issue)
    except ValueError as error:
        parser.error(str(error))
    workspace = IssueWorkspace.for_issue(workspace_root(), reference)
    repository = workspace.repository
    if not repository.is_dir():
        parser.error(f"{repository} does not exist: Wonka has not cloned this issue.")
    image = args.image or sandbox_image()
    if image is None:
        parser.error("Set [sandbox] image in the config file, or pass --image.")
    if lock_held(workspace.root) and not args.force:
        parser.error(
            "Wonka is working on this issue now; pass --force to go on anyway."
        )
    if args.mode == "install":
        (repository.parent.parent / _UV_CACHE_DIRECTORY).mkdir(exist_ok=True)
    built = container_command(
        repository,
        image,
        args.command or ["bash"],
        mode=args.mode,
        network=args.network,
        timeout=args.timeout,
        terminal=sys.stdin.isatty() and sys.stdout.isatty(),
    )
    print(f"$ {shlex.join(built)}", file=sys.stderr, flush=True)
    if args.print:
        return 0
    os.execvp(built[0], built)  # noqa: S606
    return 1  # execvp replaces this process, so this is never reached.


if __name__ == "__main__":
    sys.exit(main())
