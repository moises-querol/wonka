"""What an issue's model calls used, hour by hour, worked out from its log."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from datetime import UTC, datetime

from wonka.store import UsageRow
from wonka.workspace.issue import IssueWorkspace, tokens
from wonka.workspace.log import Log

# The role whose model wrote an entry, by the log's name for the list it is in;
# any other name is the role itself, and a model call names its purpose.
_ROLES = {"planning": "plan", "rounds": "implement"}


def _entries(
    value: object, name: str, started: str | None
) -> Iterator[tuple[str, str, dict[str, object]]]:
    """Every entry with token usage in the log, with its role and start."""
    if isinstance(value, list):
        for item in value:
            yield from _entries(item, name, started)
    if not isinstance(value, dict):
        return
    started = value.get("started_at") or started
    if isinstance(value.get("usage"), dict) and value.get("model") and started:
        yield str(value.get("purpose") or _ROLES.get(name, name)), started, value
    for key, item in value.items():
        yield from _entries(item, key, started)


def _hour(moment: str) -> str:
    return datetime.fromisoformat(moment).astimezone(UTC).strftime("%Y-%m-%dT%H")


def _reasoning(usage: object) -> int:
    if not isinstance(usage, dict):
        return 0
    if "output_token_details" in usage:
        return int(usage["output_token_details"].get("reasoning") or 0)
    return sum(_reasoning(item) for item in usage.values())


def _totals(usage: object) -> Counter[str]:
    """An entry's tokens by a row's kinds, its input without the cached part."""
    found = tokens(usage)
    return Counter(
        input=found["input"],
        output=found["output"],
        reasoning=_reasoning(usage),
        cache_read=found["cache_read"],
        cache_write=found["cache_creation"],
    )


def _request(record: dict[str, object]) -> Counter[str]:
    """One logged request as counts, its input without the cached part."""
    counts = Counter(
        {
            kind: int(str(record.get(kind) or 0))
            for kind in ("input", "output", "reasoning", "cache_read", "cache_write")
        }
    )
    cached = counts["cache_read"] + counts["cache_write"]
    counts["input"] = max(counts["input"] - cached, 0)
    counts["failed" if "failed" in record else "requests"] += 1
    return counts


def _seconds(entry: dict[str, object]) -> float:
    """How long a model call outside the agents took."""
    started, finished = entry.get("started_at"), entry.get("finished_at")
    if not started or not finished:
        return 0
    ended = datetime.fromisoformat(str(finished))
    took = (ended - datetime.fromisoformat(str(started))).total_seconds()
    # The host's clock may have been set back in between.
    return max(took, 0)


def _by_hour(
    entry: dict[str, object], started: str
) -> Iterator[tuple[str, Counter[str], float]]:
    """An entry's counts and seconds, in the hours its requests ended.

    What its total holds beyond its requests, and requests logged before they
    had a time, count in the hour the entry started.
    """
    total = _totals(entry["usage"])
    requests = entry.get("requests")
    if not isinstance(requests, list) or not requests:
        if total.total():
            total["requests"] = 1
            yield _hour(started), total, _seconds(entry)
        return
    for record in requests:
        counts = _request(record)
        total.subtract({kind: counts[kind] for kind in total})
        yield _hour(record.get("at") or started), counts, record.get("seconds") or 0
    yield _hour(started), +total, 0


def usage_rows(log: Log) -> list[UsageRow]:
    """The log's usage, one row per hour, role, model, and effort."""
    counts: dict[tuple[str, str, str, str], Counter[str]] = {}
    seconds: dict[tuple[str, str, str, str], float] = {}
    for role, started, entry in _entries(log, "", None):
        settings = entry.get("settings")
        effort = settings.get("effort") if isinstance(settings, dict) else None
        for hour, found, took in _by_hour(entry, started):
            key = (hour, role, str(entry["model"]), str(effort or ""))
            counts.setdefault(key, Counter()).update(found)
            seconds[key] = seconds.get(key, 0) + took
    return [
        UsageRow(*key, **found, seconds=round(seconds[key], 1))
        for key, found in sorted(counts.items())
        if found.total()
    ]


def record_usage(workspace: IssueWorkspace, log: Log) -> None:
    """Save what the issue used so far, for the repository it changes.

    The rows hold totals, not additions, so saving them again counts nothing
    twice.
    """
    workspace.store.save_usage(workspace.issue, log["repository"], usage_rows(log))
