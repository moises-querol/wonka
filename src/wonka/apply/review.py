"""Review of the changes against the plan's acceptance criteria."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence

from langchain.tools import tool
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage

from wonka import prompts
from wonka.agent import (
    AgentProgress,
    StepLimitError,
    combined_usage,
    run_agent,
    transcript,
)
from wonka.git import Repository, Terms
from wonka.plan.sections import acceptance_criteria
from wonka.tools import reading_tools
from wonka.workspace.log import Criterion

MAX_DIFF_CHARS = 60_000
# What a second review gets of the first, cut short: its latest turns, ~10K tokens.
MAX_TRANSCRIPT_CHARS = 40_000
# The criteria below are quoted exactly in review.md.
SECURITY_CRITERION = "The changes follow Wonka's security rules"
# Judged on the diff; one that does not apply to it is recorded as met, saying why.
DIFF_CRITERIA = (
    "Each change to persisted data has its migration",
    "Each new query stays fast as the data grows",
    "The changes add no magic numbers",
)
# Required of every review besides the plan's own criteria.
STANDING_CRITERIA = (SECURITY_CRITERION, *DIFF_CRITERIA)
# Recorded besides them when the repository has review lessons.
LESSONS_CRITERION = "The changes follow the repository's review lessons"
# Recorded besides them when the repository has guidelines of its own.
GUIDELINES_CRITERION = "The changes follow the repository's guidelines"
# Stand in for verdicts a review did not record, so they say nothing of the work.
_UNFINISHED_CRITERION = "Every acceptance criterion has a verdict"
_NO_VERDICT = "The review recorded no verdict on this criterion."


def diff_section(repository: Repository) -> str:
    """The branch's changes against the base branch, as a request section."""
    return f"Changes against {repository.base_branch()}:\n" + prompts.fence(
        "diff", repository.diff()[:MAX_DIFF_CHARS]
    )


def _refactor_sections(
    repository: Repository, plan: str, reviewed: Sequence[Criterion]
) -> list[str]:
    """What the review of a refactor needs besides the guidelines and lessons."""
    return [
        "A refactor changed work that already passed review. The diff below "
        "holds only the refactor's changes.",
        prompts.fence("earlier_verdicts", json.dumps(list(reviewed), indent=1)),
        prompts.fence("plan", plan),
        "Changes the refactor made:\n"
        + prompts.fence("diff", repository.uncommitted_diff()[:MAX_DIFF_CHARS]),
    ]


def update_section(
    repository: Repository, files: Sequence[str], before: str | None
) -> str:
    """What an update changed, as a request section.

    `before` is the branch's head before a rebase, whose effect on each of the
    branch's commits the section shows; a merge has none to compare.
    """
    sections = []
    if before is not None:
        sections.append(
            "How the rebase changed the branch's commits, from `git range-diff`:\n"
            + prompts.fence("diff", repository.range_diff(before)[:MAX_DIFF_CHARS])
        )
    sections.append(
        f"The files that conflicted, against {repository.base_branch()}:\n"
        + prompts.fence("diff", repository.diff(files)[:MAX_DIFF_CHARS])
    )
    return prompts.join(sections)


def tree_section(diff: str) -> str:
    """What changed since a review of the same plan, as a request section."""
    return "The files that changed since the review:\n" + prompts.fence("diff", diff)


def _update_sections(
    plan: str, reviewed: Sequence[Criterion], changes: str
) -> list[str]:
    """What the review of an update needs besides the guidelines and lessons."""
    return [
        "Work that already passed review was brought up to date with its base "
        "branch, and any conflicts resolved. The diffs below hold only what that "
        "changed.",
        prompts.fence("earlier_verdicts", json.dumps(list(reviewed), indent=1)),
        prompts.fence("plan", plan),
        changes,
    ]


def words(text: str) -> str:
    """Text reduced to its lowercase words, ignoring Markdown and punctuation.

    Each word is followed by a space and the first is preceded by one, so one
    result contains another only on whole words.
    """
    return "".join(f" {word}" for word in re.findall(r"\w+", text.casefold())) + " "


def judged(verdict: Criterion) -> bool:
    """Whether a verdict is the reviewer's, not one standing in for a missing one."""
    return (
        verdict["criterion"] != _UNFINISHED_CRITERION
        and verdict["evidence"] != _NO_VERDICT
    )


def _unfinished(evidence: str) -> Criterion:
    """An unmet verdict standing for the criteria a review did not get to."""
    return {
        "criterion": _UNFINISHED_CRITERION,
        "met": False,
        "evidence": evidence,
    }


def _missing(required: list[str], verdicts: list[Criterion]) -> list[str]:
    """The required criteria that no verdict quotes, however it formats them."""
    recorded = [words(verdict["criterion"]) for verdict in verdicts]
    return [
        criterion
        for criterion in required
        if not any(words(criterion) in quoted for quoted in recorded)
    ]


