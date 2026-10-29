"""Commit the work, push it, and open or update its pull request."""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass

from langchain_core.language_models import BaseChatModel

from wonka import bot, prompts
from wonka.agent import complete
from wonka.apply.commit import commit_message, usable_subject
from wonka.apply.replies import answer, reply_texts
from wonka.apply.review import HEADING
from wonka.apply.work import Work
from wonka.git import GitHub, PullRequest
from wonka.models import ModelFactory
from wonka.settings import draft_mode
from wonka.workspace import IssueDetails

logger = logging.getLogger(__name__)
# The plan's heading for what only a person can do; its section is copied
# into a new pull request's description.
FOR_A_PERSON = "## For a person"
REFACTOR_NOTE = (
    "A separate commit cleans up the implementation without changing its behavior."
)
UNFINISHED_NOTE = (
    "**Unfinished.** Wonka stopped before the work met its plan, since more "
    "rounds would most likely fail the same way. This pull request stays a "
    "draft until the work is finished; what is still unmet follows."
)


def _closes(mention: str, body: str) -> bool:
    pattern = rf"\b(close[sd]?|fix(e[sd])?|resolve[sd]?)\s+{re.escape(mention)}\b"
    return re.search(pattern, body, re.IGNORECASE) is not None


def for_a_person(plan: str) -> str | None:
    """Return the plan's `## For a person` section, or None when it has none.

    The section runs from its heading to the line before the next Markdown
    heading of any level, or the end of the plan, with its trailing blank
    lines stripped. The heading matches whatever its case, as
    `plan.command.refusal` does with `REFUSED`.
    """
    lines = plan.splitlines()
    for index, line in enumerate(lines):
        if line.strip().lower() != FOR_A_PERSON.lower():
            continue
        end = index + 1
        while end < len(lines) and not HEADING.fullmatch(lines[end]):
            end += 1
        return "\n".join(lines[index:end]).strip()
    return None


def pull_request_text(
    *,
    model: BaseChatModel,
    issue: IssueDetails,
    mention: str,
    plan: str,
    report: str,
    changed_files: Sequence[str],
    template: str | None,
    guidelines: str,
) -> tuple[str, str, dict[str, object]]:
    """Write the pull request's title and body; return them with token usage.

    The title follows the repository's guidelines, or Conventional Commits
    without them, and is also used for the commit. The body always links the
    issue, as `mention` names it, so merging closes it.
    """
    text, usage = complete(
        model=model,
        system_prompt=prompts.load("pull_request.md"),
        request="\n\n".join(
            [
                f"Issue {mention}:\n" + prompts.fence("issue_title", issue["title"]),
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
    if mention not in title:
        title = f"{title} ({mention})"
    body = body.strip()
    if not _closes(mention, body):
        body = f"{body}\n\nCloses {mention}".strip()
    return title, body, usage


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
        with work.model_call("pull_request") as call:
            title, body, call["usage"] = pull_request_text(
                model=ModelFactory.create(work.models["pull_request"]),
                issue=work.log.data["issue"],
                mention=work.log.mention,
                plan=work.plan,
                report=work.report(),
                changed_files=repository.changed_files(),
                template=repository.pull_request_template(),
                guidelines=work.guidelines,
            )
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
    work.check_cancelled()
    repository.commit(message)
    return target


def _supersede(work: Work, github: GitHub, slug: str, created: PullRequest) -> None:
    """Close the pull request of the work a fresh plan replaced, saying by what.

    It stays recorded until it is closed, so a later call tries again.
    """
    old = work.log.data.get("superseded_pull_request")
    if not old:
        return
    note = bot.signed_reply(
        f"Superseded by {created.url}, which carries out a new plan of the issue.",
        github.account.name(),
    )
    bot.post(
        "comment on the superseded pull request",
        lambda: github.add_comment(slug, old["number"], note),
    )

    def close() -> bool:
        github.close_pull_request(slug, old["number"])
        return True

    if bot.post("close the superseded pull request", close):
        work.log.data.pop("superseded_pull_request", None)
        work.log.save()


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
    slug = work.log.code_slug
    work.check_cancelled()
    repository.push()
    if isinstance(target, PullRequestText):
        draft = unfinished is not None or draft_mode() != "never"
        notes = [target.body]
        if refactored:
            notes.append(REFACTOR_NOTE)
        if unfinished:
            notes.append(f"{UNFINISHED_NOTE}\n\n{unfinished}")
        section = for_a_person(work.plan)
        if section is not None and FOR_A_PERSON not in target.body:
            notes.append(section)
        logger.debug(
            "pull request: opening %s titled %r",
            "a draft" if draft else "one ready for review",
            target.title,
        )
        created = github.create_pull_request(
            slug,
            branch=repository.current_branch(),
            base=repository.base_branch(),
            title=target.title,
            body=bot.sign("\n\n".join(notes), github.account.name()),
            draft=draft,
        )
        work.log.set(draft_state="draft" if draft else "ready")
        _supersede(work, github, slug, created)
        return created
    if work.comments:
        with work.model_call("reply") as call:
            replies, call["usage"] = reply_texts(
                model=ModelFactory.create(work.models["reply"]),
                comments=work.comments,
                report=work.report(),
            )
        answer(github, slug, target, replies)
    return target
