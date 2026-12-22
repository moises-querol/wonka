"""`/wonka` commands people write on an issue, or on its pull request.

A command is a conversation comment whose first line starts with `/wonka`,
by an author whose role `[github]` `trusted_associations` trusts. Logins
trusted only through `trusted_logins`, such as review bots, cannot command.
Each command is acted on once; its comment is recorded in the log, and an
edit to it after that is answered once instead of acted on. Wonka
reacts with a thumbs-up to each command, and once to each trusted comment that
@mentions its account, so the author sees it was read.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Literal, cast

from wonka import bot
from wonka.apply.command import plan_hash
from wonka.dependencies.allow import RefusedError, allow
from wonka.git import Comment, GitHub, IssueReference, Trust
from wonka.plan.sections import (
    already_done,
    carried_out,
    filed_pieces,
    person_only,
    refusal,
    split,
)
from wonka.plan.sections import pieces as split_pieces
from wonka.settings import dependencies
from wonka.workspace.issue import IssueLog, IssueWorkspace
from wonka.workspace.log import (
    FINISHED,
    HandledCommand,
    LogFields,
    ReactedComment,
    handled_commands,
    has_open_pull_request,
)

logger = logging.getLogger(__name__)
HELP = "\n".join(
    [
        "Commands, written as the first line of a comment on the issue or in its "
        "pull request's conversation:",
        "",
        "| Command | Effect |",
        "| --- | --- |",
        "| `/wonka apply` | Has Wonka try the plan again after its work stopped "
        "unfinished, addressing new review comments too, or go on after "
        "`/wonka cancel` |",
        "| `/wonka plan [guidance]` | Plans the issue again, taking the rest of "
        "the comment as guidance, and implements the new plan; a plan with "
        "nothing to code keeps the open pull request |",
        "| `/wonka allow [name...]` | Approves exactly the packages the status "
        "comment lists, while it asks for that, and accepts the failed checks "
        "and reports named, which that comment explains |",
        "| `/wonka cancel` | Removes queued work, ends a running apply at a round "
        "boundary, and holds "
        "the issue until a later `/wonka apply` or `/wonka plan` |",
        "| `/wonka help` | Replies with this list |",
    ]
)
# What the log holds of the work on one branch and pull request, which a
# fresh plan with code to change starts without.
_WORK_FIELDS = (
    "branch",
    "head_commit",
    "pull_request",
    "draft_state",
    "draft_pending",
    "squashed",
    "measured",
    "ci_reviewed_commit",
    "checks_not_reported",
    "criteria",
    "bot_runs",
    "bot_stop",
    "issue_closed",
    "history_recorded",
    "dependencies",
)
# The commands a later `/wonka cancel` takes back.
_SUPERSEDED = ("apply", "plan", "allow")
MISPLACED = (
    "Commands go in the pull request's conversation, not in a comment on a "
    "file or a review summary, so Wonka did not act on yours. Write it again "
    "as a comment here."
)
EDITED = (
    "Wonka already acted on `/wonka {command}` here and ignores edits to a "
    "command that already ran, so it did not act on your edit. Write the "
    "command again as a new comment."
)


@dataclass(frozen=True)
class Command:
    """One `/wonka` comment, and the issue or pull request it was written on.

    `slug` is the repository of that issue or pull request.
    """

    comment: Comment
    slug: str
    number: int

    @property
    def name(self) -> str:
        return bot.command_name(self.comment.body)

    @property
    def words(self) -> str:
        """Everything after the command's name, empty when there is nothing."""
        return "".join(bot.command_words(self.comment.body)[1:]).strip()

    @property
    def guidance(self) -> Comment | None:
        """The comment with only what follows the command's name, if anything."""
        return replace(self.comment, body=self.words) if self.words else None


def _record(
    log: IssueLog, command: Command, outcome: Literal["done", "refused"]
) -> None:
    entry: HandledCommand = {
        "kind": command.comment.kind,
        "id": command.comment.id,
        "command": command.name,
        "outcome": outcome,
        "updated_at": command.comment.updated_at,
    }
    log.set(commands=[*log.data.get("commands", []), entry])


def _edited(command: Command, entry: HandledCommand | None) -> bool:
    """Whether a person edited a handled command not yet answered for it."""
    if entry is None or entry.get("edit_answered"):
        return False
    # An entry logged before revisions were recorded counts as the comment read.
    return command.comment.updated_at != entry.get(
        "updated_at", command.comment.updated_at
    )


