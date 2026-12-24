"""The status comment `work` keeps on each issue, notices that ask for a person,
and the label that shows an issue waiting for one.

Editing a comment notifies no one, so when a person has to act on an edited
status comment Wonka also posts a short new comment that links to it, once per
thing to act on. A newly posted status comment notifies by itself.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from wonka import bot
from wonka.apply.command import plan_hash
from wonka.apply.issues import issue_list, opened_issues
from wonka.apply.notice import judged
from wonka.dependencies.listing import Listing, listing, too_long
from wonka.dependencies.record import list_key
from wonka.git import GitError, GitHub, IssueReference, NotFoundError
from wonka.output import print_warning
from wonka.plan.sections import (
    already_done,
    carried_out,
    category,
    person_only,
    refusal,
    split,
)
from wonka.plan.sections import pieces as split_pieces
from wonka.settings import dependencies, status_label_prefix
from wonka.work.sub_issues import SubIssue, status_table, table
from wonka.workspace.audit import deciding_runs
from wonka.workspace.budget import spent_tokens
from wonka.workspace.issue import IssueLog
from wonka.workspace.log import (
    BUDGET,
    FINISHED,
    NOT_UPDATED,
    OUT_OF_CREDIT,
    UNAVAILABLE,
    UPDATED,
    Waiting,
)

logger = logging.getLogger(__name__)
STATUS_MARKER = "<!-- wonka:status -->"
MAX_FAILURE_CHARS = 2000
# GitHub refuses a comment of more than 65,536 characters; the signature
# Wonka adds and a margin fit in the rest.
MAX_STATUS_CHARS = 65_000
MAX_OPEN_FAILURE_LINES = 10
# The label, after the prefix, of an issue that waits for a person.
WAITING_LABEL = "stuck"
Situation = Literal[
    "working",
    "retrying",
    "budget",
    "cancelled",
    "refused",
    "split",
    "sub_issues",
    "sub_issues_closed",
    "person_only",
    "already_done",
    "approval",
    "attention",
    "error",
    "out_of_credit",
]


@dataclass(frozen=True)
class _Shown:
    """What Wonka shows on an issue in one situation.

    `phase` heads the status comment; empty, the log's status does. `notice`
    asks a person to act, once for each `plan`, count of `runs`, `failure`,
    list of `packages`, or `outage` of the provider's credit that `asks_about`
    names; it goes on the pull request once there is one, worded as `pr_notice`
    when that is set, and ends with what failed.
    `label`, after `[github]` `status_label_prefix`, marks an issue that waits
    for a person, beside `planned` and `size-` on an issue with a plan, the
    size its pull request measures once there is one, else the plan's; Wonka
    at work, or a pull request, shows for itself.
    """

    phase: str
    next_step: str
    notice: str | None = None
    asks_about: Literal["plan", "runs", "failure", "packages", "outage"] | None = None
    label: str | None = None
    pr_notice: str | None = None


_SHOWN: dict[Situation, _Shown] = {
    "working": _Shown(
        "",
        "Nothing: Wonka goes on at its next run. `/wonka cancel` holds it.",
    ),
    "retrying": _Shown(
        "The last run did not finish",
        "Nothing: Wonka tries once more at its next run, then publishes what it "
        "has as a draft pull request. `/wonka cancel` holds it.",
    ),
    "budget": _Shown(
        "Stopped: the repository reached its daily token budget",
        "Nothing: the work goes on tomorrow, in UTC, without a command.",
    ),
    "cancelled": _Shown(
        "Cancelled by `/wonka cancel`",
        "`/wonka apply` to go on, or `/wonka plan <guidance>` to plan again.",
        label="cancelled",
    ),
    "refused": _Shown(
        "Refused",
        "`/wonka plan <guidance>` to plan it again.",
        "Wonka refused this issue; its status comment says why. Comment "
        "`/wonka plan <guidance>` to plan it again.",
        asks_about="plan",
        label=WAITING_LABEL,
    ),
    "split": _Shown(
        "Split into several pull requests",
        "File the pieces above as issues, since this older plan lists them in a "
        "form Wonka cannot file, or comment `/wonka plan <guidance>` to plan it "
        "again.",
        "Wonka's plan splits this issue into several pull requests in a form it "
        "cannot file; its status comment lists the pieces. File them as issues, "
        "or comment "
        "`/wonka plan <guidance>` to plan it again.",
        asks_about="plan",
        label=WAITING_LABEL,
    ),
    "sub_issues": _Shown(
        "Split into sub-issues",
        "Nothing: Wonka works on each sub-issue below, and closes this issue "
        "once all of them are closed. Taking this issue's label off stops them.",
    ),
    "sub_issues_closed": _Shown(
        "Done: every sub-issue is closed",
        "Nothing: Wonka closed this issue.",
    ),
    "person_only": _Shown(
        "Only a person can do this",
        "Do what the list below says by hand and close the issue, or comment "
        "`/wonka plan <guidance>` to plan it again.",
        "Only a person can do this issue: the plan leaves Wonka nothing to "
        "implement. Do what its status comment lists by hand and close the "
        "issue, or comment "
        "`/wonka plan <guidance>` to plan it again.",
        asks_about="plan",
        label=WAITING_LABEL,
    ),
    "already_done": _Shown(
        "Already done",
        "Nothing: the plan finds the issue already done, so Wonka closed it. "
        "If it is not, reopen it and comment `/wonka plan <guidance>` to plan "
        "it again.",
    ),
    "approval": _Shown(
        "Waiting for a person to approve packages",
        "Read the packages below, then comment the command under them; "
        "`/wonka plan <guidance>` changes them. Nothing new is installed until then.",
        "Wonka's plan needs packages that a person must approve first. The "
        "status comment lists them, with the command to answer with.",
        asks_about="packages",
        label=WAITING_LABEL,
        pr_notice="This work needs packages that a person must approve before "
        "Wonka goes on. The status comment on the issue lists them, with the "
        "command to answer with, here or there.",
    ),
    "attention": _Shown(
        "Stopped: the work did not finish",
        "Comment on the draft pull request with what to change, or "
        "`/wonka apply` when there is none, to go on; `/wonka plan <guidance>` "
        "plans afresh, on a new pull request.",
        "Wonka could not finish this issue, and nothing was published; what is "
        "still unmet follows. Comment `/wonka apply` to try again, or "
        "`/wonka plan <guidance>` to plan afresh.",
        asks_about="runs",
        label=WAITING_LABEL,
        pr_notice="Wonka could not finish this work; what is still unmet "
        "follows. Comment here with what to change, and Wonka goes on. "
        "`/wonka plan <guidance>` on the issue plans afresh, on a new pull "
        "request that replaces this one.",
    ),
    "error": _Shown(
        "Could not go on",
        "Fix what the failure below names; Wonka tries again at its next run.",
        "Wonka could not go on with this issue; its status comment shows the failure.",
        asks_about="failure",
        label=WAITING_LABEL,
    ),
    "out_of_credit": _Shown(
        "Paused: the model provider is out of credit",
        "Top up its balance or switch to another model in the config file; Wonka "
        "goes on by itself at its next run.",
        "Wonka paused: the model provider account is out of credit. Top up its "
        "balance or switch to another model in the config file, and Wonka goes on "
        "by itself; nothing here needs a comment.",
        asks_about="outage",
    ),
}


def _fenced(text: str) -> str:
    """Put text in a code block that no run of backticks in it can close."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}text\n{text}\n{fence}"


