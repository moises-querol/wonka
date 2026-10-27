"""Inspect every issue workspace without contacting GitHub."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime

from wonka.settings import workspace_root
from wonka.workspace import FINISHED, IssueWorkspace

HEADER = ("ISSUE", "STATUS", "PR", "UPDATED", "INPUT", "OUTPUT")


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


def _tokens(value: object, kind: str) -> int:
    """The `kind` tokens, `input_tokens` or `output_tokens`, of every request."""
    if isinstance(value, list):
        return sum(_tokens(item, kind) for item in value)
    if not isinstance(value, dict):
        return 0
    if "input_tokens" in value:
        count = value.get(kind)
        return count if isinstance(count, int) else 0
    return sum(_tokens(item, kind) for item in value.values())


def _count(tokens: int) -> str:
    """A token count in a few characters, such as 950, 12.3K, or 11.7M."""
    for suffix, size in (("M", 1_000_000), ("K", 1_000)):
        if tokens >= size:
            return f"{tokens / size:.1f}{suffix}"
    return str(tokens)


def _row(workspace: IssueWorkspace, now: datetime) -> tuple[str | None, list[str]]:
    """One workspace's recorded status and its columns, never failing on a bad log."""
    issue = f"{workspace.slug}#{workspace.root.name}"
    try:
        log = workspace.read_log()
        if log is None:
            return None, [issue, "log.json missing", "", "", "", ""]
        status = log.get("status")
        pull_request = log.get("pull_request")
        url = pull_request["url"] if pull_request is not None else ""
        if not isinstance(status, str) or not isinstance(url, str):
            raise ValueError(f"{workspace.log} has an invalid status or URL.")
    except (OSError, ValueError, KeyError, TypeError):
        return None, [issue, "log.json unreadable", "", "", "", ""]
    updated = _ago(log.get("updated_at"), now)
    tokens = [_count(_tokens(log, kind)) for kind in ("input_tokens", "output_tokens")]
    return status, [issue, status, url, updated, *tokens]


def run(args: argparse.Namespace) -> int:
    """Print the locally recorded state of every issue workspace as a table.

    Issues whose pull request is recorded as merged or closed are left out
    unless `--all` asks for them.
    """
    now = datetime.now(UTC)
    rows: list[list[str]] = [list(HEADER)]
    for workspace in IssueWorkspace.all(workspace_root()):
        status, row = _row(workspace, now)
        if args.all or status not in FINISHED:
            rows.append(row)
    widths = [max(len(row[column]) for row in rows) for column in range(len(HEADER))]
    for row in rows:
        cells = zip(row, widths, strict=True)
        print("   ".join(cell.ljust(width) for cell, width in cells).rstrip())
    return 0
