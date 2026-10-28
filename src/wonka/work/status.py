"""The status comment `work` keeps on each issue, notices that ask for a person,
and the label that shows an issue waiting for one.

Editing a comment notifies no one, so when a person has to act Wonka also
posts a short new comment, once per thing to act on.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Literal

from wonka import bot
from wonka.apply.review import acceptance_criteria
from wonka.git import GitHub, IssueReference
from wonka.settings import status_label_prefix
from wonka.workspace import IssueLog, deciding_runs

STATUS_MARKER = "<!-- wonka:status -->"
MAX_FAILURE_CHARS = 2000
Situation = Literal["working", "cancelled", "approval", "refused", "attention", "error"]


@dataclass(frozen=True)
class _Shown:
    """What Wonka shows on an issue in one situation.

    `phase` heads the status comment; empty, the log's status does. `notice`
    asks a person to act, once for each `plan`, count of `runs`, or `failure`
    that `asks_about` names. `label`, after `[github]` `status_label_prefix`,
    marks an issue that waits for a person; Wonka at work, or a pull request,
    shows for itself.
    """

    phase: str
    next_step: str
    notice: str | None = None
    asks_about: Literal["plan", "runs", "failure"] | None = None
    label: str | None = None


_SHOWN: dict[Situation, _Shown] = {
    "working": _Shown(
        "",
        "Nothing: Wonka goes on at its next run. `/wonka cancel` holds it.",
    ),
    "cancelled": _Shown(
        "Cancelled by `/wonka cancel`",
        "`/wonka apply` to go on, or `/wonka plan <guidance>` to plan again.",
        label="cancelled",
    ),
    "approval": _Shown(
        "Waiting for approval of the plan",
        "`/wonka apply` to implement this plan, or `/wonka plan <guidance>` to "
        "plan it again.",
        "The plan is ready for review in Wonka's status comment. Comment "
        "`/wonka apply` to have it implemented, or `/wonka plan <guidance>` to "
        "plan again.",
        asks_about="plan",
        label="planned",
    ),
    "refused": _Shown(
        "Refused",
        "`/wonka plan <guidance>` to plan it again.",
        "Wonka refused this issue; its status comment says why. Comment "
        "`/wonka plan <guidance>` to plan it again.",
        asks_about="plan",
        label="stuck",
    ),
    "attention": _Shown(
        "Stopped after a run that did not finish",
        "`/wonka apply` to try again, or `/wonka plan <guidance>` to plan again.",
        "Wonka's last run did not finish; its status comment shows how it "
        "failed. Comment `/wonka apply` to try again, or `/wonka plan "
        "<guidance>` to plan again.",
        asks_about="runs",
        label="stuck",
    ),
    "error": _Shown(
        "Could not go on",
        "Fix what the failure below names; Wonka tries again at its next run.",
        "Wonka could not go on with this issue; its status comment shows the failure.",
        asks_about="failure",
        label="stuck",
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
    shown = _SHOWN[situation]
    phase = shown.phase or f"`{log.data.get('status', 'new')}`"
    pieces = [STATUS_MARKER, f"### Wonka: {phase}", f"**Next:** {shown.next_step}"]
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


def publish(
    github: GitHub,
    reference: IssueReference,
    log: IssueLog,
    plan: str | None,
    situation: Situation,
    failure: str | None = None,
) -> None:
    """Show the issue's situation on it.

    The status comment is posted the first time, then edited in place, and
    the status label follows the situation. When the situation asks a person
    to act, and they were not asked about the same thing before, a short
    notice is posted too. A failed write is printed and the work goes on.
    """
    shown = _SHOWN[situation]
    _comment(github, reference, log, render(log, plan, situation, failure))
    _label(github, reference, log, shown.label)
    if shown.notice is not None:
        key = _notice_key(situation, plan, log, failure)
        _notice(github, reference, log, shown.notice, key)


def _notice_key(
    situation: Situation, plan: str | None, log: IssueLog, failure: str | None
) -> str:
    """Name what a person is asked to act on, so each is asked about once."""
    about = {
        "plan": plan,
        "runs": str(len(log.data["runs"])),
        "failure": failure,
    }.get(_SHOWN[situation].asks_about or "")
    digest = hashlib.sha256((about or "").encode("utf-8")).hexdigest()[:16]
    return f"{situation}:{digest}"


def _comment(
    github: GitHub, reference: IssueReference, log: IssueLog, text: str
) -> None:
    """Post the status comment, or edit the one the log records."""
    body = bot.signed_reply(text, github.account.name())
    slug, number = reference.slug, reference.number
    comment_id = log.data.get("status_comment_id")
    if comment_id:
        bot.post(
            "edit the status comment",
            lambda: github.edit_comment(slug, comment_id, body),
        )
        return
    posted = bot.post(
        "post the status comment", lambda: github.add_comment(slug, number, body)
    )
    if posted is not None:
        log.set(status_comment_id=posted)


def _label(
    github: GitHub, reference: IssueReference, log: IssueLog, label: str | None
) -> None:
    """Swap the status label Wonka last put on for `label`, if they differ.

    The log records the label put on, so the issue's labels are never read,
    and one a person took off is not put back until the situation changes.
    """
    prefix = status_label_prefix()
    wanted = f"{prefix}{label}" if prefix and label else ""
    current = log.data.get("status_label", "")
    if wanted == current:
        return
    slug, number = reference.slug, reference.number
    if current:
        bot.post(
            f"take the label '{current}' off",
            lambda: github.remove_label(slug, number, current),
        )

    def put_on() -> str:
        github.add_label(slug, number, wanted)
        return wanted

    added = bot.post(f"put the label '{wanted}' on", put_on) if wanted else None
    # A label that could not be put on is recorded as none, to try again.
    log.set(status_label=added or "")


def _notice(
    github: GitHub, reference: IssueReference, log: IssueLog, text: str, key: str
) -> None:
    """Post a notice, unless the log shows the person was asked about `key`."""
    if log.data.get("notice") == key:
        return
    body = bot.signed_reply(text, github.account.name())
    slug, number = reference.slug, reference.number
    posted = bot.post("post a notice", lambda: github.add_comment(slug, number, body))
    if posted is not None:
        log.set(notice=key)
