from __future__ import annotations

from dataclasses import replace

from wonka.estimate.figures import (
    BUILT_IN,
    MIN_ISSUES,
    History,
    Spread,
    Time,
    Tokens,
    spread,
    weakest,
)
from wonka.store import HistoryRow

MODEL = "anthropic:claude"


def _rows(
    slug: str, count: int, tokens: int = 1_000, **fields: object
) -> list[HistoryRow]:
    """`count` merged `M` python issues of `slug`, an hour's work and a day's wait."""
    row = HistoryRow(
        slug=slug,
        number=0,
        model=MODEL,
        tokens=tokens,
        outcome="merged",
        planned_size="M",
        toolchains=("python",),
        working_seconds=3_600,
        started_at="2026-01-01T00:00:00+00:00",
        ended_at="2026-01-02T01:00:00+00:00",
    )
    return [replace(row, number=number, **fields) for number in range(1, count + 1)]


def test_a_project_with_enough_issues_uses_its_own_history() -> None:
    history = History(
        "acme/widgets",
        [*_rows("acme/widgets", MIN_ISSUES, 2_000), *_rows("acme/other", 9, 7)],
    )

    assert history.tokens("M", MODEL, "python") == Tokens(2_000, "project")
    assert history.time("M", MODEL, "python") == Time(
        Spread(1, 1), Spread(24, 24), "project"
    )


def test_a_young_project_uses_its_owners_history() -> None:
    rows = [*_rows("acme/widgets", MIN_ISSUES - 1, 2_000), *_rows("acme/other", 3, 8)]

    history = History("acme/widgets", rows)

    assert history.tokens("M", MODEL, "python") == Tokens(2_000, "owner")
    assert history.time("M", MODEL, "python").source == "owner"


def test_a_repository_with_no_history_uses_the_built_in_table() -> None:
    history = History("acme/widgets", [])

    assert history.tokens("L", MODEL, "python") is None
    assert history.time("L", MODEL, "python") == Time(
        Spread(BUILT_IN["L"].work_hours, BUILT_IN["L"].work_hours),
        Spread(24, 24),
        "built-in",
    )


def test_only_merged_issues_of_the_same_size_model_and_toolchain_count() -> None:
    rows = [
        *_rows("acme/widgets", 2),
        *_rows("acme/widgets", 9, outcome="closed"),
        *_rows("acme/widgets", 9, planned_size="L"),
        *_rows("acme/widgets", 9, model="openai:gpt"),
        *_rows("acme/widgets", 9, toolchains=("go",)),
    ]

    history = History("acme/widgets", rows)

    assert history.tokens("M", MODEL, "python") is None
    assert history.time("M", MODEL, "python").source == "built-in"


def test_issues_without_times_count_for_tokens_but_not_for_time() -> None:
    rows = _rows("acme/widgets", MIN_ISSUES, started_at=None)

    history = History("acme/widgets", rows)

    assert history.tokens("M", MODEL, "python") == Tokens(1_000, "project")
    assert history.time("M", MODEL, "python").source == "built-in"


def test_a_spread_is_the_median_and_the_nearest_rank_80th_percentile() -> None:
    assert spread([5, 1, 4, 2, 3]) == Spread(3, 4)
    assert spread([1, 2, 3, 4, 5, 6, 7, 8, 9, 10]) == Spread(5.5, 8)


def test_a_row_names_its_least_trusted_source() -> None:
    assert weakest(["project", "owner", "project"]) == "owner"
    assert weakest(["project", "built-in"]) == "built-in"
