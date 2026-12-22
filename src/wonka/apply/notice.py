"""The notice in a pull request's description that says whether its work is done.

Work that stopped unfinished is published as a draft whose description says
what is still unmet, judged at one commit. A later judgement of another
commit replaces the notice, marked so it can be found again, with what it
found there.
"""

from __future__ import annotations

from wonka import bot
from wonka.git import GitHub

UNFINISHED_NOTE = (
    "**Unfinished.** Wonka stopped before the work met its plan, since more "
    "rounds would most likely fail the same way. This pull request stays a "
    "draft until the work is finished; what is still unmet follows."
)
# Around Wonka's notice, to replace it later.
NOTICE_START = "<!-- wonka:unfinished -->"
NOTICE_END = "<!-- /wonka:unfinished -->"


def judged(commit: str) -> str:
    return f"Judged at commit {commit}."


def unfinished_notice(failure: str, commit: str) -> str:
    """The notice of work that still fails at `commit`, as `failure` says."""
    return (
        f"{NOTICE_START}\n{UNFINISHED_NOTE} {judged(commit)}\n\n{failure}\n{NOTICE_END}"
    )


def finished_notice(commit: str) -> str:
    """The notice of work whose tests and criteria all pass at `commit`."""
    return (
        f"{NOTICE_START}\n**Finished.** The tests pass and every acceptance "
        f"criterion is now met at commit {commit}.\n{NOTICE_END}"
    )


def with_section(body: str, start: str, end: str, section: str) -> str:
    """The body with its part between `start` and `end` replaced by `section`,
    which holds both; without that part, `section` is added at its end."""
    before, found, rest = body.partition(start)
    _, closed, after = rest.partition(end)
    if found and closed:
        return f"{before}{section}{after}"
    return f"{body.rstrip()}\n\n{section}"


def write_notice(
    github: GitHub, slug: str, number: int, notice: str, *, replace: bool = False
) -> bool:
    """Replace the pull request's notice, or add it; return whether it was written.

    With `replace`, a description without a notice is left as it is. A failed
    read or write is printed, and the next judgement writes it again.
    """

    def rewrite() -> None:
        body = github.pull_request_body(slug, number)
        found = NOTICE_START in body and NOTICE_END in body
        if replace and not found:
            return
        github.edit_pull_request_body(
            slug, number, with_section(body, NOTICE_START, NOTICE_END, notice)
        )

    return bot.attempt("write the notice in the pull request", rewrite)
