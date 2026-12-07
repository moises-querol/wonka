"""Schedule issues over their "blocked by" links with a number of workers.

An issue holds a worker only while Wonka works on it; then its pull request
waits for review without one. An issue starts once every blocker merged and
a worker is free. Times are hours from the start of the estimate.
"""

from __future__ import annotations

import heapq
from collections.abc import Mapping, Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class Task:
    """One issue to schedule: its key, the keys of its blockers, and its hours."""

    key: str
    blockers: tuple[str, ...]
    work_hours: float
    wait_hours: float


@dataclass(frozen=True)
class Slot:
    """When an issue starts, and when its pull request merges."""

    start: float
    finish: float


def _cycle(tasks: Mapping[str, Task], left: set[str]) -> list[str]:
    """A blocked-by cycle among the tasks that never became ready."""
    key = min(left)
    seen: list[str] = []
    while key not in seen:
        seen.append(key)
        key = min(blocker for blocker in tasks[key].blockers if blocker in left)
    return [*seen[seen.index(key) :], key]


def schedule(tasks: Sequence[Task], workers: int) -> dict[str, Slot]:
    """Each task's slot: the earliest a worker is free once its blockers merged.

    Ready tasks go in the order they became ready, then in the order given.
    A blocker that is not a task blocks nothing. Raises `ValueError` naming
    the issues of a blocked-by cycle.
    """
    by_key = {task.key: task for task in tasks}
    order = {task.key: position for position, task in enumerate(tasks)}
    waiting = {
        task.key: {blocker for blocker in task.blockers if blocker in by_key}
        for task in tasks
    }
    ready = [(0.0, order[key], key) for key, left in waiting.items() if not left]
    heapq.heapify(ready)
    free = [0.0] * workers
    slots: dict[str, Slot] = {}
    while ready:
        at, _, key = heapq.heappop(ready)
        worker = min(range(workers), key=free.__getitem__)
        start = max(at, free[worker])
        free[worker] = start + by_key[key].work_hours
        slots[key] = Slot(start, free[worker] + by_key[key].wait_hours)
        for other, left in waiting.items():
            if key in left:
                left.discard(key)
                if not left:
                    merged = max(
                        slots[blocker].finish
                        for blocker in by_key[other].blockers
                        if blocker in slots
                    )
                    heapq.heappush(ready, (merged, order[other], other))
    if len(slots) < len(tasks):
        cycle = _cycle(by_key, set(by_key) - set(slots))
        raise ValueError(
            f"The issues block each other in a cycle: {' -> '.join(cycle)}. "
            "Remove one of the links to estimate them."
        )
    return slots


def longest_chain(tasks: Sequence[Task], slots: Mapping[str, Slot]) -> list[str]:
    """The blocked chain that ends with the last merge, first blocker first.

    From the issue that merges last, it follows the blocker that merged last,
    so the chain is the one that holds the finish back.
    """
    if not slots:
        return []
    by_key = {task.key: task for task in tasks}
    key = max(slots, key=lambda name: slots[name].finish)
    chain = [key]
    while blockers := [b for b in by_key[key].blockers if b in slots]:
        key = max(blockers, key=lambda name: slots[name].finish)
        chain.append(key)
    return chain[::-1]
