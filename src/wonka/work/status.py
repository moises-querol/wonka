"""The status comment `work` keeps on each issue, and notices that ask for a person.

Editing a comment notifies no one, so when a person has to act Wonka also
posts a short new comment, once per thing to act on.
"""

from __future__ import annotations

import hashlib
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, TypeVar

from wonka import bot
from wonka.apply.review import acceptance_criteria
from wonka.git import GitError, GitHub, IssueReference
from wonka.workspace import IssueLog, deciding_runs

STATUS_MARKER = "<!-- wonka:status -->"
MAX_FAILURE_CHARS = 2000
Situation = Literal["working", "cancelled", "approval", "refused", "attention", "error"]
T = TypeVar("T")


@dataclass(frozen=True)
class _Text:
    """What the status comment says in a situation, and the notice, if any."""

    phase: str
    next_step: str
    notice: str | None = None


_TEXTS: dict[Situation, _Text] = {
    "working": _Text(
        "",
        "Nothing: Wonka goes on at its next run. `/wonka cancel` holds it.",
    ),
    "cancelled": _Text(
        "Cancelled by `/wonka cancel`",
        "`/wonka apply` to go on, or `/wonka plan <guidance>` to plan again.",
    ),
    "approval": _Text(
        "Waiting for approval of the plan",
        "`/wonka apply` to implement this plan, or `/wonka plan <guidance>` to "
        "plan it again.",
        "The plan is ready for review in Wonka's status comment. Comment "
        "`/wonka apply` to have it implemented, or `/wonka plan <guidance>` to "
        "plan again.",
    ),
    "refused": _Text(
        "Refused",
        "`/wonka plan <guidance>` to plan it again.",
        "Wonka refused this issue; its status comment says why. Comment "
        "`/wonka plan <guidance>` to plan it again.",
    ),
    "attention": _Text(
        "Stopped after a run that did not finish",
        "`/wonka apply` to try again, or `/wonka plan <guidance>` to plan again.",
        "Wonka's last run did not finish; its status comment shows how it "
        "failed. Comment `/wonka apply` to try again, or `/wonka plan "
        "<guidance>` to plan again.",
    ),
    "error": _Text(
        "Could not go on",
        "Fix what the failure below names; Wonka tries again at its next run.",
        "Wonka could not go on with this issue; its status comment shows the failure.",
    ),
}


def _fenced(text: str) -> str:
    """Put text in a code block that no run of backticks in it can close."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}text\n{text}\n{fence}"


def _criteria(log: IssueLog, plan: str) -> list[str]:
    """One line per acceptance criterion of the plan, met or unmet."""
    met = {
        verdict["criterion"]: verdict["met"] for verdict in log.data.get("criteria", [])
    }
    return [
        f"- {'✅' if met.get(criterion) else '⬜'} {criterion}"
        for criterion in acceptance_criteria(plan)
    ]


def last_failure(log: IssueLog) -> str | None:
    """What the last run failed on, when it did not publish."""
    runs = deciding_runs(log.data["runs"])
    if not runs or runs[-1]["outcome"] == "published":
        return None
    return runs[-1].get("failure") or runs[-1].get("error")


def render(
    log: IssueLog, plan: str | None, situation: Situation, failure: str | None
) -> str:
    """Write the status comment's text, without its signature."""
    text = _TEXTS[situation]
    phase = text.phase or f"`{log.data.get('status', 'new')}`"
    pieces = [STATUS_MARKER, f"### Wonka: {phase}", f"**Next:** {text.next_step}"]
    recorded = log.data.get("pull_request")
    if recorded:
        pieces.append(f"**Pull request:** {recorded['url']}")
    if plan:
        criteria = _criteria(log, plan)
        if criteria:
            pieces.append("**Acceptance criteria**\n\n" + "\n".join(criteria))
        pieces.append(
            f"<details><summary>Plan</summary>\n\n{plan.strip()}\n\n</details>"
        )
    if failure:
        pieces.append(
            "<details><summary>Last failure</summary>\n\n"
            f"{_fenced(failure[-MAX_FAILURE_CHARS:].strip())}\n\n</details>"
        )
    return "\n\n".join(pieces)


def _notice_key(
    situation: Situation, plan: str | None, log: IssueLog, failure: str | None
) -> str:
    """Name what a person is asked to act on, so each is asked about once."""
    about = {
        "approval": plan or "",
        "refused": plan or "",
        "attention": str(len(log.data["runs"])),
        "error": failure or "",
    }.get(situation, "")
    digest = hashlib.sha256(about.encode("utf-8")).hexdigest()[:16]
    return f"{situation}:{digest}"


def post(action: str, call: Callable[[], T]) -> T | None:
    """Make a GitHub write whose failure is printed rather than raised."""
    try:
        return call()
    except GitError as error:
        print(f"Could not {action}: {error}", file=sys.stderr)
        return None


def publish(
    github: GitHub,
    reference: IssueReference,
    log: IssueLog,
    plan: str | None,
    situation: Situation,
    failure: str | None = None,
) -> None:
    """Post the status comment the first time, then edit it in place.

    When the situation asks a person to act, and they were not asked about
    the same thing before, also post a short notice.
    """
    name = github.account.name()
    body = (
        f"{bot.sign(render(log, plan, situation, failure), name)}\n\n{bot.REPLY_MARKER}"
    )
    slug, number = reference.slug, reference.number
    comment_id = log.data.get("status_comment_id")
    if comment_id:
        post(
            "edit the status comment",
            lambda: github.edit_comment(slug, comment_id, body),
        )
    else:
        posted = post(
            "post the status comment", lambda: github.add_comment(slug, number, body)
        )
        if isinstance(posted, int):
            log.set(status_comment_id=posted)
    notice = _TEXTS[situation].notice
    key = _notice_key(situation, plan, log, failure)
    if notice is None or log.data.get("notice") == key:
        return
    signed = f"{bot.sign(notice, name)}\n\n{bot.REPLY_MARKER}"
    if (
        post("post a notice", lambda: github.add_comment(slug, number, signed))
        is not None
    ):
        log.set(notice=key)
