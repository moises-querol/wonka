"""The daily token budget shared by the issues changing one repository."""

from __future__ import annotations

import fcntl
import json
import os
from datetime import UTC, datetime
from pathlib import Path

from wonka.workspace.issue import IssueWorkspace, tokens


def _today() -> str:
    """The UTC day the shared daily spend is counted for."""
    return datetime.now(UTC).date().isoformat()


def spent_tokens(value: object) -> int:
    """The tokens a budget counts: every kind, since providers bill them all,
    cache reads included.
    """
    return tokens(value).total()


def _daily_total(path: Path) -> int:
    """The total a budget file holds for today; a day gone by counts nothing."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    if not isinstance(data, dict) or data.get("day") != _today():
        return 0
    total = data.get("tokens")
    return total if isinstance(total, int) and not isinstance(total, bool) else 0


def _write_daily_total(path: Path, total: int) -> None:
    """Replace a budget file in one step so readers never see a partial file."""
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps({"day": _today(), "tokens": total}, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def daily_tokens_spent(workspace: IssueWorkspace, slug: str) -> int:
    """Return the tokens issues changing `slug` spent today, in UTC."""
    return _daily_total(workspace.budget(slug))


def record_daily_tokens(workspace: IssueWorkspace, slug: str, delta: int) -> None:
    """Add `delta` tokens to today's total for issues changing `slug`.

    The read and the write hold a cross-process lock, so spends of concurrent
    `serve` workers all add up.
    """
    path = workspace.budget(slug)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path.with_suffix(".lock"), os.O_CREAT | os.O_WRONLY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        _write_daily_total(path, _daily_total(path) + delta)
    finally:
        os.close(descriptor)
