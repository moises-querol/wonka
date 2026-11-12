from __future__ import annotations

import fcntl
import multiprocessing
import os
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from wonka.workspace.issue import IssueWorkspace
from wonka.workspace.lock import lock_held

if TYPE_CHECKING:
    from multiprocessing.queues import Queue
    from multiprocessing.synchronize import Event


def test_lock_is_released_after_use(tmp_path: Path) -> None:
    workspace = IssueWorkspace(tmp_path / "issue")

    with workspace.lock():
        assert (workspace.root / "run.lock").read_text() == str(os.getpid())

    assert not (workspace.root / "run.lock").exists()


def test_lock_enters_despite_an_empty_lock_file(tmp_path: Path) -> None:
    """An empty lock file is a leftover, not another process's claim."""
    workspace = IssueWorkspace(tmp_path / "issue")
    workspace.root.mkdir()
    (workspace.root / "run.lock").touch()

    with workspace.lock():
        recorded = (workspace.root / "run.lock").read_text(encoding="utf-8")
        assert recorded == str(os.getpid())


def test_lock_refuses_a_second_holder(tmp_path: Path) -> None:
    workspace = IssueWorkspace(tmp_path)

    with (
        workspace.lock(),
        pytest.raises(ValueError, match=rf"Another wonka process \({os.getpid()}\)"),
        workspace.lock(),
    ):
        pass

    assert not (workspace.root / "run.lock").exists()


def test_lock_names_no_holder_it_cannot_read(tmp_path: Path) -> None:
    """A holder writes its pid after the flock, so a refuser may find none."""
    descriptor = os.open(tmp_path / "run.lock", os.O_CREAT | os.O_WRONLY)
    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        with (
            pytest.raises(ValueError, match="Another wonka process") as refused,
            IssueWorkspace(tmp_path).lock(),
        ):
            pass
    finally:
        os.close(descriptor)

    assert str(refused.value) == "Another wonka process is working on this issue."


@pytest.fixture
def leftover_lock(tmp_path: Path) -> None:
    """Leave a lock file, with no flock on it, as a dead holder would."""
    (tmp_path / "run.lock").write_text("12345", encoding="utf-8")


@pytest.mark.usefixtures("leftover_lock")
def test_lock_left_by_a_dead_process_is_taken_over(tmp_path: Path) -> None:
    workspace = IssueWorkspace(tmp_path)

    with workspace.lock():
        assert (tmp_path / "run.lock").read_text() == str(os.getpid())


# How long a racer waits for the others, so a process that died fails the test.
_RACE_TIMEOUT_SECONDS = 30
# How many processes race for one lock.
_RACERS = 3


def _race_for_lock(
    root: str, start: Event, release: Event, outcomes: Queue[str]
) -> None:
    """Try to hold an issue's lock once every process starts, then say how it went.

    A process that enters keeps the lock until `release`, so the others attempt
    it while it is held, as the commands of a real race do.
    """
    start.wait(_RACE_TIMEOUT_SECONDS)
    try:
        with IssueWorkspace(Path(root)).lock():
            outcomes.put("entered")
            release.wait(_RACE_TIMEOUT_SECONDS)
    except ValueError:
        outcomes.put("refused")


@pytest.mark.parametrize("leftover", [True, False], ids=["stale lock", "no lock"])
def test_exactly_one_process_enters_a_lock_they_all_race_for(
    tmp_path: Path, leftover: bool
) -> None:
    folder = tmp_path / "issue"
    folder.mkdir()
    if leftover:
        (folder / "run.lock").write_text("12345", encoding="utf-8")
    context = multiprocessing.get_context("spawn")
    start, release, outcomes = context.Event(), context.Event(), context.Queue()
    racers = [
        context.Process(
            target=_race_for_lock,
            args=(str(folder), start, release, outcomes),
            daemon=True,
        )
        for _ in range(_RACERS)
    ]

    for racer in racers:
        racer.start()
    start.set()
    results = [outcomes.get(timeout=_RACE_TIMEOUT_SECONDS) for _ in racers]
    release.set()
    for racer in racers:
        racer.join(_RACE_TIMEOUT_SECONDS)

    assert sorted(results) == ["entered", *["refused"] * (_RACERS - 1)]
    assert [racer.exitcode for racer in racers] == [0] * _RACERS
    assert not (folder / "run.lock").exists()


def test_lock_held_is_true_while_its_process_runs(tmp_path: Path) -> None:
    workspace = IssueWorkspace(tmp_path)

    with workspace.lock():
        assert lock_held(tmp_path) is True

    assert lock_held(tmp_path) is False


@pytest.mark.usefixtures("leftover_lock")
def test_lock_held_is_false_for_a_process_that_died(tmp_path: Path) -> None:
    assert lock_held(tmp_path) is False


@pytest.mark.parametrize("contents", [None, "", "not a process"])
def test_lock_held_is_false_for_a_file_no_process_holds(
    tmp_path: Path, contents: str | None
) -> None:
    if contents is not None:
        (tmp_path / "run.lock").write_text(contents, encoding="utf-8")

    assert lock_held(tmp_path) is False
