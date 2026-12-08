"""The history of finished issues: what each model spent, and how long each took.

A row is derived from the issue's log and its pull request on GitHub, so the
store can lose it and an estimate rebuilds it, as long as the log is kept.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator, Mapping, Sequence
from datetime import datetime
from typing import cast

from wonka.git import AppError, Comment, GitError, GitHub, IssueReference
from wonka.plan import sections
from wonka.store import HistoryRow, Outcome, Store
from wonka.workspace.issue import tokens
from wonka.workspace.log import Log

# The review states that ask the author for another round.
_ROUND_STATES = ("CHANGES_REQUESTED", "COMMENTED")
# The label of tokens an entry records with no model of its own or above it.
UNKNOWN_MODEL = "unknown"


def _usages(value: object, model: str) -> Iterator[tuple[str, object]]:
    """Each `usage` in the log with the model label of its entry or the
    nearest one around it."""
    if isinstance(value, list):
        for item in value:
            yield from _usages(item, model)
    elif isinstance(value, dict):
        entry = cast(Mapping[str, object], value)
        label = entry.get("model")
        model = label if isinstance(label, str) and label else model
        if "usage" in entry:
            yield model, entry["usage"]
        for key, item in entry.items():
            if key != "usage":
                yield from _usages(item, model)


def model_tokens(log: Log) -> dict[str, int]:
    """The tokens every model spent on the issue, by the label the log names it."""
    spent: dict[str, int] = {}
    for model, usage in _usages(log, UNKNOWN_MODEL):
        spent[model] = spent.get(model, 0) + tokens(usage).total()
    return {model: count for model, count in sorted(spent.items()) if count}


def _seconds(start: object, finish: object) -> int:
    """The seconds between two ISO 8601 times, or 0 when either is missing."""
    if not isinstance(start, str) or not isinstance(finish, str):
        return 0
    span = datetime.fromisoformat(finish) - datetime.fromisoformat(start)
    return max(int(span.total_seconds()), 0)


def working_time(log: Log) -> tuple[int, str | None]:
    """Wonka's own seconds on the issue, planning and runs, and when it began."""
    entries: list[Mapping[str, object]] = [
        *cast(list[Mapping[str, object]], log.get("planning", [])),
        *cast(list[Mapping[str, object]], log.get("runs", [])),
    ]
    starts = [entry["started_at"] for entry in entries if entry.get("started_at")]
    seconds = sum(
        _seconds(entry.get("started_at"), entry.get("finished_at")) for entry in entries
    )
    first = min(cast(list[str], starts), key=datetime.fromisoformat, default=None)
    return seconds, first


def planned_size(log: Log, plan: str | None) -> str | None:
    """The size the latest run's plan stated, or else the stored plan's."""
    for run in reversed(log.get("runs", [])):
        size = run.get("planned", {}).get("size")
        if size:
            return size
    return sections.category(plan).get("size") if plan else None


def toolchains(log: Log) -> tuple[str, ...]:
    """The toolchains the issue's last step ran, sorted, without repeats."""
    records = log.get("settings", {}).get("toolchains", [])
    return tuple(sorted({record["toolchain"] for record in records}))


def review_rounds(reviews: Sequence[Comment]) -> int:
    """The reviews that commented or asked for changes."""
    return sum(review.state in _ROUND_STATES for review in reviews)


def finished_rows(
    github: GitHub,
    reference: IssueReference,
    log: Log,
    plan: str | None,
    opened_at: str | None = None,
) -> list[HistoryRow]:
    """The issue's rows, one per model, or none while its pull request is open.

    `opened_at` is when the issue opened, read from GitHub when not given.
    """
    pull_request = log.get("pull_request")
    if pull_request is None:
        return []
    code_slug, number = log["repository"], pull_request["number"]
    times = github.pull_request_times(code_slug, number)
    if times.state == "open":
        return []
    opened_at = opened_at or github.issue_details(reference).created_at or None
    rounds = review_rounds(github.reviews(code_slug, number))
    seconds, started_at = working_time(log)
    measured = log.get("measured")
    return [
        HistoryRow(
            slug=reference.slug,
            number=reference.number,
            model=model,
            tokens=count,
            outcome=cast(Outcome, times.state),
            planned_size=planned_size(log, plan),
            measured_size=measured["size"] if measured else None,
            toolchains=toolchains(log),
            runs=len(log.get("runs", [])),
            working_seconds=seconds,
            review_rounds=rounds,
            pull_request=number,
            issue_opened_at=opened_at,
            started_at=started_at,
            pull_request_opened_at=times.opened_at,
            ended_at=times.ended_at,
        )
        for model, count in model_tokens(log).items()
    ]


def gather(github: GitHub, store: Store, slug: str) -> int:
    """Add the rows of the repository's finished issues that have none yet.

    The issues are those with a log in the store. Returns how many rows were
    added; an issue whose pull request cannot be read is printed and skipped.
    """
    owner = slug.split("/", 1)[0]
    known = {row.number for row in store.history(owner) if row.slug == slug}
    added = 0
    for issue_slug, number in store.issues():
        if issue_slug != slug or number in known:
            continue
        reference = IssueReference.from_slug(slug, number, github.host)
        log = cast(Log | None, store.log(reference))
        if log is None or "pull_request" not in log:
            continue
        try:
            rows = finished_rows(github, reference, log, store.plan(reference))
        except (AppError, GitError) as error:
            print(
                f"{slug}#{number}: could not read its history: {error}",
                file=sys.stderr,
            )
            continue
        store.add_history(rows)
        added += len(rows)
    return added
