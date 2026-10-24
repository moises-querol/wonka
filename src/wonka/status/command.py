"""Inspect every issue workspace without contacting GitHub."""

from __future__ import annotations

import argparse

from wonka.settings import workspace_root
from wonka.workspace import IssueWorkspace


def _status(workspace: IssueWorkspace) -> str:
    """Describe one workspace's log without failing on a damaged log."""
    try:
        log = workspace.read_log()
        if log is None:
            return "log.json missing"
        status = log.get("status")
        pull_request = log.get("pull_request")
        url = pull_request["url"] if pull_request is not None else ""
        if not isinstance(status, str) or not isinstance(url, str):
            raise ValueError(f"{workspace.log} has an invalid status or URL.")
    except (OSError, ValueError, KeyError, TypeError):
        return "log.json unreadable"
    return f"{status} {url}".rstrip()


def run(args: argparse.Namespace) -> int:
    """Print the locally recorded state of every issue workspace."""
    for workspace in IssueWorkspace.all(workspace_root()):
        print(f"{workspace.slug}#{workspace.root.name} {_status(workspace)}")
    return 0
