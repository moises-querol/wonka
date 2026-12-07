from __future__ import annotations

import pytest

from wonka.estimate.schedule import Slot, Task, longest_chain, schedule


def test_issues_without_blockers_share_the_workers_in_order() -> None:
    tasks = [Task("#1", (), 2, 10), Task("#2", (), 2, 10), Task("#3", (), 2, 10)]

    slots = schedule(tasks, workers=2)

    assert slots == {
        "#1": Slot(0, 12),
        "#2": Slot(0, 12),
        "#3": Slot(2, 14),
    }


def test_no_issue_starts_before_its_blockers_merge() -> None:
    tasks = [
        Task("#1", (), 1, 24),
        Task("#2", ("#1",), 1, 24),
        Task("#3", ("#1", "#2"), 1, 24),
        Task("#4", (), 1, 24),
    ]

    slots = schedule(tasks, workers=1)

    assert slots["#2"].start == slots["#1"].finish == 25
    assert slots["#3"].start == slots["#2"].finish == 50
    # The worker is free while #1 waits for review, so #4 goes then.
    assert slots["#4"] == Slot(1, 26)
    assert longest_chain(tasks, slots) == ["#1", "#2", "#3"]


def test_a_blocker_outside_the_tasks_blocks_nothing() -> None:
    slots = schedule([Task("#1", ("acme/other#9",), 1, 1)], workers=1)

    assert slots == {"#1": Slot(0, 2)}


def test_a_cycle_is_refused_naming_its_issues() -> None:
    tasks = [
        Task("#1", (), 1, 1),
        Task("#2", ("#3",), 1, 1),
        Task("#3", ("#2",), 1, 1),
    ]

    with pytest.raises(ValueError, match=r"cycle: #2 -> #3 -> #2"):
        schedule(tasks, workers=2)


def test_the_longest_chain_of_unlinked_issues_is_the_last_to_merge() -> None:
    tasks = [Task("#1", (), 1, 1), Task("#2", (), 5, 1)]

    assert longest_chain(tasks, schedule(tasks, workers=2)) == ["#2"]
