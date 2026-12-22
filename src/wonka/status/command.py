"""Inspect every issue workspace without contacting GitHub."""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from datetime import UTC, datetime

from wonka.settings import database_path, github_host, workspace_root, workspace_store
from wonka.status.history import print_history
from wonka.status.stored import print_lessons, print_log
from wonka.status.summary import TOKEN_NAMES, summary
from wonka.table import aligned, count
from wonka.workspace.issue import IssueWorkspace, tokens
from wonka.workspace.log import FINISHED, UNREADABLE, Log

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


def _ago(updated_at: object, now: datetime) -> str:
    """How long ago an ISO timestamp was, as `ollama ls` shows it; else empty."""
    try:
        seconds = (now - datetime.fromisoformat(str(updated_at))).total_seconds()
    except (TypeError, ValueError):
        return ""
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if seconds >= size:
            units = int(seconds // size)
            return f"{units} {unit}{'s' if units > 1 else ''} ago"
    return "just now"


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
    except UNREADABLE:
        return None, [issue, "log unreadable", *[""] * (len(HEADER) - 2)]
    if checked is None:
        return None, [issue, "log missing", *[""] * (len(HEADER) - 2)]
    updated = _ago(checked.log.get("updated_at"), now)
    totals = tokens(checked.log)
    cells = [count(totals[kind]) for kind in TOKEN_NAMES]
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
    except UNREADABLE as error:
        return None, {"issue": issue, "error": f"log unreadable: {error}"}
    return checked.status, record


def _last_pass() -> str | None:
    """When the last `work` pass finished; asking creates no store."""
    store = workspace_store()
    return store.last_pass() if store.exists() else None


def run(args: argparse.Namespace) -> int:
    """Print an issue's log, a repository's lessons or its history, if named,
    or else the issues, as `_list` says."""
    if args.issue:
        return print_log(args.issue)
    if args.lessons:
        if args.json:
            raise ValueError("--lessons prints text: leave out --json.")
        return print_lessons(args.lessons)
    if args.history:
        return print_history(args.history)
    return _list(args)


def _list(args: argparse.Namespace) -> int:
    """Print the recorded state of every issue in the store, as a table or JSON.

    Both also say when the last `work` pass finished, since its log is silent
    while nothing changes.

    Issues whose pull request is recorded as merged or closed are left out
    unless `--all` asks for them, and so are their logs, which go unread.
    """
    listed = IssueWorkspace.all if args.all else IssueWorkspace.unfinished
    workspaces = listed(workspace_root(), database_path(), github_host())
    if args.json:
        records = [_record(workspace) for workspace in workspaces]
        listed = [
            record for status, record in records if args.all or status not in FINISHED
        ]
        print(json.dumps({"last_pass": _last_pass(), "issues": listed}, indent=2))
        return 0
    now = datetime.now(UTC)
    rows: list[list[str]] = [list(HEADER)]
    for workspace in workspaces:
        status, row = _row(workspace, now)
        if args.all or status not in FINISHED:
            rows.append(row)
    print("\n".join(aligned(rows)))
    last_pass = _last_pass()
    finished = _ago(last_pass, now) if last_pass else "never"
    print(f"\nLast `wonka work` pass finished: {finished}")
    return 0
