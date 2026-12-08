"""Inspect every issue workspace without contacting GitHub."""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from datetime import UTC, datetime

from wonka.settings import github_host, workspace_root
from wonka.status.summary import TOKEN_NAMES, summary
from wonka.workspace.issue import IssueWorkspace, tokens
from wonka.workspace.log import FINISHED, Log

HEADER = (
    "ISSUE",
    "STATUS",
    "PR",
    "UPDATED",
    "INPUT",
    "CACHE READ",
    "CACHE WRITE",
    "OUTPUT",
)
# What reading, checking, or summing up a log raises when it cannot be read.
_UNREADABLE = (OSError, ValueError, KeyError, TypeError, AttributeError)


def _ago(updated_at: object, now: datetime) -> str:
    """How long ago an ISO timestamp was, as `ollama ls` shows it; else empty."""
    try:
        seconds = (now - datetime.fromisoformat(str(updated_at))).total_seconds()
    except (TypeError, ValueError):
        return ""
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if seconds >= size:
            count = int(seconds // size)
            return f"{count} {unit}{'s' if count > 1 else ''} ago"
    return "just now"


def _count(tokens: int) -> str:
    """A token count in a few characters, such as 950, 12.3K, or 11.7M."""
    for suffix, size in (("M", 1_000_000), ("K", 1_000)):
        if tokens >= size:
            return f"{tokens / size:.1f}{suffix}"
    return str(tokens)


def _issue(workspace: IssueWorkspace) -> str:
    return f"{workspace.slug}#{workspace.issue.number}"


@dataclass(frozen=True)
class _Checked:
    """A log whose status and pull request URL were checked, the URL "" if none."""

    log: Log
    status: str
    url: str


def _checked_log(workspace: IssueWorkspace) -> _Checked | None:
    """The workspace's log, None when it has none; raises when it is unreadable."""
    log = workspace.read_log()
    if log is None:
        return None
    status = log.get("status")
    pull_request = log.get("pull_request")
    url = pull_request["url"] if pull_request is not None else ""
    if not isinstance(status, str) or not isinstance(url, str):
        raise ValueError(
            f"The log of {_issue(workspace)} has an invalid status or URL."
        )
    return _Checked(log, status, url)


def _row(workspace: IssueWorkspace, now: datetime) -> tuple[str | None, list[str]]:
    """One workspace's recorded status and its columns, never failing on a bad log."""
    issue = _issue(workspace)
    try:
        checked = _checked_log(workspace)
    except _UNREADABLE:
        return None, [issue, "log unreadable", *[""] * (len(HEADER) - 2)]
    if checked is None:
        return None, [issue, "log missing", *[""] * (len(HEADER) - 2)]
    updated = _ago(checked.log.get("updated_at"), now)
    totals = tokens(checked.log)
    cells = [_count(totals[kind]) for kind in TOKEN_NAMES]
    return checked.status, [issue, checked.status, checked.url, updated, *cells]


def _record(workspace: IssueWorkspace) -> tuple[str | None, dict[str, object]]:
    """One workspace's recorded status and JSON object, never failing on a bad log.

    A log that is missing or unreadable gives an object with only `issue` and
    an `error` saying why.
    """
    issue = _issue(workspace)
    try:
        checked = _checked_log(workspace)
        if checked is None:
            return None, {"issue": issue, "error": "log missing"}
        record: dict[str, object] = {
            "issue": issue,
            "status": checked.status,
            "pull_request": checked.url or None,
            "updated_at": checked.log.get("updated_at"),
            **summary(checked.log),
        }
    except _UNREADABLE as error:
        return None, {"issue": issue, "error": f"log unreadable: {error}"}
    return checked.status, record


def run(args: argparse.Namespace) -> int:
    """Print the recorded state of every issue in the store, as a table or JSON.

    Issues whose pull request is recorded as merged or closed are left out
    unless `--all` asks for them.
    """
    workspaces = IssueWorkspace.all(workspace_root(), github_host())
    if args.json:
        records = [_record(workspace) for workspace in workspaces]
        listed = [
            record for status, record in records if args.all or status not in FINISHED
        ]
        print(json.dumps(listed, indent=2))
        return 0
    now = datetime.now(UTC)
    rows: list[list[str]] = [list(HEADER)]
    for workspace in workspaces:
        status, row = _row(workspace, now)
        if args.all or status not in FINISHED:
            rows.append(row)
    widths = [max(len(row[column]) for row in rows) for column in range(len(HEADER))]
    for row in rows:
        cells = zip(row, widths, strict=True)
        print("   ".join(cell.ljust(width) for cell, width in cells).rstrip())
    return 0
