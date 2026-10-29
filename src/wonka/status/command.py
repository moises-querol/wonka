"""Inspect every issue workspace without contacting GitHub."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import UTC, datetime

from wonka.settings import workspace_root
from wonka.workspace import FINISHED, IssueWorkspace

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
TOKEN_KINDS = ("input", "cache_read", "cache_creation", "output")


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


def _number(mapping: dict[str, object], key: str) -> int:
    """The integer under `key`, or 0 when it is missing or not a number."""
    value = mapping.get(key)
    return value if isinstance(value, int) else 0


def _tokens(value: object) -> Counter[str]:
    """The tokens of every request, by kind: uncached input, cache reads and
    writes, and output.

    LangChain counts cache reads and writes in `input_tokens`, so they are
    taken out of it.
    """
    if isinstance(value, list):
        return sum((_tokens(item) for item in value), Counter())
    if not isinstance(value, dict):
        return Counter()
    if "input_tokens" not in value:
        return sum((_tokens(item) for item in value.values()), Counter())
    details = value.get("input_token_details")
    details = details if isinstance(details, dict) else {}
    cache_read = _number(details, "cache_read")
    cache_creation = _number(details, "cache_creation")
    uncached = _number(value, "input_tokens") - cache_read - cache_creation
    return Counter(
        input=max(uncached, 0),
        cache_read=cache_read,
        cache_creation=cache_creation,
        output=_number(value, "output_tokens"),
    )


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
            return None, [issue, "log.json missing", *[""] * (len(HEADER) - 2)]
        status = log.get("status")
        pull_request = log.get("pull_request")
        url = pull_request["url"] if pull_request is not None else ""
        if not isinstance(status, str) or not isinstance(url, str):
            raise ValueError(f"{workspace.log} has an invalid status or URL.")
    except (OSError, ValueError, KeyError, TypeError):
        return None, [issue, "log.json unreadable", *[""] * (len(HEADER) - 2)]
    updated = _ago(log.get("updated_at"), now)
    totals = _tokens(log)
    tokens = [_count(totals[kind]) for kind in TOKEN_KINDS]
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
