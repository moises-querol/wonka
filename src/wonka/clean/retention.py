"""What Wonka deletes of a finished issue, and when, as `[retention]` sets.

A finished issue's folder of clones goes `clone_days` after it finished, and
its log and plan `record_days` after its log was last updated; 0 deletes
either as the step that finishes the issue ends. Its history rows are written
before its log and plan go, so `wonka estimate` keeps them. Unfinished issues
are never expired, and every deletion happens while its caller holds the issue.
"""

from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from wonka.config import RetentionSettings
from wonka.estimate.history import finished_rows
from wonka.git import AppError, GitError, GitHub, GitHubHost, IssueReference
from wonka.sandbox.caches import CACHE_DIRECTORIES
from wonka.settings import retention
from wonka.store import Store
from wonka.workspace.issue import IssueLog, IssueWorkspace
from wonka.workspace.log import FINISHED, Log

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Expiry:
    """What of a finished issue is due for deletion: its folder, its records."""

    clone: bool
    records: bool

    def __bool__(self) -> bool:
        return self.clone or self.records


def now() -> datetime:
    """The time retention counts days to, which tests set."""
    return datetime.now(UTC)


def is_finished(log: Log) -> bool:
    """Whether the issue's pull request was merged or closed."""
    return log.get("status") in FINISHED


def _updated(log: Log) -> datetime | None:
    value = log.get("updated_at")
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _older(moment: datetime | None, days: int, now: datetime) -> bool:
    """Whether `days` have passed since `moment`; 0 days always have."""
    if days == 0:
        return True
    return moment is not None and moment <= now - timedelta(days=days)


def expiry(
    workspace: IssueWorkspace,
    log: Log,
    settings: RetentionSettings,
    now: datetime,
    *,
    purge: bool = False,
) -> Expiry:
    """What of the issue is due at `now`; nothing unless it is finished.

    `purge` makes everything of a finished issue due. Its folder goes with
    its records, since `clean` finds folders only through them.
    """
    if not is_finished(log):
        return Expiry(clone=False, records=False)
    if purge:
        return Expiry(clone=True, records=True)
    records = _older(_updated(log), settings.record_days, now)
    finished = workspace.store.finished_at(workspace.issue)
    clone = records or _older(finished, settings.clone_days, now)
    return Expiry(clone=clone, records=records)


def learn_merged(workspace: IssueWorkspace, log: IssueLog) -> bool:
    """Run `wonka.apply.learn.learn_merged`, importing it only now.

    It imports the model SDKs, which `wonka clean` loads only when a merged
    issue is left to learn from; see AGENTS.md.
    """
    from wonka.apply.learn import learn_merged as learn

    return learn(workspace, log)


def learned(workspace: IssueWorkspace, log: Log) -> bool:
    """Learn from a merged issue's unfinished work before its clone goes.

    Returns False when learning failed, so its clone and records stay for a
    later call; True for an issue with nothing (more) to learn.
    """
    return log.get("status") != "merged" or learn_merged(
        workspace, IssueLog(workspace, log)
    )


def expire(
    workspace: IssueWorkspace, log: Log, due: Expiry, github: GitHub
) -> list[Path]:
    """Delete what is due of an issue the caller holds; return the folders.

    The folder goes first, and the repository's shared caches once no issue
    folder of it is left. Raises `OSError` when a folder cannot be deleted,
    and keeps the records, so a later `clean` finds the folder again. The
    issue's history rows are written before its records go.
    """
    deleted: list[Path] = []
    if due.clone and workspace.root.exists():
        shutil.rmtree(workspace.root)
        deleted.append(workspace.root)
        deleted += drop_caches(
            workspace.root.parent,
            workspace.store,
            workspace.issue.host,
            own=workspace.issue,
        )
    if due.records:
        _record_history(workspace, log, github)
        workspace.store.forget(workspace.issue)
    return deleted


def _record_history(workspace: IssueWorkspace, log: Log, github: GitHub) -> None:
    """Write the issue's history rows from its log, which is about to go.

    A failure is logged only, and never keeps the records: retention must
    still delete them.
    """
    reference = workspace.issue
    try:
        rows = finished_rows(github, reference, log, workspace.store.plan(reference))
        workspace.store.add_history(rows)
    except (AppError, GitError, OSError, ValueError, KeyError, TypeError) as error:
        logger.warning(
            "retention: could not record the history of %s: %s", reference.url, error
        )


def drop_caches(
    folder: Path,
    store: Store,
    host: GitHubHost,
    own: IssueReference | None = None,
) -> list[Path]:
    """Delete the caches in a repository's folder once it holds nothing else.

    `folder` is `<workspace>/<owner>/<repository>`. The caches stay while an
    issue of the repository other than `own` is held, as its step may be
    about to clone and install. Returns the caches deleted.
    """
    caches = [folder / name for name in CACHE_DIRECTORIES if (folder / name).exists()]
    if not caches or any(child not in caches for child in folder.iterdir()):
        return []
    slug = f"{folder.parent.name}/{folder.name}"
    for _, number in store.issues(slug):
        reference = IssueReference.from_slug(slug, number, host)
        if reference != own and store.held(reference):
            return []
    for cache in caches:
        shutil.rmtree(cache)
    return caches


def finish(workspace: IssueWorkspace, github: GitHub) -> None:
    """Delete what `[retention]` keeps for no time, as a finishing step ends.

    The caller holds the issue, and does nothing with it after. Only an issue
    whose pull request was merged or closed is touched. A merged one's
    unfinished work is learned from first, and a lesson that fails keeps
    everything for a later call or `clean`; so does a folder that cannot be
    deleted, which is logged.
    """
    log = workspace.read_log()
    if log is None:
        return
    due = expiry(workspace, log, retention(), now())
    if not due:
        return
    if not learned(workspace, log):
        return
    try:
        deleted = expire(workspace, log, due, github)
    except OSError as error:
        logger.warning(
            "retention: could not delete %s, left to `wonka clean`: %s",
            workspace.root,
            error,
        )
        return
    for path in deleted:
        logger.info("retention: deleted %s", path)
    if due.records:
        logger.info("retention: forgot the log and plan of %s", workspace.issue.url)
