"""Rounds of implementing, testing, and reviewing one plan."""

from __future__ import annotations

import logging
import subprocess
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from langchain_core.messages import BaseMessage

from wonka import prompts
from wonka.agent import (
    AgentProgress,
    StepLimitError,
    combined_usage,
    complete,
    transcript,
)
from wonka.apply.ci_review import checks_text
from wonka.apply.comments import comments_text
from wonka.apply.issues import issue_tool
from wonka.apply.merge_queue import describe
from wonka.apply.rebase import reviewed_update
from wonka.apply.review import MAX_DIFF_CHARS, judged, review, tree_section, words
from wonka.apply.work import Work
from wonka.environment import run_tests as run_test_suite
from wonka.git import GitError
from wonka.models import ModelFactory
from wonka.redact import log_tail
from wonka.settings import agent_timeout, command_timeout, max_rounds
from wonka.toolchain import Toolchain
from wonka.tools import refused_writes, repository_tools
from wonka.workspace.issue import record_times
from wonka.workspace.log import Criterion, Review, Round, Run, Tests

STEP_LIMIT = "The round ended at its step or time limit."
# The `input` of the round that checks resolved conflicts with no agent.
CONFLICTS_CHECK = "conflicts_check"
# The `input` of the round that checks work the merge queue removed, with no agent.
MERGE_QUEUE_CHECK = "merge_queue_check"
# How many reviewed rounds of a run may leave one criterion unmet.
MAX_UNMET_ROUNDS = 3
_NO_REPORT = (
    "The round ended at its step or time limit before the agent wrote its report."
)
_MAX_TRANSCRIPT_CHARS = 40000
logger = logging.getLogger(__name__)
_REASONS = {
    "plan": "Implement the plan below in the repository.",
    "resume": (
        "Earlier work on this plan did not finish. Continue from the "
        "repository's current state; do not start over. The audit log shows "
        "what was done and what still failed."
    ),
    "plan_updated": (
        "The plan changed after the work already in the repository. Bring the "
        "repository in line with the plan below."
    ),
    "pr_comments": (
        "The plan is implemented and its pull request is in review. Address the "
        "review comments below and change nothing else."
    ),
    "ci_failures": (
        "The plan is implemented and its pull request is open, but CI checks "
        "fail on it. Fix the failures below and change nothing else. When one "
        "cannot be fixed in the repository's code, such as a broken workflow, "
        "leave it and say so in your report."
    ),
    "conflicts": (
        "The plan is implemented and its pull request is open. The branch was "
        "just brought up to date with the base branch and its conflicts "
        "resolved; the audit log shows how, and the last round in it shows what "
        "then failed. Fix what resolving them broke, so the work still does "
        "what the plan says, and change nothing else."
    ),
    "merge_queue": (
        "The plan is implemented and its pull request was in the base branch's "
        "merge queue, which ran its checks on the pull request merged into the "
        "latest base branch and removed it for the reason below. The branch was "
        "just brought up to date with the base branch, and the last round in the "
        "audit log shows what then failed. Fix that, so the work passes merged "
        "into the base branch, and change nothing else."
    ),
    "test_failures": (
        "The full test suite fails after the previous round. Fix the failures; "
        "their output is in the last round of the audit log."
    ),
    "review_failures": (
        "The review of the previous round found acceptance criteria unmet. "
        "Complete them; the verdicts are in the last round of the audit log."
    ),
    "no_change": (
        "The previous round changed no file. Make the plan's changes now with "
        "the tools that write files; a plan or a description of the changes "
        "does not change the repository. When a change cannot be made, say "
        "why in your report."
    ),
}


def _request(work: Work, reason: str) -> str:
    """Describe one round of work: why it runs, the plan, and what happened."""
    base = work.repository.base_branch()
    pieces = [
        _REASONS[reason],
        f"The base branch, which the pull request targets, is {base}.",
        prompts.fence("plan", work.plan),
    ]
    if work.comments:
        pieces.append(f"Review comments to address:\n{comments_text(work.comments)}")
    if work.checks:
        pieces.append(
            "CI checks that fail on the pull request, to fix as well:\n"
            f"{checks_text(work.checks)}"
        )
    removal = work.log.data["runs"][-1].get("merge_queue_removal")
    if removal:
        pieces.append(f"The merge queue removed the pull request: {describe(removal)}.")
    changed_files = work.repository.changed_files()
    if changed_files:
        pieces.append(
            f"Files already changed against {base}:\n"
            + prompts.file_list(changed_files)
        )
    pieces.append(work.submodules)
    pieces.append(work.guidelines)
    pieces.append(work.lessons.section("implement", "review"))
    pieces.append(work.history())
    return prompts.join(pieces)


