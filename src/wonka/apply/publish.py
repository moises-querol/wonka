"""Commit the work, push it, and open or update its pull request."""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass

from langchain_core.language_models import BaseChatModel

from wonka import bot, prompts
from wonka.agent import complete
from wonka.apply.commit import commit_message, unfenced, usable_subject
from wonka.apply.draft import status_note
from wonka.apply.issues import issue_list, opened_issues
from wonka.apply.notice import (
    finished_notice,
    unfinished_notice,
    with_section,
    write_notice,
)
from wonka.apply.replies import answer, reply_texts
from wonka.apply.split_links import SplitLinks, split_links, with_split_links
from wonka.apply.work import Work
from wonka.dependencies.listing import pull_request_section
from wonka.dependencies.resolver import digest
from wonka.git import Forge, IssueReference, PullRequest, Terms
from wonka.models import ModelFactory
from wonka.plan.sections import (
    DEPENDENCIES,
    for_a_person,
    split_for_a_person,
    split_section,
)
from wonka.settings import code_host, draft_mode
from wonka.workspace.audit import deciding_runs
from wonka.workspace.log import IssueDetails

logger = logging.getLogger(__name__)
REFACTOR_NOTE = (
    "A separate commit cleans up the implementation without changing its behavior."
)
# Around Wonka's own part on packages, to replace it later.
PACKAGES_START = "<!-- wonka:packages -->"
PACKAGES_END = "<!-- /wonka:packages -->"
OPENED_NOTE = "Issues opened for later while doing this work:"


def _closes(mention: str, body: str) -> bool:
    pattern = rf"\b(close[sd]?|fix(e[sd])?|resolve[sd]?)\s+{re.escape(mention)}\b"
    return re.search(pattern, body, re.IGNORECASE) is not None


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
    links: SplitLinks | None = None,
    terms: Terms | None = None,
) -> tuple[str, str, dict[str, object]]:
    """Write the pull request's title and body; return them with token usage.

    The title follows the repository's guidelines, or Conventional Commits
    without them, and is also used for the commit. The body always links the
    issue, as `mention` names it, so merging closes it. A `## For a person`
    section the writer added is dropped, and so is one of packages when the
    plan asks for some: publishing adds Wonka's own. The
    issue of a split's piece, given its `links`, is part of its parent, which
    the body names and never closes, and lists its siblings' pull requests.
    """
    part_of = (
        [f"Issue {mention} is one piece of the split of issue {links.parent}."]
        if links
        else []
    )
    text, usage = complete(
        model=model,
        system_prompt=prompts.load("pull_request.md", terms=terms),
        request="\n\n".join(
            [
                f"Issue {mention}:\n" + prompts.fence("issue_title", issue["title"]),
                *part_of,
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
    title, _, body = unfenced(text).partition("\n")
    title = title.strip()
    if not usable_subject(title, guidelines):
        title = f"feat: {issue['title']}"
    if mention not in title:
        title = f"{title} ({mention})"
    body, _ = split_for_a_person(body)
    if split_section(plan, DEPENDENCIES)[1]:
        body, _ = split_section(body, DEPENDENCIES)
    if not _closes(mention, body):
        body = f"{body}\n\nCloses {mention}".strip()
    if links:
        body = with_split_links(body, links)
    return title, body, usage


def _issue(work: Work) -> IssueReference:
    """The issue the work is for."""
    number = work.log.data["issue"]["number"]
    return IssueReference.from_slug(work.workspace.slug, number, code_host())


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
                guidelines=work.written_guidelines,
                links=split_links(_issue(work), work.log.code_slug),
                terms=work.terms,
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
        elif trigger in ("ci_failures", "conflicts", "merge_queue"):
            kind = trigger
        else:
            kind = "update"
        message = commit_message(work, kind, work.report())
    logger.debug("commit: %s", message.partition("\n")[0])
    work.check_cancelled()
    repository.commit(message)
    return target


def _supersede(work: Work, github: Forge, slug: str, created: PullRequest) -> None:
    """Close the pull request of the work a fresh plan replaced, saying by what.

    It stays recorded until it is closed, so a later call tries again.
    """
    old = work.log.data.get("superseded_work", {}).get("pull_request")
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

    if bot.attempt(
        "close the superseded pull request",
        lambda: github.close_pull_request(slug, old["number"]),
    ):
        work.log.data.pop("superseded_work", None)
        work.log.save()


def _packages(work: Work) -> str | None:
    """Return the description's part on packages, marked so it can be replaced."""
    section = pull_request_section(work.log.data)
    return section and f"{PACKAGES_START}\n{section}\n{PACKAGES_END}"


def _describe_packages(
    work: Work, github: Forge, slug: str, pull_request: PullRequest
) -> None:
    """Bring the description's part on packages up to date, if it changed.

    A later approval or exemption comes after the pull request was opened. A
    write that fails is tried again by the next run that publishes.
    """
    section = _packages(work)
    record = work.log.data.get("dependencies")
    if record is None or section is None or record.get("described") == digest(section):
        return
    number = pull_request.number

    def rewrite() -> None:
        body = github.pull_request_body(slug, number)
        github.edit_pull_request_body(
            slug, number, with_section(body, PACKAGES_START, PACKAGES_END, section)
        )

    if bot.attempt("list the packages in the pull request", rewrite):
        record["described"] = digest(section)
        work.log.save()


def _renew_notice(
    work: Work,
    github: Forge,
    slug: str,
    pull_request: PullRequest,
    unfinished: str | None,
) -> None:
    """Say in the description what the pushed head still fails, or that the
    work the last run left unfinished is now done."""
    head = work.repository.head_commit()
    if unfinished:
        write_notice(
            github, slug, pull_request.number, unfinished_notice(unfinished, head)
        )
        return
    earlier = deciding_runs(work.log.data["runs"][:-1])
    if not earlier or earlier[-1]["outcome"] != "stalled":
        return
    write_notice(github, slug, pull_request.number, finished_notice(head), replace=True)


def publish(
    work: Work,
    github: Forge,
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
    # Read before pushing, which moves the remote branch to the current commit.
    committed = not repository.is_pushed()
    repository.push()
    opened = opened_issues(work.log.data["runs"][-1:])
    if isinstance(target, PullRequestText):
        draft = unfinished is not None or draft_mode() != "never"
        notes = [target.body]
        if refactored:
            notes.append(REFACTOR_NOTE)
        if unfinished:
            notes.append(unfinished_notice(unfinished, repository.head_commit()))
        if opened:
            notes.append(f"{OPENED_NOTE}\n\n{issue_list(opened)}")
        if packages := _packages(work):
            notes.append(packages)
        # Last, so no note reads as something left for a person.
        if section := for_a_person(work.plan):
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
        record = work.log.data.get("dependencies")
        if packages and record:
            record["described"] = digest(packages)
        work.log.set(draft_state="draft" if draft else "ready")
        _supersede(work, github, slug, created)
        return created
    _describe_packages(work, github, slug, target)
    _renew_notice(work, github, slug, target, unfinished)
    if work.comments:
        status = status_note(github, repository, slug, target, work.log, work.plan)
        with work.model_call("reply") as call:
            replies, call["usage"] = reply_texts(
                model=ModelFactory.create(work.models["reply"]),
                comments=work.comments,
                report=work.report(),
                issues=opened,
                committed=committed,
                status=status,
                terms=work.terms,
            )
        answer(github, slug, target, replies)
    return target
