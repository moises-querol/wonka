"""Commit the work, push it, and open or update its pull request."""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass

from langchain_core.language_models import BaseChatModel

from wonka import bot, prompts
from wonka.agent import complete
from wonka.bot import REPLY_MARKER
from wonka.git import Comment, GitHub, PullRequest
from wonka.implement.comments import comments_text
from wonka.implement.commit import commit_message, usable_subject
from wonka.implement.work import Work
from wonka.models import ModelFactory
from wonka.settings import draft_mode
from wonka.workspace import IssueDetails

logger = logging.getLogger(__name__)
REFACTOR_NOTE = (
    "A separate commit cleans up the implementation without changing its behavior."
)
UNFINISHED_NOTE = (
    "**Unfinished.** Wonka stopped when a round of work changed no file, so "
    "more rounds would most likely fail the same way. This pull request stays "
    "a draft until the work is finished."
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
    guidelines: str,
) -> tuple[str, str, dict[str, object]]:
    """Write the pull request's title and body; return them with token usage.

    The title follows the repository's guidelines, or Conventional Commits
    without them, and is also used for the commit. The body always links the
    issue so merging closes it.
    """
    number = issue["number"]
    text, usage = complete(
        model=model,
        system_prompt=prompts.load("pull_request.md"),
        request="\n\n".join(
            [
                f"Issue #{number}:\n" + prompts.fence("issue_title", issue["title"]),
                prompts.fence("plan", plan),
                "Implementation report:\n" + prompts.fence("report", report),
                "Changed files:\n" + prompts.file_list(changed_files),
                "Pull request template:\n" + prompts.fence("template", template)
                if template
                else "The repository has no pull request template.",
                guidelines or "The repository has no guidelines of its own.",
            ]
        ),
    )
    title, _, body = text.strip().partition("\n")
    title = title.strip()
    if not usable_subject(title, guidelines):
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
    message. With one, the message is written for what the run was for.
    """
    repository = work.repository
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
            guidelines=work.guidelines,
        )
        work.record_model_call("pull_request", usage)
        target = PullRequestText(title, body)
    else:
        target = pull_request
    if not repository.has_changes():
        logger.debug("commit: nothing new to commit")
        return target
    if isinstance(target, PullRequestText):
        message = target.title
    else:
        if work.comments:
            kind = "pr_comments"
        elif trigger in ("ci_failures", "conflicts"):
            kind = trigger
        else:
            kind = "update"
        message = commit_message(work, kind, work.report())
    logger.debug("commit: %s", message.partition("\n")[0])
    repository.commit(message)
    return target


def publish(
    work: Work,
    github: GitHub,
    target: PullRequest | PullRequestText,
    refactored: bool,
    unfinished: str | None = None,
) -> PullRequest:
    """Push the committed work, open its draft pull request, or reply on it.

    `unfinished` says what still fails in stalled work; its new pull request
    is a draft whatever the draft mode, and its body says why.
    """
    repository = work.repository
    slug = work.log.data["repository"]
    repository.push()
    if isinstance(target, PullRequestText):
        draft = unfinished is not None or draft_mode() != "never"
        notes = [target.body]
        if refactored:
            notes.append(REFACTOR_NOTE)
        if unfinished:
            notes.append(f"{UNFINISHED_NOTE}\n\n{unfinished}")
        logger.debug(
            "pull request: opening %s titled %r",
            "a draft" if draft else "one ready for review",
            target.title,
        )
        created = github.create_pull_request(
            slug,
            branch=repository.current_branch(),
            base=repository.default_branch(),
            title=target.title,
            body=bot.sign("\n\n".join(notes), github.account.name()),
            draft=draft,
        )
        work.log.set(draft_state="draft" if draft else "ready")
        return created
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
