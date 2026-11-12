"""The issue lock: a `flock` on the issue folder's lock file."""

from __future__ import annotations

import fcntl
import os
from pathlib import Path

LOCK_FILE = "run.lock"


def _is_running(process: int) -> bool:
    try:
        os.kill(process, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass  # It runs, as another user.
    return True


def _running_lock_owner(root: Path) -> int | None:
    """Return the process an issue's lock names, when that process still runs.

    A lock naming no process, an unreadable one, and a missing one name no
    process.
    """
    try:
        owner = (root / LOCK_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not owner.isdigit():
        return None
    process = int(owner)
    return process if _is_running(process) else None


def _take_flock(descriptor: int) -> bool:
    """Take the issue's `flock` on `descriptor`, or say another process holds it."""
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def _lock_refusal(root: Path) -> str:
    """How to say another process holds the issue at `root`.

    The holder is the one the kernel refused the lock to, which is not always
    the process the file names: it may not have written its pid yet, or may
    have left a stale one there.
    """
    owner = _running_lock_owner(root)
    if owner is None:
        return "Another wonka process is working on this issue."
    return f"Another wonka process ({owner}) is working on this issue."


def lock_held(root: Path) -> bool:
    """Whether a process holds the issue at `root` right now.

    It asks the kernel for the same `flock` that `lock` takes, so it says
    exactly when `lock` would refuse. A lock left behind by a process that
    died holds nothing, since the kernel released it; the pid the file records
    only names the holder in the refusal message.
    """
    try:
        descriptor = os.open(root / LOCK_FILE, os.O_RDONLY)
    except FileNotFoundError:
        return False
    try:
        return not _take_flock(descriptor)
    finally:
        os.close(descriptor)
