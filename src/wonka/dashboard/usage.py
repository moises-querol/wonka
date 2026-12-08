"""The operations view's usage: tokens per day, and today's budget spend.

Usage reads the runs started in the range, never a whole log, and counts a
run's tokens on the UTC day it started. A series is one model, by the label
its log names it, or one repository, the one its issue is in. Today's spend
is the `budgets` table, which counts the repository an issue changes.
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel

from wonka.dashboard.api import restart
from wonka.store import SchemaChangedError, Store
from wonka.workspace.issue import TOKEN_KINDS, model_usages, tokens

# The ranges of days the usage covers, the default first.
RANGES = (30, 7, 90)
GroupBy = Literal["model", "repository"]
# `all` sums every kind, as a budget does.
Kind = Literal["all", "input", "cache_read", "cache_creation", "output"]


class Series(BaseModel):
    """One model's or repository's tokens on each day, and their statistics
    over the range: `share` is its part of the range's total, 0 to 1."""

    name: str
    tokens: list[int]
    total: int
    min: int
    max: int
    average: float
    share: float


class Usage(BaseModel):
    """Tokens per day of the `days` UTC days up to today, oldest first.

    `series` are ordered by total, largest first; `totals` sums them per day.
    `kinds` holds the range's tokens of each kind, whatever `kind` is shown.
    """

    days: list[str]
    by: GroupBy
    kind: Kind
    series: list[Series]
    totals: list[int]
    total: int
    kinds: dict[str, int]
    as_of: str
    error: str | None = None


class Spend(BaseModel):
    """A repository's tokens today; `share` is of the limit, None without one."""

    slug: str
    tokens: int
    share: float | None
    over: bool


class Budget(BaseModel):
    """Each repository's spend on the UTC day `day`, most spent first, against
    `[budget] max_tokens_per_repository_per_day`, None when unset."""

    day: str
    limit: int | None
    repositories: list[Spend]
    error: str | None = None


def usage(
    store: Store,
    days: int = RANGES[0],
    by: GroupBy = "model",
    kind: Kind = "all",
    now: datetime | None = None,
) -> Usage:
    """The usage of the `days` days up to `now`, by default the present.

    Raises `ValueError` naming `days` when it is not one of `RANGES`.
    """
    if days not in RANGES:
        raise ValueError(
            f"No usage range of {days} days: use one of "
            f"{', '.join(map(str, sorted(RANGES)))}."
        )
    now = now or datetime.now(UTC)
    first = now.date() - timedelta(days=days - 1)
    labels = [(first + timedelta(days=n)).isoformat() for n in range(days)]
    answer = Usage(
        days=labels,
        by=by,
        kind=kind,
        series=[],
        totals=[0] * days,
        total=0,
        kinds=dict.fromkeys(TOKEN_KINDS, 0),
        as_of=now.isoformat(timespec="seconds"),
    )
    if not store.exists():
        return answer
    try:
        runs = store.runs_since(first)
    except SchemaChangedError as error:
        answer.error = restart(error)
        return answer
    index = {label: at for at, label in enumerate(labels)}
    grid: dict[str, list[int]] = {}
    kinds: Counter[str] = Counter()
    for run in runs:
        at = index.get(run.day)
        if at is None:
            continue
        for model, used in model_usages(run.body):
            counts = tokens(used)
            kinds.update(counts)
            amount = counts.total() if kind == "all" else counts[kind]
            if amount:
                name = model if by == "model" else run.slug
                grid.setdefault(name, [0] * days)[at] += amount
    answer.kinds = {name: kinds[name] for name in TOKEN_KINDS}
    answer.totals = [sum(row[at] for row in grid.values()) for at in range(days)]
    answer.total = sum(answer.totals)
    answer.series = sorted(
        (_series(name, row, answer.total) for name, row in grid.items()),
        key=lambda series: (-series.total, series.name),
    )
    return answer


def _series(name: str, row: list[int], total: int) -> Series:
    return Series(
        name=name,
        tokens=row,
        total=sum(row),
        min=min(row),
        max=max(row),
        average=round(sum(row) / len(row), 1),
        share=round(sum(row) / total, 4) if total else 0.0,
    )


def budget(store: Store, limit: int | None, now: datetime | None = None) -> Budget:
    """Each repository's spend on the UTC day of `now`, by default today."""
    day = (now or datetime.now(UTC)).date()
    answer = Budget(day=day.isoformat(), limit=limit, repositories=[])
    if not store.exists():
        return answer
    try:
        spent = store.daily_spend(day)
    except SchemaChangedError as error:
        answer.error = restart(error)
        return answer
    answer.repositories = [
        Spend(
            slug=slug,
            tokens=count,
            share=None if limit is None else round(count / limit, 4),
            over=limit is not None and count >= limit,
        )
        for slug, count in sorted(spent.items(), key=lambda item: (-item[1], item[0]))
    ]
    return answer
