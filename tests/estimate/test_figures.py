from __future__ import annotations

import statistics
from dataclasses import replace
from pathlib import Path

import pytest

from wonka.estimate import figures
from wonka.estimate.figures import (
    BUILT_IN,
    MIN_ISSUES,
    SAMPLE,
    History,
    Source,
    Spread,
    Time,
    Tokens,
    spread,
    weakest,
)
from wonka.store import HistoryKey, HistoryRow, MergedRow, Store
from wonka.store.sqlite import SQLiteStore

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


@pytest.fixture
def store(tmp_path: Path) -> SQLiteStore:
    return SQLiteStore(tmp_path / "wonka.db")


def _history(store: Store, rows: list[HistoryRow]) -> History:
    """The history of acme/widgets in a store that keeps `rows`."""
    store.add_history(_numbered(rows))
    return History(store, "acme/widgets")


def _numbered(rows: list[HistoryRow]) -> list[HistoryRow]:
    """The rows with numbers unique per repository, as a store keys them."""
    return [replace(row, number=number) for number, row in enumerate(rows, start=1)]


def test_a_project_with_enough_issues_uses_its_own_history(store: Store) -> None:
    history = _history(
        store,
        [*_rows("acme/widgets", MIN_ISSUES, 2_000), *_rows("acme/other", 9, 7)],
    )

    assert history.tokens("M", MODEL, "python") == Tokens(2_000, "project")
    assert history.time("M", MODEL, "python") == Time(
        Spread(1, 1), Spread(24, 24), "project"
    )


def test_a_young_project_uses_its_owners_history(store: Store) -> None:
    rows = [*_rows("acme/widgets", MIN_ISSUES - 1, 2_000), *_rows("acme/other", 3, 8)]

    history = _history(store, rows)

    assert history.tokens("M", MODEL, "python") == Tokens(2_000, "owner")
    assert history.time("M", MODEL, "python").source == "owner"


def test_a_repository_with_no_history_uses_the_built_in_table(store: Store) -> None:
    history = _history(store, [])

    assert history.tokens("L", MODEL, "python") is None
    assert history.time("L", MODEL, "python") == Time(
        Spread(BUILT_IN["L"].work_hours, BUILT_IN["L"].work_hours),
        Spread(24, 24),
        "built-in",
    )


def test_only_merged_issues_of_the_same_size_model_and_toolchain_count(
    store: Store,
) -> None:
    rows = [
        *_rows("acme/widgets", 2),
        *_rows("acme/widgets", 9, outcome="closed"),
        *_rows("acme/widgets", 9, planned_size="L"),
        *_rows("acme/widgets", 9, model="openai:gpt"),
        *_rows("acme/widgets", 9, toolchains=("go",)),
    ]

    history = _history(store, rows)

    assert history.tokens("M", MODEL, "python") is None
    assert history.time("M", MODEL, "python").source == "built-in"


def test_issues_without_times_count_for_tokens_but_not_for_time(store: Store) -> None:
    rows = _rows("acme/widgets", MIN_ISSUES, started_at=None)

    history = _history(store, rows)

    assert history.tokens("M", MODEL, "python") == Tokens(1_000, "project")
    assert history.time("M", MODEL, "python").source == "built-in"


def test_a_spread_is_the_median_and_the_nearest_rank_80th_percentile() -> None:
    assert spread([5, 1, 4, 2, 3]) == Spread(3, 4)
    assert spread([1, 2, 3, 4, 5, 6, 7, 8, 9, 10]) == Spread(5.5, 8)


def test_a_row_names_its_least_trusted_source() -> None:
    assert weakest(["project", "owner", "project"]) == "owner"
    assert weakest(["project", "built-in"]) == "built-in"


