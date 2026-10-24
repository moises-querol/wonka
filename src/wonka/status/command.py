"""Inspect every issue workspace without contacting GitHub."""

from __future__ import annotations

import argparse

from wonka.settings import workspace_root
from wonka.workspace import IssueWorkspace


def _identity(workspace: IssueWorkspace) -> str:
    return (
        f"{workspace.root.parent.parent.name}/{workspace.root.parent.name}"
        f"#{workspace.root.name}"
    )


def run(args: argparse.Namespace) -> int:
    """Print the locally recorded state of every issue workspace."""
    for workspace in IssueWorkspace.all(workspace_root()):
        identity = _identity(workspace)
        try:
            log = workspace.read_log()
            if log is None:
                print(f"{identity} log.json missing")
                continue
            status = log["status"]
            pull_request = log.get("pull_request")
            url = pull_request["url"] if pull_request is not None else ""
            if not isinstance(status, str) or not isinstance(url, str):
                raise ValueError(f"{workspace.log} has an invalid status or URL.")
        except (OSError, ValueError, KeyError, TypeError):
            print(f"{identity} log.json unreadable")
            continue
        print(f"{identity} {status} {url}".rstrip())
    return 0