def _implement(work: Work, reason: str) -> tuple[Round, bool]:
    """Run the implementation agent for one round.

    Returns the round's log entry, and whether the agent reached its step or
    time limit before it finished.
    """
    request = _request(work, reason)
    entry = work.log.begin_round(reason)
    entry["model"] = work.models["implement"].label
    cut_short = False
    try:
        tools = [
            *repository_tools(work.repository.path, work.toolchains, command_timeout()),
            issue_tool(work),
        ]
        report = work.run_agent("implement", "implementation", request, entry, tools)
    except StepLimitError as error:
        # The round's changes are kept; the tests decide what happens next.
        report = _step_limit_report(work, error.messages, entry)
        cut_short = True
    entry["report"] = report
    work.log.save()
    return entry, cut_short


def _step_limit_report(
    work: Work, conversation: Sequence[BaseMessage], entry: Round
) -> str:
    """Ask the implementation model, without tools, what the cut-short round did.

    Its answer follows `STEP_LIMIT`, and its tokens join the round's. Without a
    conversation, an answer, or a successful call, the report says only that
    the agent wrote none.
    """
    history = transcript(conversation, _MAX_TRANSCRIPT_CHARS)
    if not history:
        return _NO_REPORT
    request = "\n\n".join(
        [prompts.fence("plan", work.plan), prompts.fence("transcript", history)]
    )
    try:
        answer, usage = complete(
            model=ModelFactory.create(work.models["implement"]),
            system_prompt=prompts.load("step_report.md", terms=work.terms),
            request=request,
        )
    except Exception as error:  # the round goes on without the summary
        logger.debug("implementation: no report at the step or time limit: %s", error)
        return _NO_REPORT
    entry["usage"] = combined_usage(entry.get("usage", {}), usage)
    work.log.save()
    answer = answer.strip()
    return f"{STEP_LIMIT}\n\n{answer}" if answer else _NO_REPORT


def run_tests(work: Work, entry: Round | Run) -> Tests:
    """Run every toolchain's checks, its full tests and type check, into the entry.

    A folder whose lock file appeared since the last install is installed
    first. The tests fail when any check does, with the first failing exit
    code, and only then is the end of each failing output kept, under its
    command and folder when more than one check runs. Tests that
    leave a protected path changed raise `ProtectedChangeError`, whatever
    their outcome.
    """
    tests: Tests = {"exit_code": None, "output_tail": ""}
    entry["tests"] = tests
    with record_times(tests, work.log.save):
        work.install()
        tested = [
            (toolchain, check)
            for toolchain in work.toolchains
            for check in toolchain.checks
        ]
        failures: list[str] = []
        exit_code = 0
        for toolchain, test in tested:
            command = f"{test}{toolchain.place}"
            try:
                result = _run_check(work, toolchain, test)
            except subprocess.TimeoutExpired:
                work.repository.check_protected(committed=False)
                logger.debug("tests: %s timed out", command)
                tests["output_tail"] = (
                    f"{command} did not finish within {command_timeout()} seconds."
                )
                return tests
            output = f"{result.stdout}{result.stderr}"
            logger.debug(
                "tests: %s exit code %d; %s",
                command,
                result.returncode,
                (output.strip().splitlines() or ["no output"])[-1],
            )
            if result.returncode:
                exit_code = exit_code or result.returncode
                heading = f"$ {command}\n" if len(tested) > 1 else ""
                failures.append(f"{heading}{log_tail(output)}")
        work.repository.check_protected(committed=False)
        tests["exit_code"] = exit_code
        tests["output_tail"] = "\n\n".join(failures)
    return tests


def _run_check(
    work: Work, toolchain: Toolchain, check: str
) -> subprocess.CompletedProcess[str]:
    """Run one check; a type check's own files, such as .tsbuildinfo, are removed.

    The work is committed after the checks, and what a type check writes is
    not part of it. A protected path it changed stops the run first, as any
    check's does, rather than being undone.
    """
    repository = work.repository
    if check != toolchain.typecheck:
        return run_test_suite(repository.path, toolchain, check, command_timeout())
    before = repository.dirty_files()
    try:
        return run_test_suite(repository.path, toolchain, check, command_timeout())
    finally:
        repository.check_protected(committed=False)
        repository.restore(repository.dirty_files() - before)


