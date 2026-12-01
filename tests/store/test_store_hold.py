from __future__ import annotations

import multiprocessing
import os
import signal
from typing import TYPE_CHECKING

import pytest

from wonka.git import IssueReference
from wonka.store import IssueHeldError, Store

if TYPE_CHECKING:
    from multiprocessing.queues import Queue
    from multiprocessing.synchronize import Event

ISSUE = IssueReference("acme", "widgets", 42)
# How long a process waits for the others, so one that died fails the test.
_TIMEOUT_SECONDS = 30
# How many processes race for one issue.
_RACERS = 3


def test_an_issue_no_one_holds_is_free(store: Store) -> None:
    assert store.held(ISSUE) is False


def test_holding_an_issue_shows_while_the_block_runs(store: Store) -> None:
    with store.hold(ISSUE):
        assert store.held(ISSUE) is True
        assert store.held(IssueReference("acme", "widgets", 43)) is False

    assert store.held(ISSUE) is False


def test_a_second_hold_is_refused_and_names_the_holder(store: Store) -> None:
    with (
        store.hold(ISSUE),
        pytest.raises(
            IssueHeldError, match=rf"Another wonka process \({os.getpid()}\)"
        ),
        store.hold(ISSUE),
    ):
        pass

    assert store.held(ISSUE) is False


def test_a_refused_hold_is_a_value_error(store: Store) -> None:
    """Commands report a held issue as they report any other refusal."""
    with (
        store.hold(ISSUE),
        pytest.raises(ValueError, match="working on"),
        store.hold(ISSUE),
    ):
        pass


def test_an_issue_can_be_held_again_after_its_block_raised(store: Store) -> None:
    with pytest.raises(RuntimeError), store.hold(ISSUE):
        raise RuntimeError

    with store.hold(ISSUE):
        assert store.held(ISSUE) is True


def _hold_until_killed(store: Store, holding: Event) -> None:
    with store.hold(ISSUE):
        holding.set()
        signal.pause()


def test_a_holder_that_dies_releases_the_issue(store: Store) -> None:
    context = multiprocessing.get_context("spawn")
    holding = context.Event()
    holder = context.Process(
        target=_hold_until_killed, args=(store, holding), daemon=True
    )
    holder.start()
    assert holding.wait(_TIMEOUT_SECONDS)
    assert store.held(ISSUE) is True
    with pytest.raises(IssueHeldError), store.hold(ISSUE):
        pass

    os.kill(holder.pid or 0, signal.SIGKILL)
    holder.join(_TIMEOUT_SECONDS)

    assert holder.exitcode == -signal.SIGKILL
    assert store.held(ISSUE) is False
    with store.hold(ISSUE):
        assert store.held(ISSUE) is True


def _race(store: Store, start: Event, release: Event, outcomes: Queue[str]) -> None:
    """Try to hold the issue once every process starts; say how it went.

    A process that enters keeps the issue until `release`, so the others try
    while it is held.
    """
    start.wait(_TIMEOUT_SECONDS)
    try:
        with store.hold(ISSUE):
            outcomes.put("entered")
            release.wait(_TIMEOUT_SECONDS)
    except IssueHeldError:
        outcomes.put("refused")


def test_exactly_one_of_racing_processes_holds_the_issue(store: Store) -> None:
    context = multiprocessing.get_context("spawn")
    start, release, outcomes = context.Event(), context.Event(), context.Queue()
    racers = [
        context.Process(
            target=_race, args=(store, start, release, outcomes), daemon=True
        )
        for _ in range(_RACERS)
    ]

    for racer in racers:
        racer.start()
    start.set()
    results = [outcomes.get(timeout=_TIMEOUT_SECONDS) for _ in racers]
    release.set()
    for racer in racers:
        racer.join(_TIMEOUT_SECONDS)

    assert sorted(results) == ["entered", *["refused"] * (_RACERS - 1)]
    assert [racer.exitcode for racer in racers] == [0] * _RACERS
    assert store.held(ISSUE) is False
