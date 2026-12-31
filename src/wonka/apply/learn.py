"""Lessons from published or merged work: what blocked it, and what reviewers caught."""

from __future__ import annotations

import logging
from collections.abc import Sequence

from wonka import prompts
from wonka.agent import complete
from wonka.apply.ci_review import checks_text
from wonka.apply.comments import comments_text
from wonka.apply.work import Work
from wonka.git import Comment, Repository, Terms
from wonka.lessons import MAX_LESSONS, Compilation
from wonka.models import ModelFactory
from wonka.output import print_warning
from wonka.settings import keeps_lessons, model_settings
from wonka.workspace.audit import audit_log, deciding_runs
from wonka.workspace.issue import IssueLog, IssueWorkspace
from wonka.workspace.log import LearnedLesson, LessonKind, Log, Round, Run
from wonka.workspace.usage import record_usage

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
_MERGED = (
    "None of these runs published: they stopped unfinished, and a person "
    "finished the work and merged its pull request. The audit log does not show "
    "what the person changed, so learn only from what blocked the runs and what "
    "got a later round past it."
)
logger = logging.getLogger(__name__)


def _unpublished(runs: Sequence[Run], end: int) -> list[Run]:
    """The runs before `end` back to the last published one, which they follow."""
    start = end
    while start > 0 and runs[start - 1]["outcome"] != "published":
        start -= 1
    return list(runs[start:end])


def _unlearned(runs: Sequence[Run]) -> list[Run]:
    """The run that just published and the unpublished runs right before it.

    A run that failed taught nothing on its own, since nothing fixed what
    blocked it; the run that publishes after it shows what did.
    """
    return [*_unpublished(runs, len(runs) - 1), runs[-1]]


def _teaches_implement(runs: Sequence[Run]) -> bool:
    """Whether failed CI checks or a blocked round show something to avoid."""
    return any(
        run.get("ci_failures") or any(map(_blocked, run["rounds"])) for run in runs
    )


def _blocked(entry: Round) -> bool:
    """Whether the tests or the review stopped a round."""
    tests, review = entry["tests"], entry["review"]
    failed = tests is not None and tests["exit_code"] != 0
    return failed or (review is not None and not review["passed"])


def _people(work: Work) -> list[Comment]:
    """The comments of the run that people wrote; bots' teach no lessons."""
    return [comment for comment in work.comments if not comment.bot]


def _request(work: Work, kind: LessonKind, runs: list[Run], merged: bool) -> str:
    pieces = [
        _KINDS[kind],
        _MERGED if merged else "",
        work.lessons.section(kind) or "No lessons of this kind were learned yet.",
        work.guidelines,
    ]
    if kind == "review":
        pieces.append(
            "Review comments people left on the pull request:\n"
            + comments_text(_people(work), quoted=False)
        )
    elif work.checks:
        pieces.append(
            "CI checks that failed on the pull request:\n" + checks_text(work.checks)
        )
    log: Log = {**work.log.data, "runs": runs}
    pieces.append(prompts.fence("audit_log", audit_log(log)))
    return prompts.join(pieces)


def _compile(work: Work, compilation: Compilation) -> None:
    """Compile a file's older lessons to make room, keeping what they say."""
    pieces = [
        _KINDS[compilation.kind],
        "Older lessons to compile, into at most "
        f"{compilation.limit}:\n"
        + prompts.fence(
            "lessons", "\n".join(work.lessons.texts(compilation.lessons)), kind="older"
        ),
        "Lessons that stay as they are:\n"
        + prompts.fence(
            "lessons", "\n".join(work.lessons.texts(compilation.kept)), kind="kept"
        ),
        work.guidelines,
    ]
    with work.model_call("lessons") as call:
        text, call["usage"] = complete(
            model=ModelFactory.create(work.models["lessons"]),
            system_prompt=prompts.load("compile_lessons.md", terms=work.terms),
            request=prompts.join(pieces),
        )
    compiled = work.lessons.compile(compilation, text)
    name = work.lessons.name(compilation.kind)
    if not compiled:
        logger.warning("Could not compile the older entries of %s", name)
        return
    logger.info(
        "Compiled %d older entries of %s into %d and archived the originals",
        len(compilation.lessons),
        name,
        len(compiled),
    )
    for lesson in compiled:
        logger.debug("lessons: %s", lesson)


