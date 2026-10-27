"""Inspect every issue workspace without contacting GitHub."""

from __future__ import annotations

import argparse

from wonka.settings import workspace_root
from wonka.workspace import FINISHED, IssueWorkspace


def _status(workspace: IssueWorkspace) -> tuple[str | None, str]:
    """One workspace's recorded status and its line, never failing on a bad log."""
    try:
        log = workspace.read_log()
        if log is None:
            return None, "log.json missing"
        status = log.get("status")
        pull_request = log.get("pull_request")
        url = pull_request["url"] if pull_request is not None else ""
        if not isinstance(status, str) or not isinstance(url, str):
            raise ValueError(f"{workspace.log} has an invalid status or URL.")
    except (OSError, ValueError, KeyError, TypeError):
        return None, "log.json unreadable"
    return status, f"{status} {url}".rstrip()


def run(args: argparse.Namespace) -> int:
    """Print the locally recorded state of every issue workspace.

    Issues whose pull request is recorded as merged or closed are left out
    unless `--all` asks for them.
    """
    for workspace in IssueWorkspace.all(workspace_root()):
        status, line = _status(workspace)
        if args.all or status not in FINISHED:
            print(f"{workspace.slug}#{workspace.root.name} {line}")
    return 0