def _review(
    work: Work,
    entry: Round,
    reviewed: Sequence[Criterion] | None,
    update: str | None,
) -> list[Criterion]:
    """Run the review agent, keep its verdicts in an entry, return them."""
    model = work.models["review"]
    outcome: Review = {
        "model": model.label,
        "settings": model.logged,
        "max_steps": model.max_agent_steps,
        "passed": False,
        "criteria": [],
        "tool_calls": [],
        "usage": {},
    }
    entry["review"] = outcome

    def progress(update: AgentProgress) -> None:
        work.record(outcome, update)

    with record_times(outcome, work.log.save):
        verdicts = review(
            model=ModelFactory.create(model),
            repository=work.repository,
            plan=work.plan,
            guidelines=work.guidelines,
            lessons=work.lessons.section("review"),
            history=work.history(),
            max_steps=model.max_agent_steps,
            max_seconds=agent_timeout(),
            on_progress=progress,
            reviewed=reviewed,
            update=update,
            terms=work.terms,
        )
    unmet = [verdict for verdict in verdicts if not verdict["met"]]
    logger.debug(
        "review: %d of %d criteria met", len(verdicts) - len(unmet), len(verdicts)
    )
    for verdict in unmet:
        logger.debug(
            "review: UNMET: %s (%s)", verdict["criterion"], verdict["evidence"]
        )
    outcome["criteria"] = verdicts
    outcome["passed"] = not unmet
    if unmet:
        work.log.data.pop("reviewed", None)
    else:
        work.log.set(
            reviewed={
                "tree": work.repository.working_tree(),
                "plan_sha256": work.log.data.get("plan_sha256", ""),
            }
        )
    return verdicts


def _reuse_review(work: Work, entry: Round, reviewed: Sequence[Criterion]) -> None:
    """Keep the verdicts of the review that passed these same files and plan."""
    model = work.models["review"]
    outcome: Review = {
        "model": model.label,
        "settings": model.logged,
        "passed": True,
        "reused": True,
        "criteria": list(reviewed),
        "tool_calls": [],
        "usage": {},
    }
    entry["review"] = outcome
    with record_times(outcome, work.log.save):
        logger.debug("review: reused, since no file changed since it passed")


def _earlier_review(work: Work, tree: str) -> tuple[list[Criterion], str] | None:
    """Return the verdicts to keep for unchanged work, and what changed since.

    What changed is empty when the files are the ones the review passed, and
    otherwise what moving onto the base branch brought. Returns None when the
    work needs the full review: the latest review did not pass, the plan changed
    since, or the changes are too long to show whole.
    """
    earlier = work.log.data.get("reviewed")
    criteria = work.log.data.get("criteria", [])
    if (
        earlier is None
        or earlier["plan_sha256"] != work.log.data.get("plan_sha256")
        or not (criteria and all(verdict["met"] for verdict in criteria))
    ):
        return None
    if earlier["tree"] == tree:
        return criteria, ""
    try:
        diff = work.repository.tree_diff(earlier["tree"], tree)
    except GitError:
        logger.debug("review: the reviewed files are gone; reviewing it all")
        return None
    return None if len(diff) > MAX_DIFF_CHARS else (criteria, tree_section(diff))


def test_and_review(
    work: Work,
    entry: Round,
    reviewed: Sequence[Criterion] | None,
    update: str | None,
) -> tuple[Tests, list[Criterion]]:
    """Run the full test suite, then the review when it passes.

    Returns the tests' result and the unmet criteria.
    A failing suite starts the next round whatever the review would say, so
    the review runs only on a passing one; otherwise the round keeps no review
    and no criterion is returned. `reviewed` narrows the review to a refactor
    of work with those verdicts, or with `update` to an update of it, as
    `review` says. An empty `update` means no file changed, so they are kept
    with no review at all.
    """
    work.log.set(status="testing")
    result = run_tests(work, entry)
    if result["exit_code"] != 0:
        return result, []
    if reviewed is not None and update == "":
        _reuse_review(work, entry, reviewed)
        return result, []
    work.log.set(status="reviewing")
    verdicts = _review(work, entry, reviewed, update)
    work.log.set(criteria=verdicts)
    return result, [verdict for verdict in verdicts if not verdict["met"]]


