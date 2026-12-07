"""Turn sized work and history into each issue's figures and schedule."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from wonka.estimate.figures import (
    BUILT_IN,
    History,
    Source,
    Spread,
    Time,
    Tokens,
    weakest,
)
from wonka.estimate.schedule import Slot, Task, longest_chain, schedule
from wonka.estimate.sizing import Work

# Each schedule, and the figure of a spread it runs on.
_PICKS: dict[str, Callable[[Spread], float]] = {
    "median": lambda spread: spread.median,
    "p80": lambda spread: spread.p80,
}


@dataclass(frozen=True)
class Row:
    """One piece of work's estimate.

    `tokens` holds each model's, in the order of the forecast's models;
    `median` and `p80` are its slots when every issue takes its median or
    its 80th-percentile time. `source` is the least trusted of its figures'.
    """

    work: Work
    tokens: tuple[Tokens, ...]
    time: Time
    median: Slot
    p80: Slot
    source: Source


@dataclass(frozen=True)
class Forecast:
    """Every row, in the order of the work, and the longest blocked chain."""

    models: tuple[str, ...]
    rows: tuple[Row, ...]
    chain: tuple[str, ...]


def _tokens(history: History, work: Work, model: str, implementing: bool) -> Tokens:
    """The model's tokens; the built-in table counts a whole issue's against
    the implementing model, and none against the others."""
    found = history.tokens(work.size, model, work.toolchain)
    if found is not None:
        return found
    return Tokens(BUILT_IN[work.size].tokens if implementing else 0, "built-in")


def forecast(
    work: Sequence[Work], history: History, models: Sequence[str], workers: int
) -> Forecast:
    """Estimate each piece of work and schedule it with `workers` at once.

    `models` are the labels of the models the issues will run, the
    implementing one first; its history gives the times.
    """
    implementing = models[0]
    tokens = {
        item.key: tuple(
            _tokens(history, item, model, model == implementing) for model in models
        )
        for item in work
    }
    times = {
        item.key: history.time(item.size, implementing, item.toolchain) for item in work
    }
    slots = {
        name: schedule(
            [
                Task(
                    item.key,
                    item.blockers,
                    pick(times[item.key].work),
                    pick(times[item.key].wait),
                )
                for item in work
            ],
            workers,
        )
        for name, pick in _PICKS.items()
    }
    tasks = [Task(item.key, item.blockers, 0, 0) for item in work]
    rows = tuple(
        Row(
            item,
            tokens[item.key],
            times[item.key],
            slots["median"][item.key],
            slots["p80"][item.key],
            weakest(
                [
                    *(figure.source for figure in tokens[item.key]),
                    times[item.key].source,
                ]
            ),
        )
        for item in work
    )
    return Forecast(tuple(models), rows, tuple(longest_chain(tasks, slots["median"])))
