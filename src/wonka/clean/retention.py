"""What Wonka deletes of a finished issue, and when, as `[retention]` sets.

A finished issue's folder of clones goes `clone_days` after it finished, and
its log and plan `record_days` after its log was last updated; 0 deletes
either as the step that finishes the issue ends. Unfinished issues are never
expired, and every deletion happens while its caller holds the issue.
"""

from __future__ import annotations

import logging
import os
import shutil
import stat
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from wonka.config import RetentionSettings
from wonka.git import GitHubHost, IssueReference
from wonka.sandbox.caches import CACHE_DIRECTORIES, repository_folder
from wonka.settings import retention
from wonka.store import Store
from wonka.workspace.issue import IssueLog, IssueWorkspace
from wonka.workspace.log import FINISHED, Log

logger = logging.getLogger(__name__)
# Each issue's folder in the workspace: `<owner>/<repository>/<number>`.
_ISSUE_FOLDERS = "*/*/*"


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


def may_expire(
    store: Store,
    base: Path,
    host: GitHubHost,
    settings: RetentionSettings,
    now: datetime,
) -> set[tuple[str, int]]:
    """The `(slug, number)` of the finished issues `expiry` may find something
    due of at `now`, chosen without reading a log.

    They are those last updated `record_days` ago or more, and those whose
    folder in the workspace at `base` is still there `clone_days` after they
    finished. Only the issues with a folder are looked at one by one, and
    they are few, as finishing deletes most folders.
    """
    records = (
        None
        if settings.record_days == 0
        else now - timedelta(days=settings.record_days)
    )
    chosen = set(store.finished(records))
    for folder in base.glob(_ISSUE_FOLDERS):
        if not folder.name.isdecimal() or not folder.is_dir():
            continue
        slug = f"{folder.parent.parent.name}/{folder.parent.name}"
        issue = IssueReference.from_slug(slug, int(folder.name), host)
        finished = store.finished_at(issue)
        if finished is not None and _older(finished, settings.clone_days, now):
            chosen.add((slug, issue.number))
    return chosen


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


def _remove_tree(path: Path) -> None:
    """Delete a folder, including read-only folders, without following links.

    Go and a hostile install leave read-only folders behind, which `rmtree`
    cannot empty until the owner can write to and search them. What still
    resists goes on its own, so one such file never stops the rest going, and a
    folder that stays is kept for a later `clean`.
    """
    if path.is_symlink():
        path.unlink()
        return
    _make_folders_writable(path)
    shutil.rmtree(path, onerror=_ignore_failure)
    if os.path.lexists(path):
        raise OSError(f"{path} holds files nothing could delete; a later clean tries")


def _ignore_failure(
    _function: Callable[..., object], path: str, _error: object
) -> None:
    """Ignore a file `rmtree` cannot delete, and say so; a later `clean` retries."""
    logger.warning("Could not delete %s, and left it to a later `wonka clean`", path)


def _make_folders_writable(folder: Path) -> None:
    """Give the owner read, write, and search on `folder` and real folders below."""
    mode = folder.stat(follow_symlinks=False).st_mode
    if (mode & stat.S_IRWXU) != stat.S_IRWXU:
        folder.chmod(mode | stat.S_IRWXU)
    with os.scandir(folder) as entries:
        for entry in entries:
            if entry.is_dir(follow_symlinks=False):
                _make_folders_writable(Path(entry.path))


def expire(workspace: IssueWorkspace, due: Expiry, log: Log) -> list[Path]:
    """Delete what is due of an issue the caller holds; return the folders.

    The folder goes first, and with it the issue's own caches, which sit in it.
    Then the shared caches left in a repository's folder by the previous layout
    go, once no issue folder of it is left. Raises `OSError` when a folder
    cannot be deleted, and keeps the records, so a later `clean` finds the
    folder again.
    """
    deleted: list[Path] = []
    if due.clone and workspace.root.exists():
        _remove_tree(workspace.root)
        deleted.append(workspace.root)
        for folder in dict.fromkeys(
            (workspace.root.parent, repository_folder(log["repository"]))
        ):
            deleted += drop_caches(
                folder, workspace.store, workspace.issue.host, own=workspace.issue
            )
    if due.records:
        workspace.store.forget(workspace.issue)
    return deleted


def drop_caches(
    folder: Path,
    store: Store,
    host: GitHubHost,
    own: IssueReference | None = None,
) -> list[Path]:
    """Delete the shared caches the previous layout left in a repository's folder.

    `folder` is `<workspace>/<owner>/<repository>`. A current version keeps
    every cache in its issue's folder instead, so these stay only where a
    pre-change version wrote them, and go once that folder holds nothing else.
    They wait while an unfinished issue other than `own` that runs the
    repository's code is held, whichever repository the issue is of, as its
    step may be about to clone and install; a finished one has no step left to
    run. Returns the caches deleted.
    """
    caches = [folder / name for name in CACHE_DIRECTORIES if (folder / name).exists()]
    if not caches or any(child not in caches for child in folder.iterdir()):
        return []
    slug = f"{folder.parent.name}/{folder.name}"
    for issue_slug, number in store.unfinished():
        reference = IssueReference.from_slug(issue_slug, number, host)
        if reference != own and store.held(reference) and _runs(store, reference, slug):
            return []
    for cache in caches:
        _remove_tree(cache)
    return caches


def _runs(store: Store, issue: IssueReference, slug: str) -> bool:
    """Whether an issue runs the code of repository `slug`, its own or another's."""
    if issue.slug == slug:
        return True
    log = store.log(issue)
    return log is not None and log.get("repository") == slug


def finish(workspace: IssueWorkspace) -> None:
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
        deleted = expire(workspace, due, log)
    except OSError as error:
        logger.warning(
            "Could not delete folder %s and left it to `wonka clean`: %s",
            workspace.root,
            error,
        )
        return
    for path in deleted:
        logger.info("Deleted folder %s", path)
    if due.records:
        logger.info("Deleted the log and plan of issue %s", workspace.issue.url)