def _read(
    github: GitHub, reference: IssueReference, log: IssueLog, trust: Trust
) -> tuple[list[Command], list[Command]]:
    """Read the commands not handled yet, on the issue and its pull requests,
    and react to the comments new since last time that mention Wonka.

    Return those commands, and the handled ones a person edited since, whose
    edit is still to be answered.

    A pull request a fresh plan superseded is read too while it is open, so a
    person can go on steering the issue from it; once merged or closed, it is
    forgotten.
    """
    found = [
        Command(comment, reference.slug, reference.number)
        for comment in github.issue_comments(reference)
    ]
    slug = log.code_slug
    numbers = []
    if has_open_pull_request(log.data):
        numbers.append(log.data.get("pull_request", {})["number"])
    superseded = log.data.get("superseded_work", {}).get("pull_request")
    if superseded:
        if github.pull_request_state(slug, superseded["number"]) == "open":
            numbers.append(superseded["number"])
        else:
            log.data.pop("superseded_work")
            log.save()
    found += [
        Command(comment, slug, number)
        for number in numbers
        for comment in github.pull_request_comments(slug, number)
    ]
    _react_to_mentions(github, log, trust, found)
    handled = handled_commands(log.data)
    commands = sorted(
        (
            command
            for command in found
            if bot.is_trusted_command(command.comment, trust)
        ),
        key=lambda command: command.comment.id,
    )
    return (
        [command for command in commands if _key(command) not in handled],
        [
            command
            for command in commands
            if _edited(command, handled.get(_key(command)))
        ],
    )


def _key(command: Command) -> tuple[str, int]:
    return (command.comment.kind, command.comment.id)


def _react(github: GitHub, command: Command) -> None:
    """Show with a thumbs-up that Wonka read the comment; a failure is printed."""
    bot.post(
        "react to a comment",
        lambda: github.add_reaction(command.slug, command.comment),
    )


def _react_to_mentions(
    github: GitHub, log: IssueLog, trust: Trust, found: list[Command]
) -> None:
    """React once to each trusted comment that @mentions Wonka's account.

    Commands get their reaction as they are carried out instead. Each comment
    reacted to is recorded in the log, so no later step reacts again.
    """
    name = github.account.name()
    reacted = {
        (entry["kind"], entry["id"]) for entry in log.data.get("reacted_mentions", [])
    }
    new = [
        command
        for command in found
        if trust.trusts(command.comment)
        and bot.REPLY_MARKER not in command.comment.body
        and not bot.is_trusted_command(command.comment, trust)
        and (command.comment.kind, command.comment.id) not in reacted
        and bot.mentions(command.comment.body, name)
    ]
    if not new:
        return
    for command in new:
        _react(github, command)
    entries: list[ReactedComment] = [
        {"kind": command.comment.kind, "id": command.comment.id} for command in new
    ]
    log.set(reacted_mentions=[*log.data.get("reacted_mentions", []), *entries])


