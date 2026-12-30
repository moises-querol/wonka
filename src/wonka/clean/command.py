"""Delete what finished issues leave, as `[retention]` says, and refresh images."""

from __future__ import annotations

import argparse
import logging
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

from wonka import sandbox
from wonka.apply.ending import record_ending
from wonka.clean import retention as policy
from wonka.clean.retention import (
    drop_caches,
    expire,
    expiry,
    is_finished,
    learned,
    may_expire,
)
from wonka.config import RetentionSettings
from wonka.git import (
    AppError,
    Check,
    Comment,
    GitError,
    GitHub,
    IssueReference,
    PullRequest,
)
from wonka.output import about, is_stamped, print_at, print_warning
from wonka.settings import (
    configured_images,
    database_path,
    github_account,
    github_host,
    retention,
    workspace_root,
    workspace_store,
)
from wonka.store import Checks, IssueHeldError, Mergeable, Review, Store
from wonka.workspace.issue import IssueLog, IssueWorkspace
from wonka.workspace.log import FINISHED, Log

logger = logging.getLogger(__name__)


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
    """Record how the issue's pull request ended, as `record_ending` says;
    return whether it has.

    An open one's condition is learned anew instead. A state lookup that fails
    is printed, so the other issues are still cleaned.
    """
    try:
        ending = record_ending(
            github, workspace, IssueLog(workspace, log, progress=False)
        )
    except (AppError, GitError) as error:
        print_warning(f"Could not read the pull request: {error}", workspace.root)
        return False
    if ending == "open":
        _learn_condition(workspace, log["repository"], number, github)
    return ending in FINISHED


def _learn_condition(
    workspace: IssueWorkspace, slug: str, number: int, github: GitHub
) -> None:
    """Learn an open pull request's checks, review, and mergeability anew.

    What GitHub answers is the whole of it, so it replaces what serve learned
    from deliveries. A lookup that fails is printed, and the clean goes on.
    """
    try:
        pull_request = github.read_pull_request(slug, number)
        checks = github.checks(slug, pull_request.head_commit)
        reviews = github.reviews(slug, number)
    except (AppError, GitError) as error:
        print_warning(
            f"Could not read the pull request's condition: {error}", workspace.root
        )
        return
    at = datetime.now(UTC).isoformat(timespec="seconds")
    workspace.store.learn_pull_request(
        workspace.issue,
        number,
        lambda condition: condition.learned(
            at, _checks(checks), _review(reviews), _mergeable(pull_request)
        ),
    )


def _checks(checks: Sequence[Check]) -> Checks | None:
    """Failing when one failed, else pending while one runs; None with none."""
    if any(check.failed for check in checks):
        return "failing"
    if any(check.pending for check in checks):
        return "pending"
    return "passing" if checks else None


def _review(reviews: Sequence[Comment]) -> Review:
    """The verdict of each reviewer's latest approval, change request, or
    dismissal; a change request outweighs an approval."""
    latest = {
        review.author: review.state
        for review in reviews
        if review.state in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED")
    }
    if "CHANGES_REQUESTED" in latest.values():
        return "changes_requested"
    return "approved" if "APPROVED" in latest.values() else "none"


def _mergeable(pull_request: PullRequest) -> Mergeable:
    if pull_request.mergeable is None:
        return "unknown"
    return "clean" if pull_request.mergeable else "conflict"


def run(args: argparse.Namespace) -> int:
    """Keep when the clean-up starts, then clean up, as `clean` says.

    The time is kept first, so a clean-up that fails counts as the day's.
    """
    workspace_store().record_clean(policy.now())
    clean(purge=args.purge)
    return 0


