"""Review of the changes against the plan's acceptance criteria."""

from __future__ import annotations

import re
from collections.abc import Callable

from langchain.tools import tool
from langchain_core.language_models import BaseChatModel

from wonka import prompts
from wonka.agent import AgentProgress, StepLimitError, combined_usage, run_agent
from wonka.git import Repository
from wonka.tools import reading_tools
from wonka.workspace import Criterion

MAX_DIFF_CHARS = 60_000
# Recorded on every review besides the plan's own criteria; review.md quotes it.
SECURITY_CRITERION = "The changes follow Wonka's security rules"
# Recorded besides them when the repository has review lessons.
LESSONS_CRITERION = "The changes follow the repository's review lessons"
# Recorded besides them when the repository has guidelines of its own.
GUIDELINES_CRITERION = "The changes follow the repository's guidelines"
_HEADING = re.compile(r"#{1,6}\s+(?P<title>.*?)\s*#*\s*")
# A list item, with an optional task-list checkbox before its text.
_ITEM = re.compile(r"\s*(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?(?P<text>.*)")


def plan_section(plan: str, title: str) -> list[str] | None:
    """Return the lines under the plan's heading `title`, or None without one.

    The heading matches at any level and whatever its case; its section ends
    at the next heading.
    """
    lines = plan.splitlines()
    for start, line in enumerate(lines):
        heading = _HEADING.fullmatch(line)
        if heading and heading["title"].lower() == title.lower():
            end = start + 1
            while end < len(lines) and not _HEADING.fullmatch(lines[end]):
                end += 1
            return lines[start + 1 : end]
    return None


def acceptance_criteria(plan: str) -> list[str]:
    """Return the items listed under the plan's "Acceptance criteria" heading.

    A line that continues an item, indented below it, is part of that item.
    A plan without the section yields no criteria.
    """
    criteria: list[str] = []
    for line in plan_section(plan, "Acceptance criteria") or []:
        if not line.strip():
            continue
        if item := _ITEM.fullmatch(line):
            criteria.append(item["text"].strip())
        elif criteria and line[0].isspace():
            criteria[-1] = f"{criteria[-1]} {line.strip()}"
    return [criterion for criterion in criteria if criterion]


def diff_section(repository: Repository) -> str:
    """The branch's changes against the base branch, as a request section."""
    return f"Changes against {repository.base_branch()}:\n" + prompts.fence(
        "diff", repository.diff()[:MAX_DIFF_CHARS]
    )


def _words(text: str) -> str:
    """Text reduced to its lowercase words, ignoring Markdown and punctuation.

    Each word is followed by a space and the first is preceded by one, so one
    result contains another only on whole words.
    """
    return "".join(f" {word}" for word in re.findall(r"\w+", text.casefold())) + " "


def _unfinished(evidence: str) -> Criterion:
    """An unmet verdict standing for the criteria a review did not get to."""
    return {
        "criterion": "Every acceptance criterion has a verdict",
        "met": False,
        "evidence": evidence,
    }


def _missing(required: list[str], verdicts: list[Criterion]) -> list[str]:
    """The required criteria that no verdict quotes, however it formats them."""
    recorded = [_words(verdict["criterion"]) for verdict in verdicts]
    return [
        criterion
        for criterion in required
        if not any(_words(criterion) in quoted for quoted in recorded)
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
    on_progress: Callable[[AgentProgress], None],
) -> list[Criterion]:
    """Ask the review agent for a verdict on every acceptance criterion.

    The review agent is separate from the implementation agent: it has its own
    model, prompt, and conversation, and can only read the repository. It
    reports through a tool, so the verdicts do not have to be parsed out of
    prose. `guidelines` and `lessons` are the request's sections of the
    repository's guidelines and review lessons, if any; each that is given is
    checked as one more criterion.

    A review that reaches its step limit is followed by one more, asked only
    for the criteria still without a verdict; `on_progress` then receives the
    tool calls and token usage of both. The verdicts are unfinished only when
    that one reaches its limit too.
    """
    verdicts: list[Criterion] = []

    @tool
    def record_criterion(criterion: str, met: bool, evidence: str) -> str:
        """Record whether one acceptance criterion of the plan is met."""
        verdicts.append({"criterion": criterion, "met": met, "evidence": evidence})
        return "Recorded."

    required = [*acceptance_criteria(plan), SECURITY_CRITERION]
    if guidelines:
        required.append(GUIDELINES_CRITERION)
    if lessons:
        required.append(LESSONS_CRITERION)
    sections = [
        prompts.fence("plan", plan),
        diff_section(repository),
        guidelines,
        lessons,
        history,
    ]
    earlier = AgentProgress([], {})
    latest = earlier

    def progress(update: AgentProgress) -> None:
        nonlocal latest
        latest = AgentProgress(
            [*earlier.tool_calls, *update.tool_calls],
            combined_usage(earlier.usage, update.usage),
        )
        on_progress(latest)

    def run(request: str) -> bool:
        """Run the review agent once; return whether it finished in its steps."""
        try:
            run_agent(
                name="review",
                model=model,
                system_prompt=prompts.load("review.md"),
                tools=[*reading_tools(repository.path), record_criterion],
                request=request,
                max_steps=max_steps,
                on_progress=progress,
                # `rounds` logs the verdicts once the review ends.
                unlogged_tools={"record_criterion"},
            )
        except StepLimitError:
            return False
        return True

    finished = run(prompts.join(sections))
    if not finished and (missing := _missing(required, verdicts)):
        earlier = latest
        remaining = "\n".join(f"- {criterion}" for criterion in missing)
        finished = run(
            prompts.join(
                [
                    "An earlier review reached its step limit after recording "
                    "verdicts on the other criteria. Record a verdict on only "
                    f"these criteria, quoting each as written:\n{remaining}",
                    *sections,
                ]
            )
        )
    if not finished and _missing(required, verdicts):
        # Verdicts recorded so far do not cover every criterion, so the review
        # fails and the audit log says why.
        return [
            *verdicts,
            _unfinished(
                "The review reached its step limit twice before recording all "
                "of its verdicts."
            ),
        ]
    if not verdicts:
        return [_unfinished("The review ended without recording a verdict.")]
    verdicts.extend(
        {
            "criterion": criterion,
            "met": False,
            "evidence": "The review recorded no verdict on this criterion.",
        }
        for criterion in _missing(required, verdicts)
    )
    return verdicts
