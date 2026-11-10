"""`/wonka` commands people write on an issue, or on its pull request.

A command is a conversation comment whose first line starts with `/wonka`,
by an author whose role `[github]` `trusted_associations` trusts. Logins
trusted only through `trusted_logins`, such as review bots, cannot command.
Each command is acted on once; its comment is recorded in the log.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Literal

from wonka import bot
from wonka.git import Comment, GitHub, IssueReference, Trust
from wonka.plan.sections import already_done, person_only, refusal, too_large
from wonka.workspace import (
    FINISHED,
    HandledCommand,
    IssueLog,
    IssueWorkspace,
    handled_commands,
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
        "the comment as guidance, and implements the new plan |",
        "| `/wonka cancel` | Removes queued work, ends a running apply at a round "
        "boundary, and holds "
        "the issue until a later `/wonka apply` or `/wonka plan` |",
        "| `/wonka help` | Replies with this list |",
    ]
)
# What the log holds of the work on one branch and pull request, which a
# fresh plan starts without.
_WORK_FIELDS = (
    "branch",
    "head_commit",
    "pull_request",
    "draft_state",
    "squashed",
    "measured",
    "ci_reviewed_commit",
    "criteria",
    "bot_runs",
    "bot_stop",
    "issue_closed",
)
MISPLACED = (
    "Commands go in the pull request's conversation, not in a comment on a "
    "file or a review summary, so Wonka did not act on yours. Write it again "
    "as a comment here."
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
    def guidance(self) -> Comment | None:
        """The comment with only what follows the command's name, if anything."""
        words = bot.command_words(self.comment.body)
        if len(words) < 2 or not words[1].strip():
            return None
        return replace(self.comment, body=words[1].strip())


def _record(
    log: IssueLog, command: Command, outcome: Literal["done", "refused"]
) -> None:
    entry: HandledCommand = {
        "kind": command.comment.kind,
        "id": command.comment.id,
        "command": command.name,
        "outcome": outcome,
    }
    log.set(commands=[*log.data.get("commands", []), entry])


def _read(
    github: GitHub, reference: IssueReference, log: IssueLog, trust: Trust
) -> list[Command]:
    """Read the commands not handled yet, on the issue and its pull requests.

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
    recorded = log.data.get("pull_request")
    if recorded and log.data.get("status") == "pr_open":
        numbers.append(recorded["number"])
    superseded = log.data.get("superseded_pull_request")
    if superseded:
        if github.pull_request_state(slug, superseded["number"]) == "open":
            numbers.append(superseded["number"])
        else:
            log.data.pop("superseded_pull_request")
            log.save()
    found += [
        Command(comment, slug, number)
        for number in numbers
        for comment in github.pull_request_comments(slug, number)
    ]
    handled = handled_commands(log.data)
    return sorted(
        (
            command
            for command in found
            if bot.is_trusted_command(command.comment, trust)
            and (command.comment.kind, command.comment.id) not in handled
        ),
        key=lambda command: command.comment.id,
    )


class _Commander:
    """Carries out the commands of one issue, one at a time."""

    def __init__(
        self,
        github: GitHub,
        reference: IssueReference,
        workspace: IssueWorkspace,
        log: IssueLog,
        replan: Callable[[Comment | None], object],
    ) -> None:
        self.github = github
        self.reference = reference
        self.workspace = workspace
        self.log = log
        self.replan = replan

    def reply(self, command: Command, text: str) -> None:
        signed = bot.signed_reply(text, self.github.account.name())
        bot.post(
            "reply to a command",
            lambda: self.github.add_comment(command.slug, command.number, signed),
        )

    def run(self, command: Command, *, superseded: bool = False) -> None:
        if command.comment.kind != "conversation":
            logger.debug("command: %d is not in a conversation", command.comment.id)
            self.reply(command, MISPLACED)
            _record(self.log, command, "refused")
            return
        logger.info("command: /wonka %s from %s", command.name, command.comment.author)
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
            refused = self.apply()
            if refused and self.on_superseded(command):
                return f"{refused}\n\n{self.status_pointer()}"
            return refused
        if command.name == "plan":
            self.replan(command.guidance)
            self.log.reload()
            self.log.data.pop("retry_after_run", None)
            self.start_afresh()
            self.log.set(cancelled=False)
            return None
        if command.name == "cancel":
            self.log.set(cancelled=True)
            return None
        if command.name == "help":
            self.reply(command, HELP)
            return None
        return f"Unknown command `/wonka {command.name}`.\n\n{HELP}"

    def on_superseded(self, command: Command) -> bool:
        superseded = self.log.data.get("superseded_pull_request")
        return bool(superseded) and (command.slug, command.number) == (
            self.log.code_slug,
            superseded["number"],
        )

    def status_pointer(self) -> str:
        """Point from a superseded pull request to the issue's status comment."""
        url = self.reference.url
        comment_id = self.log.data.get("status_comment_id")
        if comment_id:
            url = f"{url}#issuecomment-{comment_id}"
        return (
            "This pull request was superseded by a new plan of the issue, which "
            f"publishes nothing; the issue's status comment says more: {url}"
        )

    def start_afresh(self) -> None:
        """Set the new plan to start on a new branch and pull request.

        An open pull request of the earlier work is closed once the new one
        opens; the runs stay in the log.
        """
        data = self.log.data
        if not data.get("branch") and not data.get("pull_request"):
            return
        recorded = data.get("pull_request")
        if recorded and data.get("status") not in FINISHED:
            data["superseded_pull_request"] = recorded
        for name in _WORK_FIELDS:
            data.pop(name, None)
        self.log.set(fresh_branch=True, status="planned")

    def apply(self) -> str | None:
        self.log.set(cancelled=False)
        path = self.workspace.plan
        if not path.is_file():
            return "There is no plan yet; Wonka writes one at its next run."
        plan = path.read_text(encoding="utf-8")
        if refusal(plan) is not None:
            return (
                "The plan refuses the issue, so there is nothing to implement. "
                "Comment `/wonka plan <guidance>` to plan it again."
            )
        split = too_large(plan)
        if split is not None:
            return (
                "The plan says the issue is too large for one pull request, so "
                "there is nothing to implement. Split the issue into these "
                f"smaller ones, or comment `/wonka plan <guidance>` to plan it "
                f"as one pull request:\n\n{split}"
            )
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
        self.log.set(retry_after_run=len(self.log.data["runs"]))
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
    commander = _Commander(github, reference, workspace, log, replan)
    commands = _read(github, reference, log, trust)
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
            superseded=index < last_cancel and command.name in ("apply", "plan"),
        )