def unfinished_failure(
    tests: Tests, unmet: Sequence[Criterion], conflicts: Sequence[str] = ()
) -> str | None:
    """Say what still fails after the tests and review, or None when nothing does.

    An unmet criterion among `conflicts` is one the issue or a trusted comment
    contradicts, so it is told apart from work still to do.
    """
    if tests["exit_code"] != 0:
        return f"The tests still fail:\n{tests['output_tail']}"
    if not unmet:
        return None
    contradicted = [
        verdict
        for verdict in unmet
        if any(words(text) in words(verdict["criterion"]) for text in conflicts)
    ]
    todo = [verdict for verdict in unmet if verdict not in contradicted]
    parts = []
    if todo:
        listing = "\n".join(f"- {verdict['criterion']}" for verdict in todo)
        parts.append(f"Acceptance criteria are still unmet:\n{listing}")
    if contradicted:
        listing = "\n".join(f"- {verdict['criterion']}" for verdict in contradicted)
        parts.append(
            "The plan disagrees with the issue or a trusted comment on these "
            f"criteria, so more work will not settle them:\n{listing}\n"
            "Comment `/wonka plan` on the issue to plan it again."
        )
    return "\n\n".join(parts)


@dataclass(frozen=True)
class Unfinished:
    """What still fails when the rounds end without passing.

    `stalled` says more rounds would most likely fail the same way: the last
    changed no file, or the same failure keeps coming back.
    """

    failure: str
    stalled: bool = False


def run_rounds(work: Work, trigger: str) -> Unfinished | None:
    """Implement, test, and review until everything passes or the work stalls.

    Every agent starts a new conversation and receives the audit log, so it
    knows what earlier rounds and runs did. Returns None on success, otherwise
    what still fails. The rounds end early when one criterion is unmet in
    `MAX_UNMET_ROUNDS` rounds, or when a failed round tried again to change a
    workflow file, which the tools refuse. A round that changes no file and
    does not pass ends them too, as do the rounds running out. Once a run, such
    a round gets one more round instead: one cut short at its step or time
    limit starts from its report, and any other is told it changed nothing.
    Raises `CancelledError` before a round once a person asked to end the run.

    When no agent of this run changed a file, the tests still run but the review
    that passed this plan is kept, or only what moved since it is reviewed, as
    `_earlier_review` says.

    After resolved conflicts, the tests and review run first, as a round no
    agent works in and that does not count against the limit: the agents are
    needed only if the update broke something. Work that already passed review
    is reviewed only on what the update changed, as `reviewed_update` says.
    Work the merge queue removed gets the same first round, reviewed as
    `_earlier_review` says, so the agents run only when it fails on the
    updated base branch.
    """
    conflicts = work.log.data.get("criteria_conflicts", [])
    if trigger in ("conflicts", "merge_queue"):
        work.check_cancelled()
        work.check_budget()
        if trigger == "conflicts":
            checked = work.log.begin_round(CONFLICTS_CHECK, by_agent=False)
            earlier = reviewed_update(work)
        else:
            checked = work.log.begin_round(MERGE_QUEUE_CHECK, by_agent=False)
            earlier = _earlier_review(work, work.repository.working_tree())
        reviewed, update = earlier or (None, None)
        tests, unmet = test_and_review(work, checked, reviewed, update)
        if unfinished_failure(tests, unmet, conflicts) is None:
            return None
    reason = trigger
    failure = ""
    another_chance = True
    unmet_rounds: Counter[str] = Counter()
    refused: set[str] = set()
    started = work.repository.working_tree()
    for left in reversed(range(max_rounds())):
        work.check_cancelled()
        work.check_budget()
        before = work.repository.working_tree()
        entry, cut_short = _implement(work, reason)
        after = work.repository.working_tree()
        stalled = after == before
        earlier = (
            None if cut_short or after != started else _earlier_review(work, after)
        )
        tests, unmet = test_and_review(work, entry, *(earlier or (None, None)))
        work.check_cancelled()
        failure = unfinished_failure(tests, unmet, conflicts)
        if failure is None:
            return None
        reason = "test_failures" if tests["exit_code"] != 0 else "review_failures"
        unmet_rounds.update(
            {words(verdict["criterion"]) for verdict in unmet if judged(verdict)}
        )
        tried = refused_writes(entry["tool_calls"], work.repository.submodules())
        if unmet and (
            tried & refused or max(unmet_rounds.values(), default=0) >= MAX_UNMET_ROUNDS
        ):
            logger.info(
                "Stopped after round %d because the same failure came back",
                entry["round"],
            )
            return Unfinished(failure, stalled=True)
        refused |= tried
        if stalled and another_chance:
            another_chance = False
            if cut_short and left:
                logger.info(
                    "Round %d reached its step or time limit before it changed a "
                    "file, so the next round will start from its report",
                    entry["round"],
                )
            elif left:
                reason = "no_change"
                logger.info(
                    "Round %d changed no file, so one more round will run",
                    entry["round"],
                )
        elif stalled:
            logger.debug(
                "Stopped after round %d because it changed no file", entry["round"]
            )
            return Unfinished(failure, stalled=True)
    return Unfinished(failure)
