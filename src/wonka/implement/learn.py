"""Lessons from a published run: what blocked it, and what reviewers caught."""

from __future__ import annotations

import logging
import sys
from collections.abc import Sequence

from wonka import prompts
from wonka.agent import complete
from wonka.implement.ci_review import checks_text
from wonka.implement.comments import comments_text
from wonka.implement.work import Work
from wonka.lessons import MAX_LESSONS
from wonka.models import ModelFactory
from wonka.workspace import LearnedLesson, LessonKind, Log, Round, Run, audit_log

_KINDS: dict[LessonKind, str] = {
    "implement": (
        "Write implement lessons. They guide the agents that plan, write, and "
        "refactor the code, so that the next issue is not blocked the same way."
    ),
    "review": (
        "Write review lessons. They guide the review agent, which checks every "
        "change before it is published, so that it catches what these review "
        "comments caught."
    ),
}
logger = logging.getLogger(__name__)


def _unlearned(runs: Sequence[Run]) -> list[Run]:
    """The run that just published and the unpublished runs right before it.

    A run that failed taught nothing on its own, since nothing fixed what
    blocked it; the run that publishes after it shows what did.
    """
    start = len(runs) - 1
    while start > 0 and runs[start - 1]["outcome"] != "published":
        start -= 1
    return list(runs[start:])


def _blocked(entry: Round) -> bool:
    """Whether the tests or the review stopped a round."""
    tests, review = entry["tests"], entry["review"]
    failed = tests is not None and tests["exit_code"] != 0
    return failed or (review is not None and not review["passed"])


def _request(work: Work, kind: LessonKind, runs: list[Run]) -> str:
    pieces = [
        _KINDS[kind],
        work.lessons.section(kind) or "No lessons of this kind were learned yet.",
        work.guidelines,
    ]
    if kind == "review":
        pieces.append(
            "Review comments people left on the pull request:\n"
            + comments_text(work.comments)
        )
    elif work.checks:
        pieces.append(
            "CI checks that failed on the pull request:\n" + checks_text(work.checks)
        )
    log: Log = {**work.log.data, "runs": runs}
    pieces.append(prompts.fence("audit_log", audit_log(log)))
    return "\n\n".join(pieces)


def _learn(work: Work, kind: LessonKind, runs: list[Run]) -> list[str]:
    if work.lessons.full(kind):
        print(
            f"{work.lessons.path(kind)} holds {MAX_LESSONS} lessons; delete some "
            "so Wonka can learn new ones.",
            file=sys.stderr,
        )
        return []
    text, usage = complete(
        model=ModelFactory.create(work.models["lessons"]),
        system_prompt=prompts.load("lessons.md"),
        request=_request(work, kind, runs),
    )
    work.record_model_call("lessons", usage)
    return work.lessons.add(kind, text, work.log.data["issue"]["number"])


def learn(work: Work) -> None:
    """Learn from what went wrong before the run published, if anything did.

    Rounds stopped by the tests or the review, and failed CI checks, teach
    implement lessons. Review comments that asked for a change show what the
    review missed, and teach review lessons. Each lesson learned is logged
    and kept in the run's log.
    """
    runs = _unlearned(work.log.data["runs"])
    kinds: list[LessonKind] = []
    if any(run.get("ci_failures") or any(map(_blocked, run["rounds"])) for run in runs):
        kinds.append("implement")
    if work.comments:
        kinds.append("review")
    learned: list[LearnedLesson] = []
    for kind in kinds:
        lessons = _learn(work, kind, runs)
        if lessons:
            logger.info(
                "lessons: learned %d, added to %s",
                len(lessons),
                work.lessons.path(kind),
            )
        for lesson in lessons:
            logger.debug("lessons: %s", lesson)
            learned.append({"kind": kind, "lesson": lesson})
    if learned:
        work.log.data["runs"][-1]["lessons"] = learned
        work.log.save()
