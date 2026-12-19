"""The daily token budget shared by the issues changing one repository."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from wonka.store import Store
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


def record_daily_tokens(store: Store, slug: str, delta: int) -> None:
    """Add `delta` tokens to today's total for issues changing `slug`.

    The store adds them in one step, so spends of concurrent `serve` workers
    all add up.
    """
    store.add_daily_tokens(slug, _today(), delta)


@dataclass(frozen=True)
class DailyUsage:
    """What issues changing a repository spent on a UTC day.

    Only today has a limit and a reset time: which limit a past day had is not
    recorded. `limit` and `left` are None too while no limit is set.
    """

    repository: str
    day: date
    tokens: int
    limit: int | None = None
    left: int | None = None
    resets_at: datetime | None = None


def daily_usage(store: Store, days: int, limit: int | None) -> list[DailyUsage]:
    """The usage of the last `days` UTC days, today included and first.

    A day or repository with no tokens counted is left out. `limit` is the
    daily limit now set, if any.
    """
    today = _today()
    # No day comes before the first one a date can hold, however many are asked.
    first = date.fromordinal(max(today.toordinal() - days + 1, 1))
    return [
        DailyUsage(
            total.repository,
            total.day,
            total.tokens,
            limit,
            None if limit is None else max(limit - total.tokens, 0),
            _reset_after(today),
        )
        if total.day == today
        else DailyUsage(total.repository, total.day, total.tokens)
        for total in store.daily_tokens_since(first)
    ]
