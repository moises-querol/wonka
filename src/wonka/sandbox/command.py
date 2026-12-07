"""Open an issue's clone in the container Wonka runs its code in, to debug it."""

from __future__ import annotations

import argparse
import re

from wonka import environment
from wonka.git import IssueReference
from wonka.settings import github_host, workspace_root
from wonka.workspace.issue import IssueWorkspace

_DEFAULT_COMMAND = ["bash"]
# Long enough to debug, and short enough that a forgotten session frees its issue.
_TIMEOUT_SECONDS = 3600


def _issue_reference(issue: str) -> IssueReference:
    """Read an issue URL, or `<owner>/<repository>/<number>`."""
    host = github_host()
    short = re.fullmatch(r"([^/]+/[^/]+)/(\d+)", issue.strip())
    url = f"{host.web_url}/{short[1]}/issues/{short[2]}" if short else issue
    return IssueReference.parse(url, host)


def run(args: argparse.Namespace) -> int:
    """Run a command, or a shell, in the issue's container; return its exit code.

    It holds the issue's lock, so Wonka leaves the issue alone meanwhile and
    `remove_leftover_containers` only removes the container of a killed session.
    """
    reference = _issue_reference(args.issue)
    workspace = IssueWorkspace.for_issue(workspace_root(), reference)
    if not workspace.repository.is_dir():
        raise ValueError(
            f"{workspace.repository} does not exist: Wonka has no clone of this issue."
        )
    log = workspace.read_log()
    # The changes of an issue may go to another repository than its own.
    slug = log["repository"] if log and "repository" in log else reference.slug
    with workspace.store.hold(reference):
        return environment.open_sandbox(
            workspace.repository,
            slug,
            args.arguments or _DEFAULT_COMMAND,
            install=args.install,
            write=args.write,
            timeout=_TIMEOUT_SECONDS,
            folder=args.folder,
        )
