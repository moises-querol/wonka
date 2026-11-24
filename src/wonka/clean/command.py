"""Clean up the issue workspaces whose pull requests have finished."""

from __future__ import annotations

import argparse
import shutil
import sys

from wonka import sandbox
from wonka.apply.learn import learn_merged
from wonka.git import AppError, GitError, GitHub
from wonka.profiles import read_merged_profile
from wonka.settings import configured_images, github_account, workspace_root
from wonka.workspace.issue import IssueLog, IssueWorkspace
from wonka.workspace.log import FINISHED, Log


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


def _record_ending(
    workspace: IssueWorkspace, log: Log, number: int, github: GitHub
) -> bool:
    """Record how the issue's pull request ended; return whether it has.

    A merge is recorded with its merged profile, once its lessons are learned.
    A state lookup that fails is printed, so the other issues are still cleaned.
    """
    try:
        state = github.pull_request_state(log["repository"], number)
    except (AppError, GitError) as error:
        print(
            f"{workspace.root}: could not read the pull request: {error}",
            file=sys.stderr,
        )
        return False
    if state not in FINISHED:
        return False
    if state == "merged":
        profile = read_merged_profile(github, log["repository"], number, workspace.root)
        if profile is None:
            return False
        log["merged"] = profile
        if not learn_merged(workspace, IssueLog(workspace, log)):
            return False
    log["status"] = state
    workspace.write_log(log, touch=False)
    return True


def run(args: argparse.Namespace) -> int:
    """Delete the clones of idle issues whose pull request is merged or closed.

    The clones are the issue's own and those its plan read when the issue may
    change several repositories.

    The log, plan, and report stay, and the log records how the pull request
    ended, so a cleaned issue is not looked up again. With `--purge`, the
    issue's whole folder goes instead. A merged state is recorded with the
    pull request's merged profile, read from its files on GitHub; unfinished
    work that was merged is learned from first. A read or a lesson that fails
    is printed and keeps the clone for the next call.

    Last, every tag of a configured or shipped image found on this machine is
    pulled again, so floating tags get upstream fixes; a pull that fails is
    printed and the clean goes on.
    """
    sandbox.remove_leftover_containers()
    deleted = 0
    github: GitHub | None = None
    for workspace in IssueWorkspace.all(workspace_root()):
        found = _recorded_pull_request(workspace)
        if found is None:
            continue
        log, number = found
        cleaned = log.get("status") in FINISHED
        clones = [workspace.repository, workspace.candidates]
        targets = [workspace.root] if args.purge else clones
        if cleaned and not any(target.exists() for target in targets):
            continue
        try:
            with workspace.lock():
                if not cleaned:
                    github = github or GitHub(github_account())
                    if not _record_ending(workspace, log, number, github):
                        continue
                removed = [target for target in targets if target.exists()]
                for target in removed:
                    shutil.rmtree(target)
        except ValueError as error:
            print(f"{workspace.root} is in use: {error}")
            continue
        for target in removed or targets[:1]:
            print(target)
        deleted += 1
    if not deleted:
        print("Nothing to delete.")
    sandbox.refresh(configured_images())
    return 0