def _failure_block(failure: str) -> str:
    """The end of what failed, as a code block, collapsed when it is long."""
    tail = failure[-MAX_FAILURE_CHARS:].strip()
    lines = tail.count("\n") + 1
    if lines <= MAX_OPEN_FAILURE_LINES:
        return _fenced(tail)
    return (
        f"<details>\n<summary>Output ({lines} lines)</summary>\n\n"
        f"{_fenced(tail)}\n\n</details>"
    )


def last_failure(log: IssueLog) -> str | None:
    """What the last run failed on, when it did not publish."""
    latest = log.data["runs"][-1:]
    if latest and latest[0]["outcome"] == UNAVAILABLE:
        return latest[0].get("error")
    runs = deciding_runs(log.data["runs"])
    if not runs or runs[-1]["outcome"] in ("published", BUDGET):
        return None
    return runs[-1].get("failure") or runs[-1].get("error")


def render(
    log: IssueLog,
    plan: str | None,
    situation: Situation,
    failure: str | None,
    sub_issues: str | None = None,
    packages: str | None = None,
) -> str:
    """Write the status comment's text, without its signature.

    Nothing of the plan is shown but the reason a plan that refuses the issue
    gives, the pieces a plan splits the issue into, or the table of
    `sub_issues` once they are filed, the `packages` it asks for while they
    wait for approval, what a plan that
    leaves everything to a person asks of them, and what a plan finds already
    does the issue; what the last run failed on is shown in full.
    """
    shown = _SHOWN[situation]
    phase = shown.phase or f"`{log.data.get('status', 'new')}`"
    pieces = [STATUS_MARKER, f"### Wonka: {phase}", f"**Next:** {shown.next_step}"]
    if packages is not None:
        pieces.append(packages)
    recorded = log.data.get("pull_request")
    if recorded:
        pieces.append(f"**Pull request:** {recorded['url']}")
    waiting = log.data.get("checks_not_reported")
    if waiting and log.data.get("status") not in FINISHED:
        names = ", ".join(f"`{name}`" for name in waiting)
        verb = "has" if len(waiting) == 1 else "have"
        pieces.append(
            f"**Waiting for required checks:** {names} {verb} not reported on "
            "the pull request's latest commit yet."
        )
    reason = refusal(plan) if plan else None
    if reason:
        pieces.append(f"**Refused:** {reason}")
    split_into = split(plan) if plan else None
    if sub_issues is not None:
        pieces.append("**Sub-issues:**\n\n" + sub_issues)
    elif split_into is not None:
        pieces.append("**Split into these pull requests:**\n\n" + _fenced(split_into))
    tasks = person_only(plan) if plan else None
    if tasks is not None:
        pieces.append("**For a person:**\n\n" + _fenced(tasks))
    evidence = already_done(plan) if plan else None
    if evidence is not None:
        pieces.append("**Already done:**\n\n" + _fenced(evidence))
    opened = opened_issues(log.data["runs"])
    if opened:
        pieces.append("**Issues opened for later:**\n\n" + issue_list(opened))
    if situation == "budget":
        counted = spent_tokens(log.data)
        pieces.append(
            f"**Tokens counted:** {counted} for this issue, "
            "toward its repository's daily budget."
        )
    if failure:
        pieces.append("**Why it stopped:**\n\n" + _failure_block(failure))
    return "\n\n".join(pieces)


