"""One issue's log summed up as exact numbers, for `wonka status --json`."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from datetime import datetime

from wonka.workspace.audit import last_review
from wonka.workspace.issue import tokens
from wonka.workspace.log import Log

# The JSON names of the token kinds `tokens` counts, in the table's order.
TOKEN_NAMES = {
    "input": "input",
    "cache_read": "cache_read",
    "cache_creation": "cache_write",
    "output": "output",
}


def _mappings(value: object) -> Iterator[dict[str, object]]:
    """Every JSON object in `value`, itself included, at any depth."""
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from _mappings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _mappings(item)


def _seconds(entry: Mapping[str, object]) -> int:
    """How long a timed entry took, or 0 while it has no start or finish."""
    started_at, finished_at = entry.get("started_at"), entry.get("finished_at")
    if not isinstance(started_at, str) or not isinstance(finished_at, str):
        return 0
    started = datetime.fromisoformat(started_at)
    finished = datetime.fromisoformat(finished_at)
    return round((finished - started).total_seconds())


def _criteria(log: Log) -> dict[str, int] | None:
    """How many criteria the latest review found met, of how many; else None."""
    for run in reversed(log.get("runs", [])):
        review = last_review(run)
        if review is not None:
            met = sum(1 for verdict in review["criteria"] if verdict["met"])
            return {"met": met, "total": len(review["criteria"])}
    return None


def summary(log: Log) -> dict[str, object]:
    """The exact totals and counts `wonka status --json` prints for one log.

    `seconds` adds up the plan calls and runs that finished. `steps` counts the
    model requests of every agent, and `profiles` names each settings profile
    any call ran with.
    """
    runs = log.get("runs", [])
    totals = tokens(log)
    mappings = list(_mappings(log))
    timed: list[Mapping[str, object]] = [*log.get("planning", []), *runs]
    profiles = {
        settings["profile"]
        for mapping in mappings
        if isinstance(settings := mapping.get("settings"), dict)
        and isinstance(settings.get("profile"), str)
    }
    return {
        "tokens": {name: totals[kind] for kind, name in TOKEN_NAMES.items()},
        "seconds": sum(_seconds(entry) for entry in timed),
        "runs": len(runs),
        "rounds": sum(len(run["rounds"]) for run in runs),
        "steps": sum(
            len(requests)
            for mapping in mappings
            if isinstance(requests := mapping.get("requests"), list)
        ),
        "criteria": _criteria(log),
        "profiles": sorted(profiles),
    }
