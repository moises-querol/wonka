"""The history of a repository's finished issues as JSON, for `status --history`.

The history outlives each issue's log, so an issue whose log `clean` already
deleted is still listed. It is what a person or an agent estimates the next
issues from: each issue's size, toolchains, tokens per model, Wonka's own
seconds, the seconds from Wonka's start to the end, and how it ended.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from itertools import groupby

from wonka.apply.history import span_seconds
from wonka.git import RepositoryReference
from wonka.settings import github_host, serve_workers, workspace_store
from wonka.store import HistoryRow


def _issue(rows: Sequence[HistoryRow]) -> dict[str, object]:
    """One finished issue from its rows, one per model, which share the rest."""
    first = rows[0]
    by_model = {row.model: row.tokens for row in rows}
    return {
        "number": first.number,
        "outcome": first.outcome,
        "size": first.planned_size,
        "measured_size": first.measured_size,
        "kind": list(first.toolchains),
        "tokens": {"total": sum(by_model.values()), "by_model": by_model},
        "seconds": {
            "working": first.working_seconds,
            "elapsed": span_seconds(first.started_at, first.ended_at)
            if first.started_at and first.ended_at
            else None,
        },
        "runs": first.runs,
        "review_rounds": first.review_rounds,
        "pull_request": first.pull_request,
        "issue_opened_at": first.issue_opened_at,
        "started_at": first.started_at,
        "pull_request_opened_at": first.pull_request_opened_at,
        "ended_at": first.ended_at,
    }


def history(slug: str, rows: Sequence[HistoryRow], workers: int) -> dict[str, object]:
    """The JSON object of a repository's history: rows are by number, then model."""
    return {
        "repository": slug,
        "workers": workers,
        "issues": [
            _issue(list(group))
            for _, group in groupby(rows, key=lambda row: row.number)
        ],
    }


def print_history(repository: str) -> int:
    """Print the history of `repository`'s finished issues; asking creates no
    store."""
    slug = RepositoryReference.read(repository, github_host()).slug
    store = workspace_store()
    rows = store.history(slug) if store.exists() else []
    print(json.dumps(history(slug, rows, serve_workers()), indent=2))
    return 0