def publish(
    github: GitHub,
    reference: IssueReference,
    log: IssueLog,
    plan: str | None,
    situation: Situation,
    failure: str | None = None,
    sub_issues: Sequence[SubIssue] | None = None,
) -> None:
    """Show the issue's situation on it.

    The status comment is posted the first time, then edited in place, and
    the status labels follow the plan and the situation. When the situation
    asks a person to act, and they were not asked about the same thing
    before, a short notice is posted too, unless the status comment was just
    posted on the issue, which notifies by itself. A failed write is printed
    and the work goes on. The split's `sub_issues`, when the step just read them, are
    shown as they are instead of being read from GitHub again.
    """
    shown = _SHOWN[situation]
    _record_waiting(log, situation)
    filed = None
    if plan and split_pieces(plan):
        filed = (
            table(sub_issues) if sub_issues else status_table(github, reference, plan)
        )
    record = log.data.get("dependencies") if situation == "approval" else None
    now = datetime.now(UTC)
    packages = listing(log.data, record, dependencies(), now) if record else None
    text = render(
        log, plan, situation, failure, filed, packages.text if packages else None
    )
    in_full = packages is not None
    if record and len(text) > MAX_STATUS_CHARS:
        text = render(log, plan, situation, failure, filed, too_long(record))
        in_full = False
    written = _comment(github, reference, log, text)
    _record_shown(github, reference, log, packages if in_full else None, written)
    split_into = split(plan) if plan else None
    tasks = person_only(plan) if plan else None
    planned = "planned" if plan and carried_out(plan) else None
    measured = log.data.get("measured", {}).get("size")
    size = (measured or category(plan).get("size")) if planned and plan else None
    _labels(github, reference, log, [planned, size and f"size-{size}", shown.label])
    if shown.notice is not None:
        about = None
        if record and packages:
            about = f"{plan_hash(plan or '')} {list_key(record)} {packages.approvable}"
        key = _notice_key(situation, plan, log, failure, about)
        listed = split_into if split_into is not None else tasks
        _notice(github, reference, log, shown, key, failure, listed, written)


