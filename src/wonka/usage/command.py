"""Print what model calls used, and what is left of today's token limit."""

from __future__ import annotations

import argparse
import json
from dataclasses import fields

from wonka.settings import max_tokens_per_repository_per_day, workspace_store
from wonka.store import UsageGroup, UsageTotal
from wonka.store.store import UsageCounts
from wonka.table import aligned, count
from wonka.workspace.budget import TodaysBudget, display_reset, todays_budgets, usage

# How many characters of an hour, such as `2026-01-31T17`, its day takes.
_DAY_LENGTH = 10
_COLUMNS = (
    "REQUESTS",
    "INPUT",
    "CACHE READ",
    "CACHE WRITE",
    "OUTPUT",
    "THINKING",
    "CACHE HIT",
    "TOTAL",
)
_LABELS = {"day": "DAY (UTC)", "hour": "HOUR (UTC)"}


def _label(group: str, label: str) -> str:
    if group != "hour":
        return label
    return f"{label[:_DAY_LENGTH]} {label[_DAY_LENGTH + 1 :]}:00"


def _cache_hit(total: UsageCounts) -> str:
    """The share of the input read from the cache; empty without any input."""
    read = total.input + total.cache_read + total.cache_write
    return f"{total.cache_read / read:.0%}" if read else ""


def _row(group: str, total: UsageTotal) -> list[str]:
    return [
        total.repository,
        _label(group, total.label),
        str(total.requests),
        count(total.input),
        count(total.cache_read),
        count(total.cache_write),
        count(total.output),
        count(total.reasoning),
        _cache_hit(total),
        count(total.tokens),
    ]


def _today(budget: TodaysBudget) -> str:
    """Today's total against the limit, in a line."""
    spent = f"Today {budget.repository} used {count(budget.tokens)}"
    if budget.limit is None or budget.left is None:
        return f"{spent} tokens; no daily limit is set."
    return (
        f"{spent} of {count(budget.limit)} tokens, {count(budget.left)} left; "
        f"the count starts again at {display_reset(budget.resets_at)}."
    )


def _record(group: str, total: UsageTotal) -> dict[str, object]:
    counts = {field.name: getattr(total, field.name) for field in fields(UsageCounts)}
    return {
        "repository": total.repository,
        group: total.label,
        **counts,
        "tokens": total.tokens,
    }


def _budget(budget: TodaysBudget) -> dict[str, object]:
    return {
        "repository": budget.repository,
        "tokens": budget.tokens,
        "limit": budget.limit,
        "left": budget.left,
        "resets_at": budget.resets_at.isoformat(),
    }


def run(args: argparse.Namespace) -> int:
    """Print the usage of the last `--days` UTC days, as a table or JSON."""
    store = workspace_store()
    group: UsageGroup = args.by
    found = usage(store, args.days, group)
    today = todays_budgets(store, max_tokens_per_repository_per_day())
    if args.json:
        records = {
            "usage": [_record(group, total) for total in found],
            "today": [_budget(budget) for budget in today],
        }
        print(json.dumps(records, indent=2))
        return 0
    if not found:
        span = "today" if args.days == 1 else f"in the last {args.days} days"
        print(f"No tokens used {span}, in UTC.")
        return 0
    header = ("REPOSITORY", _LABELS.get(group, group.upper()), *_COLUMNS)
    print("\n".join(aligned([header, *(_row(group, total) for total in found)])))
    if today:
        print("", *map(_today, today), sep="\n")
    return 0
