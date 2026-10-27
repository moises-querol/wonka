"""Commit messages written in the repository's own style."""

from __future__ import annotations

import re

from wonka import prompts
from wonka.agent import complete
from wonka.implement.work import Work
from wonka.models import ModelFactory

MAX_SUBJECT_CHARS = 100
_CONVENTIONAL_SUBJECT = re.compile(
    r"(feat|fix|build|chore|ci|docs|style|refactor|perf|test)(\([\w./-]+\))?!?: \S.*"
)
# What each kind of commit does, and its message when no usable one is written.
_COMMITS = {
    "pr_comments": (
        "addresses review comments on the pull request",
        "fix: address review comments (#{number})",
    ),
    "ci_failures": (
        "makes the pull request's failing CI checks pass",
        "fix: make CI pass (#{number})",
    ),
    "conflicts": (
        "fixes what resolving conflicts with {base} broke",
        "fix: resolve conflicts with {base} (#{number})",
    ),
    "update": (
        "updates the implementation of the issue",
        "feat: update implementation (#{number})",
    ),
    "refactor": (
        "cleans up the implementation without changing what it does",
        "refactor: clean up the implementation (#{number})",
    ),
}


def usable_subject(subject: str, guidelines: str) -> bool:
    """Whether a model's subject line can head a commit or pull request.

    Without guidelines of the repository's own, it must follow Conventional
    Commits, as Wonka's prompts ask; with them, their format is the
    repository's to choose.
    """
    if not subject or len(subject) > MAX_SUBJECT_CHARS:
        return False
    return bool(guidelines) or _CONVENTIONAL_SUBJECT.fullmatch(subject) is not None


def commit_message(work: Work, kind: str, report: str) -> str:
    """Write the message of the next commit, of one of the kinds in `_COMMITS`.

    Falls back to Wonka's own message when the model's answer is unusable.
    """
    base = work.repository.base_branch()
    purpose, fallback = (text.replace("{base}", base) for text in _COMMITS[kind])
    issue = work.log.data["issue"]
    guidelines = work.guidelines
    request = "\n\n".join(
        [
            f"Write the message of a commit that {purpose}, for issue "
            f"#{issue['number']}:\n" + prompts.fence("issue_title", issue["title"]),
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
            system_prompt=prompts.load("commit.md"),
            request=request,
        )
    message = text.strip()
    if usable_subject(message.partition("\n")[0].strip(), guidelines):
        return message
    return fallback.format(number=issue["number"])
