"""Hold an issue with a `flock` on its lock file, which a dead holder releases.

The schema has two lock files of its own beside the issues'. Each holder of an
issue keeps `schema.lock` shared while it holds the issue, and an upgrade takes
it exclusively, so it waits for the steps under way and none starts during it.
`upgrade.lock` announces the upgrade: a new holder briefly takes it shared
before `schema.lock`, so it waits behind an upgrade that is waiting instead of
starving it.
"""

from __future__ import annotations

import fcntl
import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from wonka.store.store import IssueHeldError

SCHEMA_LOCK = "schema.lock"
UPGRADE_LOCK = "upgrade.lock"
logger = logging.getLogger(__name__)


def _is_running(process: int) -> bool:
    try:
        os.kill(process, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass  # It runs, as another user.
    return True


def _running_owner(path: Path) -> int | None:
    """The process a lock file names, when that process still runs.

    A file naming no process, an unreadable one, and a missing one name none.
    """
    try:
        owner = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not owner.isdigit():
        return None
    process = int(owner)
    return process if _is_running(process) else None


def _take(descriptor: int) -> bool:
    """Take the `flock` on `descriptor`, or say another process holds it."""
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def _refusal(path: Path) -> str:
    """How to say another process holds the lock at `path`.

    The holder is the one the kernel refused the lock to, which is not always
    the process the file names: it may not have written its pid yet, or may
    have left a stale one there.
    """
    owner = _running_owner(path)
    if owner is None:
        return "Another wonka process is working on this issue."
    return f"Another wonka process ({owner}) is working on this issue."


@contextmanager
def holding(path: Path) -> Iterator[None]:
    """Hold the lock at `path`; raise `IssueHeldError` when another process does.

    The kernel takes the `flock` at once, before any pid is written, and
    releases it when the holder dies, even by `SIGKILL`. The file records the
    holder's pid for the refusal message only, and stays when released, so
    a process that opened it meanwhile never locks a file no one else sees.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_CREAT | os.O_WRONLY)
    if not _take(descriptor):
        os.close(descriptor)
        raise IssueHeldError(_refusal(path)) from None
    try:
        os.ftruncate(descriptor, 0)
        os.write(descriptor, str(os.getpid()).encode())
        yield
    finally:
        os.ftruncate(descriptor, 0)
        os.close(descriptor)


def is_held(path: Path) -> bool:
    """Whether a process holds the lock at `path`, asking the kernel for it."""
    try:
        descriptor = os.open(path, os.O_RDONLY)
    except FileNotFoundError:
        return False
    try:
        return not _take(descriptor)
    finally:
        os.close(descriptor)


def held_locks(locks: Path) -> list[tuple[str, str, int]]:
    """The owner, repository, and number of each issue lock in `locks` that a
    process holds; a lock file stays once released, so each is asked."""
    return [
        (path.parent.parent.name, path.parent.name, int(path.stem))
        for path in sorted(locks.glob("*/*/*.lock"))
        if path.stem.isdigit() and is_held(path)
    ]


@contextmanager
def _locked(path: Path, *, exclusive: bool) -> Iterator[None]:
    """Hold the `flock` on `path`, waiting for it, shared or exclusive."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR)
    try:
        mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        try:
            fcntl.flock(descriptor, mode | fcntl.LOCK_NB)
        except BlockingIOError:
            logger.info("store: waiting for %s", path)
            fcntl.flock(descriptor, mode)
        yield
    finally:
        os.close(descriptor)


@contextmanager
def schema_shared(locks: Path) -> Iterator[None]:
    """Keep the schema as it is while the block runs, as every hold does.

    Waits while an upgrade is announced or under way.
    """
    with _locked(locks / UPGRADE_LOCK, exclusive=False):
        pass
    with _locked(locks / SCHEMA_LOCK, exclusive=False):
        yield


@contextmanager
def upgrade_announced(locks: Path) -> Iterator[None]:
    """Announce an upgrade, so no new hold starts until the block ends.

    It waits only for another upgrade under way, never for running steps.
    """
    with _locked(locks / UPGRADE_LOCK, exclusive=True):
        yield


@contextmanager
def steps_finished(locks: Path) -> Iterator[None]:
    """Wait until no process holds an issue, and keep it so while the block runs.

    A process must not call it while it holds an issue itself: its own shared
    lock would make it wait for ever.
    """
    with _locked(locks / SCHEMA_LOCK, exclusive=True):
        yield


@contextmanager
def schema_exclusive(locks: Path) -> Iterator[None]:
    """Announce an upgrade, then wait until no process holds an issue."""
    with upgrade_announced(locks), steps_finished(locks):
        yield
