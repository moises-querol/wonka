"""Clean up the issue workspaces whose pull requests have finished."""

from __future__ import annotations

import argparse
import shutil
import sys

from wonka.apply.learn import learn_merged
from wonka.git import GitHub
from wonka.profiles import merged_profile
from wonka.settings import github_account, workspace_root
from wonka.workspace import FINISHED, IssueLog, IssueWorkspace, Log


def _recorded_pull_request(workspace: IssueWorkspace) -> tuple[Log, int] | None:
    """Return the log and its pull request, or None when unsafe to clean."""
    try:
        log = workspace.read_log()
        if log is None:
            return None
        pull_request = log.get("pull_request")
        if pull_request is None:
            return None
        return log, pull_request["number"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def run(args: argparse.Namespace) -> int:
    """Delete the clones of idle issues whose pull request is merged or closed.

    The log, plan, and report stay, and the log records how the pull request
    ended, so a cleaned issue is not looked up again. With `--purge`, the
    issue's whole folder goes instead. A merged state is recorded with the
    pull request's merged profile, read from its files on GitHub; unfinished
    work that was merged is learned from first. A read or a lesson that fails
    is printed and keeps the clone for the next call.
    """
    deleted = 0
    github: GitHub | None = None
    for workspace in IssueWorkspace.all(workspace_root()):
        found = _recorded_pull_request(workspace)
        if found is None:
            continue
        log, number = found
        cleaned = log.get("status") in FINISHED
        if cleaned and not args.purge and not workspace.repository.exists():
            continue
        target = workspace.root if args.purge else workspace.repository
        try:
            with workspace.lock():
                if not cleaned:
                    if github is None:
                        github = GitHub(github_account())
                    state = github.pull_request_state(log["repository"], number)
                    if state not in FINISHED:
                        continue
                    if state == "merged":
                        try:
                            files = github.pull_request_files(log["repository"], number)
                        except Exception as error:  # a failed read must not delete
                            print(
                                f"{workspace.root}: could not read the merged "
                                f"pull request's files: "
                                f"{error or type(error).__name__}",
                                file=sys.stderr,
                            )
                            continue
                        log["merged"] = merged_profile(files)
                        if not learn_merged(workspace, IssueLog(workspace, log)):
                            continue
                    log["status"] = state
                    workspace.write_log(log, touch=False)
                if target.exists():
                    shutil.rmtree(target)
        except ValueError as error:
            print(f"{workspace.root} is in use: {error}")
            continue
        print(target)
        deleted += 1
    if not deleted:
        print("Nothing to delete.")
    return 0
