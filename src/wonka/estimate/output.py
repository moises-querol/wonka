"""The estimate as a table: one row per piece of work, then the totals."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta

from wonka.estimate.forecast import Forecast, Row

# Marks a size the model gave, for an issue with no plan yet.
SIZED_BY_MODEL = "*"


def count(tokens: int) -> str:
    """A token count in a few characters, such as 950, 12.3K, or 11.7M."""
    for suffix, size in (("M", 1_000_000), ("K", 1_000)):
        if tokens >= size:
            return f"{tokens / size:.1f}{suffix}"
    return str(tokens)


def duration(hours: float) -> str:
    """Hours in a few characters, such as 20m, 5.5h, or 2.0d."""
    if hours < 1:
        return f"{round(hours * 60)}m"
    if hours < 24:
        return f"{hours:.1f}h"
    return f"{hours / 24:.1f}d"


def _when(start: datetime, hours: float) -> str:
    return (start + timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M")


def _cells(row: Row, start: datetime) -> list[str]:
    work = row.work
    marker = SIZED_BY_MODEL if work.sized_by == "model" else ""
    return [
        work.key,
        f"{work.size}{marker}",
        work.toolchain,
        ", ".join([*work.blockers, *work.outside]) or "-",
        *(count(figure.median) for figure in row.tokens),
        duration(row.time.work.median),
        duration(row.time.wait.median),
        _when(start, row.median.finish),
        _when(start, row.p80.finish),
        row.source,
    ]


def _table(lines: Sequence[Sequence[str]]) -> list[str]:
    widths = [
        max(len(line[column]) for line in lines) for column in range(len(lines[0]))
    ]
    return [
        "   ".join(
            cell.ljust(width) for cell, width in zip(line, widths, strict=True)
        ).rstrip()
        for line in lines
    ]


def render(title: str, forecast: Forecast, start: datetime, sizing_tokens: int) -> str:
    """The estimate as text: a heading, the table, and the totals."""
    header = [
        "Issue",
        "Size",
        "Toolchain",
        "Blocked by",
        *(f"Tokens {model}" for model in forecast.models),
        "Work",
        "Review wait",
        "Finish",
        "Finish (80%)",
        "Source",
    ]
    rows = forecast.rows
    lines = [
        title,
        f"Times are UTC from {start.strftime('%Y-%m-%d %H:%M')}; work and review "
        "wait are medians.",
        "",
        *_table([header, *(_cells(row, start) for row in rows)]),
        "",
    ]
    totals = [
        f"{model} {count(sum(row.tokens[at].median for row in rows))}"
        for at, model in enumerate(forecast.models)
    ]
    lines.append(f"Total tokens: {', '.join(totals)}")
    lines.append(
        f"Finish: {_when(start, max(row.median.finish for row in rows))} (median), "
        f"{_when(start, max(row.p80.finish for row in rows))} (80th percentile)"
    )
    lines.append(f"Longest blocked chain: {' -> '.join(forecast.chain)}")
    if any(row.work.sized_by == "model" for row in rows):
        lines.append(
            f"{SIZED_BY_MODEL} The issue has no plan yet; the model sized it "
            f"from its text, using {count(sizing_tokens)} tokens in all."
        )
    outside = sorted({key for row in rows for key in row.work.outside})
    if outside:
        lines.append(
            f"Blockers outside the estimate, assumed to finish first: "
            f"{', '.join(outside)}"
        )
    return "\n".join(lines)
