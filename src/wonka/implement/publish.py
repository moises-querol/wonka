"""Commit the work, push it, and open or update its pull request."""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path

from langchain_core.language_models import BaseChatModel

from wonka import prompts
from wonka.agent import complete
from wonka.git import Comment, GitHub, PullRequest, Repository
from wonka.implement.comments import REPLY_MARKER
from wonka.implement.requests import comments_text

_TEMPLATE_FOLDERS = (".github", "", "docs")
_TEMPLATE_NAMES = ("pull_request_template.md", "PULL_REQUEST_TEMPLATE.md")
_CONVENTIONAL_TITLE = re.compile(
    r"(feat|fix|build|chore|ci|docs|style|refactor|perf|test)(\([\w./-]+\))?!?: \S.*"
)


def pull_request_template(repository: Path) -> str | None:
    """Return the repository's pull request template, when it has one."""
    for folder in _TEMPLATE_FOLDERS:
        for name in _TEMPLATE_NAMES:
            path = repository / folder / name
            if path.is_file() and not path.is_symlink():
                return path.read_text(encoding="utf-8")
    return None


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


def publish(
    *,
    model: BaseChatModel,
    github: GitHub,
    repository: Repository,
    slug: str,
    issue: dict[str, object],
    plan: str,
    report: str,
    pull_request: PullRequest | None,
    comments: Sequence[Comment],
    model_calls: list[dict[str, object]],
) -> PullRequest:
    """Commit and push the branch, open a draft pull request, and reply.

    `model_calls` collects the purpose and token usage of each model call.
    """
    number = int(issue["number"])
    base = repository.default_branch()
    title = body = ""
    if pull_request is None:
        title, body, usage = pull_request_text(
            model=model,
            issue=issue,
            plan=plan,
            report=report,
            changed_files=repository.changed_files(f"origin/{base}"),
            template=pull_request_template(repository.path),
        )
        model_calls.append({"purpose": "pull_request", "usage": usage})
    if repository.has_changes():
        if pull_request is None:
            message = title
        elif comments:
            message = f"fix: address review comments (#{number})"
        else:
            message = f"feat: update implementation (#{number})"
        repository.commit(message)
    if pull_request is None and not repository.commits_ahead(f"origin/{base}"):
        raise ValueError(
            "The agent changed nothing, so there is no pull request to open."
        )
    # The branch was rebased onto the default branch, so its history may differ
    # from the remote's. The lease refuses the push if someone else pushed since.
    repository.push(force_with_lease=True)
    if pull_request is None:
        pull_request = github.create_pull_request(
            slug,
            branch=repository.current_branch(),
            base=base,
            title=title,
            body=body,
            draft=True,
        )
    if comments:
        reply, usage = reply_text(model=model, comments=comments, report=report)
        model_calls.append({"purpose": "reply", "usage": usage})
        github.add_comment(slug, pull_request.number, reply)
    return pull_request
