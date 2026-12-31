"""Commit messages written in the repository's own style."""

from __future__ import annotations

import re

from wonka import prompts
from wonka.agent import complete
from wonka.apply.work import Work
from wonka.models import ModelFactory

MAX_SUBJECT_CHARS = 100
_CONVENTIONAL_SUBJECT = re.compile(
    r"(feat|fix|build|chore|ci|docs|style|refactor|perf|test)(\([\w./-]+\))?!?: \S.*"
)
# An answer a model wrapped whole in a code block, such as ```text ... ```.
_FENCED = re.compile(r"```[\w-]*\n(?P<text>.*?)\n?```", re.DOTALL)
# What each kind of commit does, and its message when no usable one is written.
_COMMITS = {
    "pr_comments": (
        "addresses review comments on the pull request",
        "fix: address review comments ({issue})",
    ),
    "ci_failures": (
        "makes the pull request's failing CI checks pass",
        "fix: make CI pass ({issue})",
    ),
    "conflicts": (
        "fixes what resolving conflicts with {base} broke",
        "fix: resolve conflicts with {base} ({issue})",
    ),
    "merge_queue": (
        "fixes what failed once the pull request was merged into {base}",
        "fix: pass merged into {base} ({issue})",
    ),
    "update": (
        "updates the implementation of the issue",
        "feat: update implementation ({issue})",
    ),
    "refactor": (
        "cleans up the implementation without changing what it does",
        "refactor: clean up the implementation ({issue})",
    ),
}


def unfenced(answer: str) -> str:
    """Return a model's answer without a code block wrapping all of it."""
    answer = answer.strip()
    if fenced := _FENCED.fullmatch(answer):
        return fenced["text"].strip()
    return answer


def usable_subject(subject: str, guidelines: str) -> bool:
    """Whether a model's subject line can head a commit or pull request.

    Without guidelines of the repository's own, it must follow Conventional
    Commits, as Wonka's prompts ask; with them, their format is the
    repository's to choose, but a code fence is never a subject.
    """
    if not subject or len(subject) > MAX_SUBJECT_CHARS or subject.startswith("```"):
        return False
    return bool(guidelines) or _CONVENTIONAL_SUBJECT.fullmatch(subject) is not None


def commit_message(work: Work, kind: str, report: str) -> str:
    """Write the message of the next commit, of one of the kinds in `_COMMITS`.

    Falls back to Wonka's own message when the model's answer is unusable.
    """
    base = work.repository.base_branch()
    purpose, fallback = (text.replace("{base}", base) for text in _COMMITS[kind])
    issue = work.log.data["issue"]
    guidelines = work.written_guidelines
    request = "\n\n".join(
        [
            f"Write the message of a commit that {purpose}, for issue "
            f"{work.log.mention}:\n" + prompts.fence("issue_title", issue["title"]),
            guidelines or "The repository has no guidelines of its own.",
            "Files the commit changes:\n"
            + prompts.file_list(work.repository.uncommitted_files()),
            "Report of the agent that made the changes:\n"
            + prompts.fence("report", report),
        ]
    )
    with work.model_call("commit") as call:
        text, call["usage"] = complete(
            model=ModelFactory.create(work.models["commit"]),
            system_prompt=prompts.load("commit.md", terms=work.terms),
            request=request,
        )
    message = unfenced(text)
    if usable_subject(message.partition("\n")[0].strip(), guidelines):
        return message
    return fallback.format(issue=work.log.mention)