def _record_waiting(log: IssueLog, situation: Situation) -> None:
    """Record in the log whether the issue waits for a person, as its label says.

    A situation that puts the waiting label on records its phase and next
    step, and keeps the time it started while it lasts; any other clears it.
    The log records it even when GitHub refuses the label.
    """
    shown = _SHOWN[situation]
    before = log.data.get("waiting")
    if shown.label != WAITING_LABEL:
        if before is not None:
            log.set(waiting=None)
        return
    same = before is not None and before["situation"] == situation
    since = before["since"] if before and same else _now()
    waiting = Waiting(
        situation=situation, phase=shown.phase, next_step=shown.next_step, since=since
    )
    if waiting != before:
        log.set(waiting=waiting)


def _record_shown(
    github: GitHub,
    reference: IssueReference,
    log: IssueLog,
    packages: Listing | None,
    written: Literal["posted", "edited"] | None,
) -> None:
    """Record since when the status comment shows the packages in full.

    `/wonka allow` counts only when it was written after that, and can accept
    only the failures shown. `packages` is None when the comment shows no
    list, or not all of it. Without the time,
    such as when GitHub did not answer, the list cannot be approved yet.
    """
    record = log.data.get("dependencies")
    if record is None:
        return
    if packages is None:
        if "shown" in record:
            del record["shown"]
            log.save()
        return
    key, before = list_key(record), record.get("shown")
    if written is None or (
        before and (before["list"], before["failed"]) == (key, packages.failed)
    ):
        return
    record.pop("shown", None)
    comment = log.data.get("status_comment_id")
    at = comment and bot.post(
        "read when the status comment changed",
        lambda: github.comment_updated_at(reference.slug, comment),
    )
    if at:
        record["shown"] = {"list": key, "failed": packages.failed, "at": at}
    log.save()


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _notice_key(
    situation: Situation,
    plan: str | None,
    log: IssueLog,
    failure: str | None,
    packages: str | None = None,
) -> str:
    """Name what a person is asked to act on, so each is asked about once."""
    about = {
        "plan": plan,
        # An update with the base branch leaves what a person is asked as it was.
        "runs": str(
            sum(
                run["outcome"] not in (UPDATED, NOT_UPDATED) for run in log.data["runs"]
            )
        ),
        "failure": failure,
        "packages": packages,
        # Runs other than the refused ones, so one outage's runs are one thing.
        "outage": str(sum(run["outcome"] != OUT_OF_CREDIT for run in log.data["runs"])),
    }.get(_SHOWN[situation].asks_about or "")
    digest = hashlib.sha256((about or "").encode("utf-8")).hexdigest()[:16]
    return f"{situation}:{digest}"


