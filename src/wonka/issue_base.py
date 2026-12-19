"""The base branch an issue names for itself with a `Base: <branch>` line.

The line overrides `.wonka.yaml` and `[github]` `base_branch` for that issue
alone. It is read until the issue has a plan; from then on the base recorded
in the issue's log stays, and an edited line is reported on the issue.
"""

from __future__ import annotations

import logging
import re

from wonka import bot
from wonka.git import GitError, GitHub, Issue, IssueReference
from wonka.workspace.log import LogFields

logger = logging.getLogger(__name__)

_LINE = re.compile(r"Base:[ \t]*(?P<branch>\S+)[ \t]*")
_FENCE = re.compile(r"[ \t]{0,3}(```|~~~)")
# Characters git allows in a branch name, kept to those no git command reads
# as an option or a revision range.
_BRANCH = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._/-]*")


def base_lines(body: str) -> tuple[str, ...]:
    """Return what each `Base:` line of an issue body names, in order.

    A line inside a fenced code block is an example, not the issue's own.
    """
    found: list[str] = []
    fenced = False
    for line in body.splitlines():
        if _FENCE.match(line):
            fenced = not fenced
        elif not fenced and (match := _LINE.fullmatch(line.rstrip("\r"))):
            found.append(match["branch"])
    return tuple(found)


def named_base(reference: IssueReference, body: str) -> str | None:
    """Return the branch the issue's `Base:` line names, or None without one.

    Raises `ValueError` naming the issue for lines that name different
    branches, or a name that is not a branch's.
    """
    names = set(base_lines(body))
    if len(names) > 1:
        listed = ", ".join(repr(name) for name in sorted(names))
        raise ValueError(
            f"{reference.url}: its Base: lines name different branches: {listed}."
        )
    if not names:
        return None
    (name,) = names
    if not _BRANCH.fullmatch(name) or ".." in name or name.endswith((".", "/")):
        raise ValueError(f"{reference.url}: Base: {name!r} is not a branch name.")
    return name


def report_kept_base(
    github: GitHub, log: LogFields, reference: IssueReference, body: str, kept: str
) -> None:
    """Comment once on the issue when its `Base:` lines no longer match the
    base recorded at plan time, saying the work stays on `kept`.

    A comment that fails is tried again by the next step. The caller saves
    the log.
    """
    recorded = log.get("base")
    found = base_lines(body)
    if found == ((recorded,) if recorded else ()):
        log.pop("base_reported", None)
        return
    key = "\n".join(found)
    if log.get("base_reported") == key:
        return
    if not found:
        now = "was removed"
    elif len(set(found)) == 1:
        now = f"now names `{found[0]}`"
    else:
        now = "now names several branches"
    text = (
        f"The issue's `Base:` line {now}, but its plan was made on `{kept}`, "
        f"so the work stays on `{kept}`. Open a new issue to work on another "
        "base branch."
    )
    name = github.account.name()
    if bot.attempt(
        "comment on the kept base branch",
        lambda: github.add_comment(
            reference.slug, reference.number, bot.signed_reply(text, name)
        ),
    ):
        log["base_reported"] = key


def check_kept_base(
    github: GitHub, log: LogFields, reference: IssueReference, kept: str
) -> Issue | None:
    """Read the issue and report an edited `Base:` line as `report_kept_base`
    does. A read that fails is tried again by the next step.

    Returns the issue read, without its comments, or None when the read failed.
    """
    try:
        issue = github.issue_details(reference)
    except GitError as error:
        logger.warning(
            "Could not read issue %s to check its Base: line: %s", reference.url, error
        )
        return None
    report_kept_base(github, log, reference, issue.body, kept)
    return issue
