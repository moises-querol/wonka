"""Commit the work, push it, and open or update its pull request."""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass

from langchain_core.language_models import BaseChatModel

from wonka import bot, prompts
from wonka.agent import complete
from wonka.git import Comment, GitHub, PullRequest
from wonka.implement.comments import REPLY_MARKER, comments_text
from wonka.implement.work import Work
from wonka.models import ModelFactory
from wonka.workspace import IssueDetails

logger = logging.getLogger(__name__)
REFACTOR_NOTE = (
    "A separate `refactor:` commit cleans up the implementation without "
    "changing its behavior."
)
_CONVENTIONAL_TITLE = re.compile(
    r"(feat|fix|build|chore|ci|docs|style|refactor|perf|test)(\([\w./-]+\))?!?: \S.*"
)


def _closes(number: int, body: str) -> bool:
    pattern = rf"\b(close[sd]?|fix(e[sd])?|resolve[sd]?)\s+#{number}\b"
    return re.search(pattern, body, re.IGNORECASE) is not None


def pull_request_text(
    *,
    model: BaseChatModel,
    issue: IssueDetails,
    plan: str,
    report: str,
    changed_files: Sequence[str],
    template: str | None,
) -> tuple[str, str, dict[str, object]]:
    """Write the pull request's title and body; return them with token usage.

    The title is a Conventional Commits subject and is also used for the
    commit. The body always links the issue so merging closes it.
    """
    number = issue["number"]
    listing = "\n".join(f"- {name}" for name in changed_files)
    text, usage = complete(
        model=model,
        system_prompt=prompts.load("pull_request.md"),
        request="\n\n".join(
            [
                f"Issue #{number}:\n" + prompts.fence("issue_title", issue["title"]),
                prompts.fence("plan", plan),
                "Implementation report:\n" + prompts.fence("report", report),
                "Changed files:\n" + prompts.fence("changed_files", listing),
                "Pull request template:\n" + prompts.fence("template", template)
                if template
                else "The repository has no pull request template.",
            ]
        ),
    )
    title, _, body = text.strip().partition("\n")
    title = title.strip()
    if not _CONVENTIONAL_TITLE.fullmatch(title):
        title = f"feat: {issue['title']}"
    if f"#{number}" not in title:
        title = f"{title} (#{number})"
    body = body.strip()
    if not _closes(number, body):
        body = f"{body}\n\nCloses #{number}".strip()
    return title, body, usage


def reply_text(
    *, model: BaseChatModel, comments: Sequence[Comment], report: str, name: str
) -> tuple[str, dict[str, object]]:
    """Write one short reply covering the review comments just addressed."""
    text, usage = complete(
        model=model,
        system_prompt=prompts.load("reply.md"),
        request=(
            f"Review comments:\n{comments_text(comments)}\n\n"
            "Summary of the changes made for them:\n" + prompts.fence("report", report)
        ),
    )
    return f"{bot.sign(text.strip(), name)}\n\n{REPLY_MARKER}", usage


@dataclass(frozen=True)
class PullRequestText:
    title: str
    body: str


def commit_work(
    work: Work, pull_request: PullRequest | None, trigger: str
) -> PullRequest | PullRequestText:
    """Commit the finished work; return its pull request, or the text of a new one.

    Without a pull request, its title is written first and used as the commit
    message. With one, the message follows from what the run was for.
    """
    repository = work.repository
    number = work.log.data["issue"]["number"]
    target: PullRequest | PullRequestText
    if pull_request is None:
        if not repository.has_changes() and not repository.commits_ahead():
            raise ValueError(
                "The agent changed nothing, so there is no pull request to open."
            )
        title, body, usage = pull_request_text(
            model=ModelFactory.create(work.models["pull_request"]),
            issue=work.log.data["issue"],
            plan=work.plan,
            report=work.report(),
            changed_files=repository.changed_files(),
            template=repository.pull_request_template(),
        )
        work.record_model_call("pull_request", usage)
        target = PullRequestText(title, body)
        message = title
    else:
        target = pull_request
        if work.comments:
            message = f"fix: address review comments (#{number})"
        elif trigger == "ci_failures":
            message = f"fix: make CI pass (#{number})"
        elif trigger == "conflicts":
            message = f"fix: resolve conflicts with the default branch (#{number})"
        else:
            message = f"feat: update implementation (#{number})"
    if repository.has_changes():
        logger.debug("commit: %s", message)
        repository.commit(message)
    else:
        logger.debug("commit: nothing new to commit")
    return target


def publish(
    work: Work,
    github: GitHub,
    target: PullRequest | PullRequestText,
    refactored: bool,
) -> PullRequest:
    """Push the committed work, open its draft pull request, or reply on it."""
    repository = work.repository
    slug = work.log.data["repository"]
    repository.push()
    if isinstance(target, PullRequestText):
        logger.debug("pull request: opening a draft titled %r", target.title)
        return github.create_pull_request(
            slug,
            branch=repository.current_branch(),
            base=repository.default_branch(),
            title=target.title,
            body=bot.sign(
                f"{target.body}\n\n{REFACTOR_NOTE}" if refactored else target.body,
                github.account.name(),
            ),
        )
    if work.comments:
        reply, usage = reply_text(
            model=ModelFactory.create(work.models["reply"]),
            comments=work.comments,
            report=work.report(),
            name=github.account.name(),
        )
        work.record_model_call("reply", usage)
        logger.debug("reply: posting on pull request #%d", target.number)
        github.add_comment(slug, target.number, reply)
    return target
