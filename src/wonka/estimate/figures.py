"""The figures of one size, model, and toolchain, from the closest history.

Each figure comes from the project's own history when it holds enough
merged issues of that size, model, and toolchain; else from the history of
every repository of the same owner; else from the built-in table. Each
history is its newest `SAMPLE` merged rows of the key.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from wonka.store import HistoryKey, MergedRow, Store

# Where a figure came from: the project's history, its owner's, or the table.
Source = Literal["project", "owner", "built-in"]
# From the most trusted source to the least, so a row names its weakest.
SOURCES: tuple[Source, ...] = ("project", "owner", "built-in")
# The merged issues a history needs before its figures are used.
MIN_ISSUES = 5
# The newest merged rows of a key a history reads.
SAMPLE = 1000
_HOUR = 3600


@dataclass(frozen=True)
class Spread:
    """A median and an 80th percentile."""

    median: float
    p80: float


@dataclass(frozen=True)
class BuiltIn:
    """The built-in figures of one size: a whole issue's tokens, and hours."""

    tokens: int
    work_hours: float
    wait_hours: float


# The medians of 65 issues one deployment ran; `XL` had no data, so its
# figures are about twice `L`'s. The wait is rounded from plan-to-merge
# medians of 9 to 25 hours. Without a spread, the 80th percentile is the
# median.
BUILT_IN = {
    "S": BuiltIn(1_500_000, 20 / 60, 24),
    "M": BuiltIn(3_000_000, 20 / 60, 24),
    "L": BuiltIn(7_500_000, 25 / 60, 24),
    "XL": BuiltIn(15_000_000, 50 / 60, 24),
}


@dataclass(frozen=True)
class Tokens:
    """The tokens one model spends on an issue, and where the figure came from."""

    median: int
    source: Source


@dataclass(frozen=True)
class Time:
    """Wonka's working hours and the hours waiting for review, and their source."""

    work: Spread
    wait: Spread
    source: Source


def spread(values: Sequence[float]) -> Spread:
    """The median and the nearest-rank 80th percentile of some values."""
    ordered = sorted(values)
    return Spread(
        statistics.median(ordered), ordered[math.ceil(0.8 * len(ordered)) - 1]
    )


def _wait_hours(row: MergedRow) -> float | None:
    """The hours from Wonka's start to the merge that Wonka was not working."""
    if row.started_at is None or row.ended_at is None:
        return None
    span = datetime.fromisoformat(row.ended_at) - datetime.fromisoformat(row.started_at)
    return max(span.total_seconds() - row.working_seconds, 0) / _HOUR


class History:
    """The merged rows of a project and of its owner's repositories, read
    once per key and source."""

    def __init__(self, store: Store, slug: str) -> None:
        self.store = store
        self.slug = slug
        self._read: dict[tuple[Source, HistoryKey], list[MergedRow]] = {}

    def _rows(self, source: Source, key: HistoryKey) -> list[MergedRow]:
        if (source, key) not in self._read:
            self._read[source, key] = (
                self.store.project_history(self.slug, key, SAMPLE)
                if source == "project"
                else self.store.owner_history(self.slug.partition("/")[0], key, SAMPLE)
            )
        return self._read[source, key]

    def _matching(
        self, size: str, model: str, toolchain: str
    ) -> Iterator[tuple[Source, list[MergedRow]]]:
        """The matching rows of the project, then, if asked for, of the owner."""
        key = HistoryKey(size, model, toolchain)
        for source in SOURCES[:2]:
            yield source, self._rows(source, key)

    def tokens(self, size: str, model: str, toolchain: str) -> Tokens | None:
        """The model's tokens from the closest history with enough issues.

        None when neither has enough: the built-in table holds a whole
        issue's tokens, which the caller counts against one model only.
        """
        for source, rows in self._matching(size, model, toolchain):
            if len(rows) >= MIN_ISSUES:
                median = statistics.median(row.tokens for row in rows)
                return Tokens(round(median), source)
        return None

    def time(self, size: str, model: str, toolchain: str) -> Time:
        """The working and waiting hours from the closest history with enough
        issues whose times are known, else from the built-in table."""
        for source, rows in self._matching(size, model, toolchain):
            timed = [
                (row, wait) for row in rows if (wait := _wait_hours(row)) is not None
            ]
            if len(timed) >= MIN_ISSUES:
                return Time(
                    spread([row.working_seconds / _HOUR for row, _ in timed]),
                    spread([wait for _, wait in timed]),
                    source,
                )
        table = BUILT_IN[size]
        return Time(
            Spread(table.work_hours, table.work_hours),
            Spread(table.wait_hours, table.wait_hours),
            "built-in",
        )


def weakest(sources: Sequence[Source]) -> Source:
    """The least trusted of some sources, which a row names."""
    return max(sources, key=SOURCES.index)