def _varied() -> list[HistoryRow]:
    """Rows of many keys, owners, outcomes, and times, some without times."""
    toolchains = [("python",), ("go", "python"), ("pythonx",), ("node",), ()]
    rows = []
    for index in range(240):
        ended = f"2026-0{1 + index % 9}-{10 + index % 18}T0{index % 10}:00:00+00:00"
        rows.append(
            HistoryRow(
                slug=("acme/widgets", "acme/other", "else/widgets")[index % 3],
                number=index,
                model=(MODEL, "openai:gpt")[index % 7 % 2],
                tokens=1_000 + index * 37 % 5_000,
                outcome="closed" if index % 11 == 0 else "merged",
                planned_size=("S", "M", "L", None)[index % 4],
                toolchains=toolchains[index % 5],
                working_seconds=600 + index * 53 % 7_200,
                started_at=None if index % 13 == 0 else "2026-01-01T00:00:00+00:00",
                ended_at=ended,
            )
        )
    return rows


def _today(
    rows: list[HistoryRow], size: str, model: str, toolchain: str
) -> tuple[Tokens | None, Time]:
    """The figures as an estimate gave them from every row of the owner."""
    matching = [
        row
        for row in rows
        if row.slug.startswith("acme/")
        and row.outcome == "merged"
        and row.planned_size == size
        and row.model == model
        and toolchain in row.toolchains
    ]
    sources: list[tuple[Source, list[HistoryRow]]] = [
        ("project", [row for row in matching if row.slug == "acme/widgets"]),
        ("owner", matching),
    ]
    tokens = next(
        (
            Tokens(round(statistics.median(row.tokens for row in found)), source)
            for source, found in sources
            if len(found) >= MIN_ISSUES
        ),
        None,
    )
    for source, found in sources:
        timed = [
            (row, wait)
            for row in found
            if (wait := figures._wait_hours(_merged(row))) is not None
        ]
        if len(timed) >= MIN_ISSUES:
            work = spread([row.working_seconds / 3600 for row, _ in timed])
            return tokens, Time(work, spread([wait for _, wait in timed]), source)
    table = BUILT_IN[size]
    built_in = Time(
        Spread(table.work_hours, table.work_hours),
        Spread(table.wait_hours, table.wait_hours),
        "built-in",
    )
    return tokens, built_in


def _merged(row: HistoryRow) -> MergedRow:
    return MergedRow(row.tokens, row.working_seconds, row.started_at, row.ended_at)


@pytest.mark.parametrize("size", ["S", "M", "L"])
@pytest.mark.parametrize("model", [MODEL, "openai:gpt"])
@pytest.mark.parametrize("toolchain", ["python", "go", "node", "pyth"])
def test_figures_from_a_sample_under_its_bound_match_those_from_every_row(
    store: Store, size: str, model: str, toolchain: str
) -> None:
    rows = _varied()
    store.add_history(rows)

    history = History(store, "acme/widgets")

    expected = _today(rows, size, model, toolchain)
    assert (
        history.tokens(size, model, toolchain),
        history.time(size, model, toolchain),
    ) == expected


def test_a_key_with_more_rows_than_the_sample_reads_its_newest(store: Store) -> None:
    older = _rows("acme/widgets", SAMPLE + 1, 1, ended_at="2026-01-02T01:00:00+00:00")
    newer = _rows("acme/widgets", SAMPLE, 2_000, ended_at="2026-03-02T01:00:00+00:00")

    history = _history(store, [*older, *newer])

    assert history.tokens("M", MODEL, "python") == Tokens(2_000, "project")


def test_each_key_and_source_is_read_once(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    history = _history(store, _rows("acme/other", MIN_ISSUES))
    reads: list[tuple[str, HistoryKey]] = []
    for source in ("project_history", "owner_history"):
        read = getattr(store, source)
        monkeypatch.setattr(
            store,
            source,
            lambda name, key, limit, read=read, source=source: (
                reads.append((source, key)) or read(name, key, limit)
            ),
        )

    for _ in range(3):
        history.tokens("M", MODEL, "python")
        history.time("M", MODEL, "python")
    history.tokens("L", MODEL, "python")

    m, large = HistoryKey("M", MODEL, "python"), HistoryKey("L", MODEL, "python")
    assert reads == [
        ("project_history", m),
        ("owner_history", m),
        ("project_history", large),
        ("owner_history", large),
    ]