def review(
    *,
    model: BaseChatModel,
    repository: Repository,
    plan: str,
    guidelines: str,
    lessons: str,
    history: str,
    max_steps: int,
    max_seconds: int,
    on_progress: Callable[[AgentProgress], None],
    reviewed: Sequence[Criterion] | None = None,
    update: str | None = None,
    terms: Terms | None = None,
) -> list[Criterion]:
    """Ask the review agent for a verdict on every acceptance criterion.

    The review agent is separate from the implementation agent: it has its own
    model, prompt, and conversation, and can only read the repository. It
    reports through a tool, so the verdicts do not have to be parsed out of
    prose. `guidelines` and `lessons` are the request's sections of the
    repository's guidelines and review lessons, if any; each that is given is
    checked as one more criterion.

    A review that reaches its step or time limit is followed by one more, asked only
    for the criteria still without a verdict. It gets the first's transcript, so
    it need not search again for what the first found, in place of the audit
    log the first already used; `on_progress` then receives the tool calls and token
    usage of both. The verdicts are unfinished only when that one reaches its
    limit too.

    `reviewed` holds the verdicts of the work a refactor just changed: the
    review then gets the refactor's diff and those verdicts instead of the
    whole change and the audit log. With `update`, what an update changed, it
    gets that in place of the refactor's diff.
    """
    verdicts: list[Criterion] = []

    @tool
    def record_criterion(criterion: str, met: bool, evidence: str) -> str:
        """Record whether one acceptance criterion of the plan is met."""
        verdicts.append({"criterion": criterion, "met": met, "evidence": evidence})
        return "Recorded."

    required = [*acceptance_criteria(plan), *STANDING_CRITERIA]
    submodules = prompts.submodules(repository.submodules())
    if guidelines:
        required.append(GUIDELINES_CRITERION)
    if lessons:
        required.append(LESSONS_CRITERION)
    # Given to the first review only: a second one has the first's transcript.
    audit = ""
    if reviewed is None:
        sections = [
            prompts.fence("plan", plan),
            diff_section(repository),
            submodules,
            guidelines,
            lessons,
        ]
        audit = history
    else:
        sections = [
            *(
                _refactor_sections(repository, plan, reviewed)
                if update is None
                else _update_sections(plan, reviewed, update)
            ),
            submodules,
            guidelines,
            lessons,
        ]
    earlier = AgentProgress([], {})
    latest = earlier

    def progress(update: AgentProgress) -> None:
        nonlocal latest
        latest = AgentProgress(
            [*earlier.tool_calls, *update.tool_calls],
            combined_usage(earlier.usage, update.usage),
            update.limit,
            [*earlier.requests, *update.requests],
            earlier.retries + update.retries,
        )
        on_progress(latest)

    def run(request: str) -> Sequence[BaseMessage] | None:
        """Run the review agent once; return its conversation if it was cut short."""
        try:
            run_agent(
                name="review",
                model=model,
                system_prompt=prompts.load("review.md", terms=terms),
                tools=[*reading_tools(repository.path), record_criterion],
                request=request,
                max_steps=max_steps,
                max_seconds=max_seconds,
                on_progress=progress,
                # `rounds` logs the verdicts once the review ends.
                unlogged_tools={"record_criterion"},
            )
        except StepLimitError as error:
            return error.messages
        return None

    cut_short = run(prompts.join([*sections, audit]))
    finished = cut_short is None
    if cut_short is not None and (missing := _missing(required, verdicts)):
        earlier = latest
        remaining = "\n".join(f"- {criterion}" for criterion in missing)
        read = transcript(cut_short, MAX_TRANSCRIPT_CHARS)
        finished = (
            run(
                prompts.join(
                    [
                        "An earlier review reached its step or time limit after "
                        "recording verdicts on the other criteria. Record a verdict "
                        "on only these criteria, quoting each as written:\n"
                        f"{remaining}",
                        read
                        and "What the earlier review read and noted is in the "
                        "`<transcript>` tag. Go straight to the lines the "
                        "remaining verdicts need; do not search again for what it "
                        "found.\n"
                        + prompts.fence("transcript", read),
                        *sections,
                    ]
                )
            )
            is None
        )
    if not finished and _missing(required, verdicts):
        # Verdicts recorded so far do not cover every criterion, so the review
        # fails and the audit log says why.
        return [
            *verdicts,
            _unfinished(
                "The review reached its step or time limit twice before recording all "
                "of its verdicts."
            ),
        ]
    if not verdicts:
        return [_unfinished("The review ended without recording a verdict.")]
    verdicts.extend(
        {
            "criterion": criterion,
            "met": False,
            "evidence": _NO_VERDICT,
        }
        for criterion in _missing(required, verdicts)
    )
    return verdicts