def _learn(
    work: Work, kind: LessonKind, runs: list[Run], merged: bool
) -> list[LearnedLesson]:
    """Learn one kind of lessons from `runs`, logging each that was added."""
    compilation = work.lessons.compilation(kind)
    if compilation is not None:
        _compile(work, compilation)
    if work.lessons.full(kind):
        print_warning(
            f"Wonka holds {MAX_LESSONS} of {work.lessons.name(kind)} and could "
            "not compile them, so it learns no new ones until a compilation "
            "succeeds."
        )
        return []
    with work.model_call("lessons") as call:
        text, call["usage"] = complete(
            model=ModelFactory.create(work.models["lessons"]),
            system_prompt=prompts.load("lessons.md", terms=work.terms),
            request=_request(work, kind, runs, merged),
        )
    lessons = work.lessons.add(kind, text, work.workspace.issue)
    if lessons:
        logger.info(
            "Added %d learned %s to %s",
            len(lessons),
            "lesson" if len(lessons) == 1 else "lessons",
            work.lessons.name(kind),
        )
    for lesson in lessons:
        logger.debug("lessons: %s", lesson)
    return [{"kind": kind, "lesson": lesson} for lesson in lessons]


def learn(work: Work) -> None:
    """Learn from what went wrong before the run published, if anything did.

    Rounds stopped by the tests or the review, and failed CI checks, teach
    implement lessons. Review comments that asked for a change show what the
    review missed, and teach review lessons. Each lesson learned is logged
    and kept in the run's log. With `[retention]` `lessons` false, nothing is
    learned or compiled.
    """
    if not keeps_lessons():
        return
    runs = _unlearned(work.log.data["runs"])
    kinds: list[LessonKind] = []
    if _teaches_implement(runs):
        kinds.append("implement")
    if _people(work):
        kinds.append("review")
    learned = [
        lesson for kind in kinds for lesson in _learn(work, kind, runs, merged=False)
    ]
    if learned:
        work.log.data["runs"][-1]["lessons"] = learned
        work.log.save()


def learn_merged(workspace: IssueWorkspace, log: IssueLog, terms: Terms) -> bool:
    """Learn implement lessons from unfinished work once its pull request merged.

    `learn` sees only work that published, so the runs since the last
    published one teach nothing until a person decides their fate. They are
    learned from once: `merged_lessons` records it, even when none was
    learned. Returns False when learning failed, so a later call tries again.
    With `[retention]` `lessons` false, there is nothing to learn.
    """
    if "merged_lessons" in log.data or not keeps_lessons():
        return True
    runs = log.data.get("runs", [])
    deciding = deciding_runs(runs)
    if not deciding or deciding[-1]["outcome"] == "published":
        return True
    unpublished = _unpublished(runs, len(runs))
    learned: list[LearnedLesson] = []
    if _teaches_implement(unpublished):
        plan = workspace.store.plan(workspace.issue) or ""
        work = Work(
            repository=Repository(workspace.repository),
            workspace=workspace,
            log=log,
            plan=plan,
            comments=(),
            checks=(),
            models=model_settings(),
            cancelled=lambda: False,
            terms=terms,
        )
        try:
            learned = _learn(work, "implement", unpublished, merged=True)
        except Exception as error:  # a failed lesson must not stop the command
            print_warning(
                "Could not learn from the merged pull request's unfinished runs: "
                f"{error or type(error).__name__}",
                workspace.root,
            )
            return False
        finally:
            record_usage(workspace, log.data)
    log.set(merged_lessons=learned)
    return True
