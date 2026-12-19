"""The daily token budget shared by the issues changing one repository."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from wonka.store import Store, UsageGroup, UsageTotal
from wonka.workspace.issue import tokens


def _today() -> date:
    """The UTC day the shared daily spend is counted for."""
    return datetime.now(UTC).date()


def _reset_after(day: date) -> datetime:
    """When the UTC day `day` ends, in the host's time zone."""
    return datetime.combine(day + timedelta(days=1), time(), UTC).astimezone()


def display_reset(moment: datetime) -> str:
    """A reset time as Wonka prints it, with its time zone."""
    return moment.strftime("%Y-%m-%d %H:%M %Z")


def daily_reset() -> str:
    """When the daily spend starts again from zero, in the host's time zone."""
    return display_reset(_reset_after(_today()))


def spent_tokens(value: object) -> int:
    """The tokens a budget counts: every kind, since providers bill them all,
    cache reads included.
    """
    return tokens(value).total()


def daily_tokens_spent(store: Store, slug: str) -> int:
    """Return the tokens issues changing `slug` spent today, in UTC."""
    return store.daily_tokens(slug, _today())


@dataclass(frozen=True)
class TodaysBudget:
    """What issues changing a repository spent today, in UTC, and may still.

    `limit` and `left` are None while no daily limit is set.
    """

    repository: str
    tokens: int
    limit: int | None
    left: int | None
    resets_at: datetime


def todays_budgets(store: Store, limit: int | None) -> list[TodaysBudget]:
    """Today's budget of every repository that used tokens today."""
    today = _today()
    return [
        TodaysBudget(
            total.repository,
            total.tokens,
            limit,
            None if limit is None else max(limit - total.tokens, 0),
            _reset_after(today),
        )
        for total in store.usage(today, "day")
        if total.label == today.isoformat()
    ]


def usage(store: Store, days: int, group: UsageGroup) -> list[UsageTotal]:
    """What was used in the last `days` UTC days, today included, by `group`."""
    # No day comes before the first one a date can hold, however many are asked.
    first = date.fromordinal(max(_today().toordinal() - days + 1, 1))
    return store.usage(first, group)
