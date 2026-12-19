"""Print the tokens spent per repository and UTC day, and what is left of today's."""

from __future__ import annotations

import argparse
import json

from wonka.settings import max_tokens_per_repository_per_day, workspace_store
from wonka.table import aligned, count
from wonka.workspace.budget import DailyUsage, daily_usage, display_reset

HEADER = ("REPOSITORY", "DAY (UTC)", "TOKENS", "LIMIT", "LEFT", "RESETS")
NO_LIMIT = "none"


def _row(usage: DailyUsage) -> list[str]:
    """The table's cells; a past day has none on the limit, as it is not known."""
    cells = [usage.repository, usage.day.isoformat(), count(usage.tokens)]
    if usage.resets_at is None:
        return [*cells, "", "", ""]
    if usage.limit is None or usage.left is None:
        return [*cells, NO_LIMIT, "", ""]
    left = count(usage.left)
    return [*cells, count(usage.limit), left, display_reset(usage.resets_at)]


def _record(usage: DailyUsage) -> dict[str, object]:
    resets_at = None if usage.limit is None else usage.resets_at
    return {
        "repository": usage.repository,
        "day": usage.day.isoformat(),
        "tokens": usage.tokens,
        "limit": usage.limit,
        "left": usage.left,
        "resets_at": None if resets_at is None else resets_at.isoformat(),
    }


def run(args: argparse.Namespace) -> int:
    """Print the usage of the last `--days` UTC days, as a table or JSON."""
    found = daily_usage(
        workspace_store(), args.days, max_tokens_per_repository_per_day()
    )
    if args.json:
        print(json.dumps([_record(usage) for usage in found], indent=2))
    elif found:
        print("\n".join(aligned([HEADER, *map(_row, found)])))
    else:
        span = "today" if args.days == 1 else f"in the last {args.days} days"
        print(f"No tokens counted {span}, in UTC.")
    return 0