class _Commander:
    """Carries out the commands of one issue, one at a time."""

    def __init__(
        self,
        github: GitHub,
        workspace: IssueWorkspace,
        log: IssueLog,
        replan: Callable[[Comment | None], object],
    ) -> None:
        self.github = github
        self.workspace = workspace
        self.log = log
        self.replan = replan

    def reply(self, command: Command, text: str) -> None:
        signed = bot.signed_reply(text, self.github.account.name())
        bot.post(
            "reply to a command",
            lambda: self.github.add_comment(command.slug, command.number, signed),
        )

    def answer_edit(self, command: Command) -> None:
        """Say once that an edit to a command that already ran is ignored."""
        entries = self.log.data.get("commands", [])
        entry = handled_commands(self.log.data)[_key(command)]
        self.reply(command, EDITED.format(command=entry["command"]))
        answered: HandledCommand = {**entry, "edit_answered": True}
        self.log.set(commands=[answered if item is entry else item for item in entries])

    def run(self, command: Command, *, superseded: bool = False) -> None:
        _react(self.github, command)
        if command.comment.kind != "conversation":
            logger.debug("command: %d is not in a conversation", command.comment.id)
            self.reply(command, MISPLACED)
            _record(self.log, command, "refused")
            return
        logger.info(
            "Received the command /wonka %s from %s",
            command.name,
            command.comment.author,
        )
        refused = (
            "Superseded by a later `/wonka cancel`."
            if superseded
            else self.act(command)
        )
        if refused:
            self.reply(command, refused)
        _record(self.log, command, "refused" if refused else "done")

    def act(self, command: Command) -> str | None:
        """Carry out a command; return why it was refused, if it was."""
        if command.name == "apply":
            return self.apply()
        if command.name == "plan":
            filed = self.filed()
            if filed:
                return (
                    "The plan's pieces are filed as sub-issues, so Wonka does not "
                    "plan this issue again. Comment on the sub-issues to steer "
                    f"them:\n\n{filed}"
                )
            self.replan(command.guidance)
            self.log.reload()
            self.log.data.pop("retry_after_run", None)
            self.start_afresh()
            self.log.set(cancelled=False)
            return None
        if command.name == "allow":
            return self.allow(command)
        if command.name == "cancel":
            self.log.set(cancelled=True)
            return None
        if command.name == "help":
            self.reply(command, HELP)
            return None
        return f"Unknown command `/wonka {command.name}`.\n\n{HELP}"

    def allow(self, command: Command) -> str | None:
        """Approve the packages the issue waits for, as the comment saw them."""
        try:
            remaining = allow(
                self.log.data,
                command.comment,
                command.words,
                dependencies(),
                datetime.now(UTC),
            )
        except RefusedError as error:
            return str(error)
        if remaining:
            self.reply(command, remaining)
            self.log.save()
        else:
            # Runs that failed on the packages do not count against the work.
            self.log.set(retry_after_run=len(self.log.data["runs"]))
        return None

    def filed(self) -> str:
        """The sub-issues the plan's pieces were filed as, one per line, if any."""
        plan = self.workspace.store.plan(self.workspace.issue) or ""
        return "\n".join(
            f"- {piece.issue}: {piece.title}" for piece in filed_pieces(plan)
        )

    def start_afresh(self) -> None:
        """Set the issue up for the new plan.

        A plan with code to change starts on a new branch and pull request. An
        open pull request of the earlier work is closed once the new one
        opens; until then its commands are still read. A plan with nothing to
        code keeps the open pull request instead. The runs stay in the log.
        """
        data = self.log.data
        plan = self.workspace.store.plan(self.workspace.issue) or ""
        if not carried_out(plan) and self.keep_pull_request(plan):
            return
        if not data.get("branch") and not data.get("pull_request"):
            return
        if data.get("pull_request") and data.get("status") not in FINISHED:
            data["superseded_work"] = cast(
                LogFields,
                {name: value for name, value in data.items() if name in _WORK_FIELDS},
            )
        for name in _WORK_FIELDS:
            data.pop(name, None)
        self.log.set(fresh_branch=True, status="planned")

    def keep_pull_request(self, plan: str) -> bool:
        """Go on with the issue's open pull request under a plan with nothing
        to code; return whether it has one.

        The work an earlier new plan was to replace comes back when no other
        pull request is open, and what the clone holds of the plan between is
        dropped. The new plan counts as applied, so no run carries it out;
        conflicts, CI failures, and comments still start one.
        """
        data = self.log.data
        if not data.get("pull_request") or data.get("status") in FINISHED:
            earlier = data.pop("superseded_work", None)
            if earlier is None:
                return False
            for name in _WORK_FIELDS:
                data.pop(name, None)
            earlier["fresh_branch"] = True
            self.log.set(**earlier)
        self.log.set(status="pr_open", plan_sha256=plan_hash(plan))
        return True

    def apply(self) -> str | None:
        self.log.set(cancelled=False)
        plan = self.workspace.store.plan(self.workspace.issue)
        if plan is None:
            return "There is no plan yet; Wonka writes one at its next run."
        if refusal(plan) is not None:
            return (
                "The plan refuses the issue, so there is nothing to implement. "
                "Comment `/wonka plan <guidance>` to plan it again."
            )
        pieces = split(plan)
        if pieces is not None and not split_pieces(plan):
            return (
                "The plan splits the issue into these pull requests in a form "
                "Wonka cannot file, so there is nothing to implement. File them "
                "as issues, or comment `/wonka plan <guidance>` to plan it "
                f"again:\n\n{pieces}"
            )
        if pieces is not None:
            return (
                "The plan splits the issue into these pull requests, so there "
                "is nothing to implement here: Wonka files each as a sub-issue "
                f"and works on it there.\n\n{pieces}"
            )
        # An open pull request goes on even under a plan with nothing to code.
        if not has_open_pull_request(self.log.data):
            refused = _nothing_to_code(plan)
            if refused:
                return refused
        self.log.set(retry_after_run=len(self.log.data["runs"]))
        return None


def _nothing_to_code(plan: str) -> str | None:
    """Why `/wonka apply` has nothing to implement under a plan that leaves
    everything to a person or finds the issue already done, if it does."""
    tasks = person_only(plan)
    if tasks is not None:
        return (
            "The plan leaves everything to a person, so there is nothing to "
            "implement. Do these by hand and close the issue, or comment "
            f"`/wonka plan <guidance>` to plan it again:\n\n{tasks}"
        )
    if already_done(plan) is not None:
        return (
            "The plan finds the issue already done, so there is nothing to "
            "implement. Comment `/wonka plan <guidance>` to plan it again."
        )
    return None


def take_commands(
    github: GitHub,
    reference: IssueReference,
    workspace: IssueWorkspace,
    log: IssueLog,
    trust: Trust,
    replan: Callable[[Comment | None], object],
) -> None:
    """Carry out the issue's new commands in the order they were written.

    `replan` plans the issue again with a `/wonka plan` comment's guidance.
    """
    commander = _Commander(github, workspace, log, replan)
    commands, edited = _read(github, reference, log, trust)
    for command in edited:
        commander.answer_edit(command)
    last_cancel = max(
        (
            index
            for index, command in enumerate(commands)
            if command.name == "cancel" and command.comment.kind == "conversation"
        ),
        default=-1,
    )
    for index, command in enumerate(commands):
        commander.run(
            command,
            superseded=index < last_cancel and command.name in _SUPERSEDED,
        )
