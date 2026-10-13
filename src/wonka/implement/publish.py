"""Commit the work, push it, and open or update its pull request."""

from __future__ import annotations

import re
from collections.abc import Sequence

from langchain_core.language_models import BaseChatModel

from wonka import prompts
from wonka.agent import complete
from wonka.git import Comment, GitHub, PullRequest
from wonka.implement.comments import REPLY_MARKER
from wonka.implement.requests import comments_text
from wonka.implement.rounds import Work

_CONVENTIONAL_TITLE = re.compile(
    r"(feat|fix|build|chore|ci|docs|style|refactor|perf|test)(\([\w./-]+\))?!?: \S.*"
)


def _closes(number: int, body: str) -> bool:
    pattern = rf"\b(close[sd]?|fix(e[sd])?|resolve[sd]?)\s+#{number}\b"
    return re.search(pattern, body, re.IGNORECASE) is not None


def pull_request_text(
    *,
    model: BaseChatModel,
    issue: dict[str, object],
    plan: str,
    report: str,
    changed_files: Sequence[str],
    template: str | None,
) -> tuple[str, str, dict[str, object]]:
    """Write the pull request's title and body; return them with token usage.

    The title is a Conventional Commits subject and is also used for the
    commit. The body always links the issue so merging closes it.
    """
    number = int(issue["number"])
    listing = "\n".join(f"- {name}" for name in changed_files)
    text, usage = complete(
        model=model,
        system_prompt=prompts.load("pull_request.md"),
        request=(
            f"Issue #{number}: {issue['title']}\n\n"
            f"Implementation plan:\n{plan}\n\n"
            f"Implementation report:\n{report}\n\n"
            f"Changed files:\n{listing}\n\n"
            f"Pull request template:\n{template or 'None'}"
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
    *, model: BaseChatModel, comments: Sequence[Comment], report: str
) -> tuple[str, dict[str, object]]:
    """Write one short reply covering the review comments just addressed."""
    text, usage = complete(
        model=model,
        system_prompt=prompts.load("reply.md"),
        request=(
            f"Review comments:\n{comments_text(comments)}\n\n"
            f"Summary of the changes made for them:\n{report}"
        ),
    )
    return f"{text.strip()}\n\n{REPLY_MARKER}", usage


def _commit_and_push(work: Work, message: str) -> None:
    if work.repository.has_changes():
        work.repository.commit(message)
    # The branch was rebased onto the default branch, so its history may differ
    # from the remote's. The lease refuses the push if someone else pushed since.
    work.repository.push(force_with_lease=True)


def _open_pull_request(work: Work, github: GitHub) -> PullRequest:
    """Commit and push the work, then open its draft pull request."""
    repository = work.repository
    if not repository.has_changes() and not repository.commits_ahead():
        raise ValueError(
            "The agent changed nothing, so there is no pull request to open."
        )
    title, body, usage = pull_request_text(
        model=work.model,
        issue=work.log.data["issue"],
        plan=work.plan,
        report=work.report(),
        changed_files=repository.changed_files(),
        template=repository.pull_request_template(),
    )
    work.record_model_call("pull_request", usage)
    _commit_and_push(work, title)
    return github.create_pull_request(
        work.log.data["repository"],
        branch=repository.current_branch(),
        base=repository.default_branch(),
        title=title,
        body=body,
        draft=True,
    )


def _update_pull_request(work: Work, github: GitHub, pull_request: PullRequest) -> None:
    """Commit and push follow-up work, and reply to the comments it addressed."""
    number = work.log.data["issue"]["number"]
    if work.comments:
        _commit_and_push(work, f"fix: address review comments (#{number})")
        reply, usage = reply_text(
            model=work.model, comments=work.comments, report=work.report()
        )
        work.record_model_call("reply", usage)
        github.add_comment(work.log.data["repository"], pull_request.number, reply)
    else:
        _commit_and_push(work, f"feat: update implementation (#{number})")


def publish(
    work: Work, github: GitHub, pull_request: PullRequest | None
) -> PullRequest:
    """Publish finished work on the issue's pull request, opening it if needed."""
    if pull_request is None:
        return _open_pull_request(work, github)
    _update_pull_request(work, github, pull_request)
    return pull_request
