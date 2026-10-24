"""Remove inactive issue workspaces whose pull requests have finished."""

from __future__ import annotations

import argparse
import shutil

from wonka.git import GitHub
from wonka.settings import github_account, workspace_root
from wonka.workspace import IssueWorkspace


def run(args: argparse.Namespace) -> int:
    """Delete only idle workspaces with a merged or closed pull request."""
    deleted = 0
    github: GitHub | None = None
    for workspace in IssueWorkspace.all(workspace_root()):
        try:
            log = workspace.read_log()
            if log is None:
                continue
            pull_request = log["pull_request"]
            number = pull_request["number"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        try:
            with workspace.lock():
                if github is None:
                    github = GitHub(github_account())
                slug = (
                    f"{workspace.root.parent.parent.name}/{workspace.root.parent.name}"
                )
                state = github.pull_request_state(slug, number)
                if state not in ("merged", "closed"):
                    continue
                shutil.rmtree(workspace.root)
        except ValueError as error:
            print(f"{workspace.root} is in use: {error}")
            continue
        print(workspace.root)
        deleted += 1
    if not deleted:
        print("Nothing to delete.")
    return 0