def _comment(
    github: GitHub, reference: IssueReference, log: IssueLog, text: str
) -> Literal["posted", "edited"] | None:
    """Edit the status comment the log records, or post one, and say which.

    A recorded comment that is gone, because a person deleted it, is replaced
    by a new one. None means the write failed.
    """
    body = bot.signed_reply(text, github.account.name())
    slug, number = reference.slug, reference.number
    comment_id = log.data.get("status_comment_id")
    if comment_id:
        try:
            github.edit_comment(slug, comment_id, body)
            return "edited"
        except NotFoundError:
            logger.info(
                "Could not find status comment %d, so a new one will be posted",
                comment_id,
            )
        except GitError as error:
            print_warning(f"Could not edit the status comment: {error}")
            return None
    posted = bot.post(
        "post the status comment", lambda: github.add_comment(slug, number, body)
    )
    if posted is None:
        return None
    log.set(status_comment_id=posted)
    return "posted"


def _labels(
    github: GitHub,
    reference: IssueReference,
    log: IssueLog,
    names: list[str | None],
) -> None:
    """Make the status labels Wonka put on the issue the ones `names` give.

    The log records the labels put on, so the issue's labels are never read,
    and one a person took off is not put back until it is taken off and
    wanted again.
    """
    prefix = status_label_prefix()
    wanted = [f"{prefix}{name}" for name in names if prefix and name]
    current = log.data.get("status_labels", [])
    if wanted == current:
        return
    slug, number = reference.slug, reference.number
    for label in current:
        if label not in wanted:
            bot.post(
                f"take the label '{label}' off",
                lambda label=label: github.remove_label(slug, number, label),
            )

    # A label that could not be put on is left out, to try again next time.
    kept = [
        label
        for label in wanted
        if label in current
        or bot.attempt(
            f"put the label '{label}' on",
            lambda label=label: github.add_label(slug, number, label),
        )
    ]
    log.set(status_labels=kept)


def _notice(
    github: GitHub,
    reference: IssueReference,
    log: IssueLog,
    shown: _Shown,
    key: str,
    failure: str | None,
    listed: str | None,
    written: Literal["posted", "edited"] | None,
) -> None:
    """Post a notice, unless the log shows the person was asked about `key`.

    Once the work has a pull request, the conversation is there, so the
    notice is too. Until a fresh plan opens one, it goes on the pull request
    that plan superseded, where the person who asked for it is. There, a
    too-large plan's proposed split, or what a plan leaves to a person, ends
    it. On the issue, a status comment just `written` as a new post is the
    notice; otherwise the notice links to it.
    """
    if log.data.get("notice") == key:
        return
    recorded = log.data.get("pull_request")
    superseded = log.data.get("superseded_work", {}).get("pull_request")
    if recorded:
        slug, number = log.code_slug, recorded["number"]
        text = shown.pr_notice or shown.notice or ""
    elif superseded:
        slug, number = log.code_slug, superseded["number"]
        text = (
            f"The new plan of {reference.url} has opened no pull request to "
            f"replace this one. {shown.notice}"
        )
    else:
        if written == "posted":
            log.set(notice=key)
            return
        slug, number = reference.slug, reference.number
        text = shown.notice or ""
        status_id = log.data.get("status_comment_id")
        if status_id:
            text = f"{text}\n\nStatus comment: {reference.url}#issuecomment-{status_id}"
        listed = None
    if listed is not None:
        text = f"{text}\n\n{_fenced(listed)}"
    if failure and shown.asks_about in ("runs", "failure"):
        text = f"{text}\n\n{_failure_block(failure)}"
    head = log.data.get("head_commit")
    if recorded and failure and shown.asks_about == "runs" and head:
        text = f"{text}\n\n{judged(head)}"
    body = bot.signed_reply(text, github.account.name())
    posted = bot.post("post a notice", lambda: github.add_comment(slug, number, body))
    if posted is not None:
        log.set(notice=key)
