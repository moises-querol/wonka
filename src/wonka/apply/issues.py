"""Issues the implementation agent has Wonka open for later: a bug or a question.

The agent cannot reach GitHub, so its `open_issue` tool only records the
request in the run's log. Wonka opens the recorded issues after the rounds,
labelled with their kind. A person decides whether Wonka takes one on, unless
`[apply]` `work_filed_bugs` gives a bug the label that makes Wonka work it.
Even then a bug filed while working on a filed issue does not get it, so
filed work cannot start more filed work.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Sequence
from functools import partial
from pathlib import Path

from langchain.tools import BaseTool

from wonka import bot, confined
from wonka.apply.work import Work
from wonka.git import GitHub, IssueReference, PullRequest
from wonka.redact import redact
from wonka.settings import label, max_opened_issues, work_filed_bugs
from wonka.tools import agent_tool
from wonka.workspace.log import RequestedIssue, Run

logger = logging.getLogger(__name__)
KINDS = ("bug", "question")
TEMPLATES = Path(".github", "ISSUE_TEMPLATE")
# The most bytes of a template Wonka reads; a larger one counts as missing.
MAX_TEMPLATE_BYTES = 64 * 1024
# The headings a body needs when the repository has no template of its kind.
DEFAULT_HEADINGS = {
    "bug": ("What happened", "What should happen", "Steps to reproduce"),
    "question": ("Question", "Context", "Notes"),
}
# Trailing whitespace is stripped in Python: a pattern for it takes quadratic
# time on a long run of spaces.
_HEADING = re.compile(r"^##[^\S\n]+(\S.*)", re.MULTILINE)
# Ends the body of every issue Wonka files. Text a person writes can only
# copy it, which keeps the work label off, never puts it on.
FILED_MARKER = "<!-- wonka:filed -->"


def _headings(text: str) -> list[str]:
    """Return the titles of the text's `##` headings, in order."""
    return [title.rstrip() for title in _HEADING.findall(text)]


def required_headings(repository: Path, kind: str) -> list[str]:
    """Return the `##` headings an issue of a kind keeps, in order.

    They come from the repository's `.github/ISSUE_TEMPLATE/<kind>.md`, or
    from `DEFAULT_HEADINGS` without one, when a link leads to it, or when it is
    larger than `MAX_TEMPLATE_BYTES`.
    """
    template = confined.read_text(
        repository, TEMPLATES / f"{kind}.md", limit=MAX_TEMPLATE_BYTES
    )
    if template is not None:
        headings = _headings(template)
        if headings:
            return headings
    return list(DEFAULT_HEADINGS[kind])


def _same_title(first: str, second: str) -> bool:
    return first.strip().casefold() == second.strip().casefold()


def issue_tool(work: Work) -> BaseTool:
    """Return the tool that records an issue for Wonka to open after the run."""
    run: Run = work.log.data["runs"][-1]
    limit = max_opened_issues()

    @agent_tool
    def open_issue(kind: str, title: str, body: str) -> str:
        """Have Wonka open a `bug` or `question` issue for later, after the round.

        Use it for a problem outside the plan you cannot solve here, for a
        question a person must answer, or when a review comment asks to track
        something in an issue. `title` follows Conventional Commits; `body`
        keeps every `##` heading of the repository's issue template of that
        kind, in order.
        """
        if kind not in KINDS:
            raise ValueError(f"kind must be one of: {', '.join(KINDS)}.")
        if not title.strip():
            raise ValueError("The issue needs a title.")
        found = _headings(body)
        missing = [
            heading
            for heading in required_headings(work.repository.path, kind)
            if heading not in found
        ]
        if missing:
            raise ValueError(
                "The body lacks these `##` headings of the issue template: "
                + ", ".join(missing)
                + "."
            )
        requested = run.setdefault("issues", [])
        if any(_same_title(title, issue["title"]) for issue in requested):
            raise ValueError("An issue with this title was already asked for.")
        if len(requested) >= limit:
            raise ValueError(
                f"Wonka opens at most {limit} issues per run; put the rest in "
                "your report."
            )
        requested.append({"kind": kind, "title": title.strip(), "body": body})
        work.log.save()
        return f"Wonka opens the {kind} issue after this round; name it in your report."

    return open_issue


def _body(request: RequestedIssue, origin: str) -> str:
    """The agent's body, without credentials, and where the issue came from."""
    body = redact(request["body"]).rstrip()
    return f"{body}\n\n---\n\nOpened while working on {origin}.\n\n{FILED_MARKER}"


def _labels_bugs(github: GitHub, work: Work) -> bool:
    """Whether bugs filed now get the work label: on, and not from a filed issue.

    A failed read of the worked issue counts as filed, so it keeps the label off.
    """
    if not work_filed_bugs():
        return False
    reference = IssueReference.from_slug(
        work.workspace.slug, work.log.data["issue"]["number"], github.host
    )
    issue = bot.post(f"read {reference.url}", partial(github.issue_details, reference))
    return issue is not None and FILED_MARKER not in issue.body


def open_requested(
    github: GitHub, work: Work, pull_request: PullRequest | None
) -> None:
    """Open the issues this run's agents asked for that are not open yet.

    One whose title matches an open issue of its kind is that issue instead. A
    failed write is printed, and the issue stays unopened.
    """
    slug = work.log.code_slug
    origin = work.log.mention
    if pull_request is not None:
        origin = f"{origin}, in {pull_request.url}"
    requests = [
        request
        for request in work.log.data["runs"][-1].get("issues", [])
        if "url" not in request
    ]
    work_bugs = any(request["kind"] == "bug" for request in requests) and (
        _labels_bugs(github, work)
    )
    for request in requests:
        existing = bot.post(
            f"list the open {request['kind']} issues",
            partial(github.labelled_issues, slug, request["kind"]),
        )
        if existing is None:
            continue
        duplicate = next(
            (issue for issue in existing if _same_title(issue.title, request["title"])),
            None,
        )
        if duplicate is not None:
            logger.debug("issues: %r is open already", request["title"])
            request["url"] = duplicate.reference.url
            work.log.save()
            continue
        body = bot.sign(_body(request, origin), github.account.name())
        reference = bot.post(
            f"open the issue {request['title']!r}",
            partial(github.create_issue, slug, request["title"], body),
        )
        if reference is None:
            continue
        request["url"] = reference.url
        work.log.save()
        logger.info("Opened issue %s", reference.url)
        bot.post(
            f"label {reference.url} {request['kind']}",
            partial(github.add_label, slug, reference.number, request["kind"]),
        )
        if work_bugs and request["kind"] == "bug":
            bot.post(
                f"label {reference.url} {label()}",
                partial(github.add_label, slug, reference.number, label()),
            )


def opened_issues(runs: Iterable[Run]) -> list[RequestedIssue]:
    """Return the issues the runs opened, in the order they were asked for."""
    return [issue for run in runs for issue in run.get("issues", []) if "url" in issue]


def issue_list(issues: Sequence[RequestedIssue]) -> str:
    """List issues as Markdown, one per line with its kind and link."""
    return "\n".join(
        f"- {issue['title']} ({issue['kind']}): {issue.get('url', '')}"
        for issue in issues
    )