def clean(purge: bool) -> None:
    """Delete what finished issues leave once `[retention]` says, and refresh.

    An issue whose recorded pull request ended is recorded as finished first:
    a merge with its merged profile, read from its files on GitHub, once its
    unfinished work is learned from. A read or a lesson that fails is printed
    and keeps everything for the next call. Then each finished issue's folder
    and records go when due, as `retention` says; `purge` makes them due
    now. Unfinished issues, and issues another process holds, are skipped.

    Then the store forgets lessons, as `_forget_lessons` says, and the copies
    of the database older than `record_days`, or all with `purge`. A
    repository's folder keeps no cache of a current version, as each issue's
    caches go with its own folder, but one a pre-change version wrote there is
    swept once no issue folder of it is left. The store refreshes what keeps
    its lookups fast, and a failure there is logged only. Last, every tag of a
    configured or shipped image found on this machine is pulled again, so
    floating tags get upstream fixes; a pull that fails is printed and the
    clean goes on.
    """
    sandbox.remove_leftover_containers()
    settings = retention()
    now = policy.now()
    deleted = 0
    github: GitHub | None = None
    for workspace in cleanable(settings, now, purge=purge):
        with about(workspace.issue):
            try:
                with workspace.store.hold(workspace.issue):
                    # Read again under the hold: another process may have
                    # reopened it.
                    found = _recorded_pull_request(workspace)
                    if found is None:
                        continue
                    log, number = found
                    if not is_finished(log):
                        github = github or GitHub(github_account())
                        if not _record_ending(workspace, log, number, github):
                            continue
                    due = expiry(workspace, log, settings, now, purge=purge)
                    if not learned(workspace, log):
                        continue
                    removed = expire(workspace, due, log)
            except IssueHeldError as error:
                print(f"{workspace.root} is in use: {error}")
                continue
            except OSError as error:
                print_at(logging.ERROR, f"Could not delete: {error}", workspace.root)
                continue
            except ValueError as error:
                # One issue that cannot be cleaned does not stop the others.
                print_at(logging.ERROR, str(error), workspace.root)
                continue
            for path in removed:
                _print_deleted("folder", path)
            if due.records:
                print(f"Forgot the log and plan of {workspace.issue.url}")
            if removed or due.records:
                deleted += 1
    store = workspace_store()
    deleted += _forget_lessons(store, settings, now)
    before = None if purge else now - timedelta(days=settings.record_days)
    for backup in store.forget_backups(before):
        _print_deleted("database copy", backup)
        deleted += 1
    for folder in sorted(workspace_root().glob("*/*")):
        if folder.is_dir():
            with about(f"{folder.parent.name}/{folder.name}"):
                for cache in drop_caches(folder, store, github_host()):
                    _print_deleted("folder", cache)
                    deleted += 1
    if not deleted:
        print("Nothing to delete.")
    try:
        store.optimize()
    except (OSError, ValueError) as error:
        logger.warning("Could not optimize the store: %s", error)
    sandbox.refresh(configured_images())


def cleanable(
    settings: RetentionSettings, now: datetime, *, purge: bool
) -> Iterator[IssueWorkspace]:
    """Yield each issue `clean` holds: an unfinished one with a recorded pull
    request, or a finished one with something due at `now`.

    Only the logs of unfinished issues and of those `may_expire` chooses are
    read, or of every finished one with `purge`. A finished issue with
    nothing due is not held, so it never shows in use.
    """
    base, host = workspace_root(), github_host()
    store = workspace_store()
    chosen = (
        store.issues()
        if purge
        else sorted(
            {*store.unfinished(), *may_expire(store, base, host, settings, now)}
        )
    )
    for slug, number in chosen:
        workspace = IssueWorkspace.for_issue(
            base, database_path(), IssueReference.from_slug(slug, number, host)
        )
        with about(workspace.issue):
            found = _recorded_pull_request(workspace)
            if found is None:
                continue
            log, _ = found
            due = expiry(workspace, log, settings, now, purge=purge)
            if is_finished(log) and not (
                due.records or (due.clone and workspace.root.exists())
            ):
                continue
        yield workspace


def _print_deleted(kind: str, path: Path | str) -> None:
    """Print what was deleted: a path, which a log's line says more about."""
    print(f"Deleted {kind} {path}" if is_stamped() else path)


def _forget_lessons(store: Store, settings: RetentionSettings, now: datetime) -> int:
    """Forget every lesson when `lessons` is false, or else the archived ones
    older than `record_days`; return how many repositories or lessons went."""
    if not settings.lessons:
        forgotten = 0
        for slug in store.lesson_repositories():
            count = store.forget_lessons(slug)
            with about(slug):
                print(f"Forgot the {count} lesson(s) of {slug}")
            forgotten += 1
        return forgotten
    count = store.forget_archived_lessons(now - timedelta(days=settings.record_days))
    if count:
        print(f"Forgot {count} archived lesson(s)")
    return count
