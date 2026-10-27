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

from wonka import bot
from wonka.git import Comment, GitHub, IssueReference, Reaction, Trust
from wonka.implement.command import plan_hash
from wonka.plan.command import refusal
from wonka.work.status import post
from wonka.workspace import HandledCommand, IssueLog, IssueWorkspace

logger = logging.getLogger(__name__)
HELP = "\n".join(
    [
        "Commands, written as the first line of a comment on the issue or in its "
        "pull request's conversation:",
        "",
        "| Command | Effect |",
        "| --- | --- |",
        "| `/wonka apply` | Approves the plan shown in the status comment and "
        "has it carried out at the next step. Run it again to try again after "
        "a run that did not finish, or to go on after `/wonka cancel` |",
        "| `/wonka plan [guidance]` | Plans the issue again, taking the rest of "
        "the comment as guidance; clears any approval |",
        "| `/wonka cancel` | Removes queued work, ends a running step at a round "
        "boundary, and holds "
        "the issue until a later `/wonka apply` or `/wonka plan` |",
        "| `/wonka help` | Replies with this list |",
    ]
)
MISPLACED = (
    "Commands go in the pull request's conversation, not in a comment on a "
    "file or a review summary, so Wonka did not act on yours. Write it again "
    "as a comment here."
)


@dataclass(frozen=True)
class Command:
    """One `/wonka` comment, and the issue or pull request it was written on."""

    comment: Comment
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


def _handled(log: IssueLog) -> set[tuple[str, int]]:
    return {(entry["kind"], entry["id"]) for entry in log.data.get("commands", [])}


def _record(log: IssueLog, command: Command, outcome: str) -> None:
    entry: HandledCommand = {
        "kind": command.comment.kind,
        "id": command.comment.id,
        "command": command.name,
        "outcome": "done" if outcome == "done" else "refused",
    }
    log.set(commands=[*log.data.get("commands", []), entry])


def _read(
    github: GitHub, reference: IssueReference, log: IssueLog, trust: Trust
) -> list[Command]:
    """Read the commands not handled yet, on the issue and its pull request."""
    found = [
        Command(comment, reference.number)
        for comment in github.issue_comments(reference)
    ]
    recorded = log.data.get("pull_request")
    if recorded and log.data.get("status") == "pr_open":
        found += [
            Command(comment, recorded["number"])
            for comment in github.pull_request_comments(
                reference.slug, recorded["number"]
            )
        ]
    handled = _handled(log)
    return sorted(
        (
            command
            for command in found
            if bot.is_command(command.comment.body)
            and bot.REPLY_MARKER not in command.comment.body
            and command.comment.association in trust.associations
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
        replan: Callable[[Comment | None], None],
    ) -> None:
        self.github = github
        self.reference = reference
        self.workspace = workspace
        self.log = log
        self.replan = replan

    def reply(self, command: Command, text: str) -> None:
        signed = f"{bot.sign(text, self.github.account.name())}\n\n{bot.REPLY_MARKER}"
        slug = self.reference.slug
        post(
            "reply to a command",
            lambda: self.github.add_comment(slug, command.number, signed),
        )

    def react(self, command: Command, reaction: Reaction) -> None:
        slug, comment_id = self.reference.slug, command.comment.id
        post(
            "react to a command",
            lambda: self.github.react(slug, comment_id, reaction),
        )

    def run(self, command: Command, *, superseded: bool = False) -> None:
        if command.comment.kind != "conversation":
            logger.debug("command: %d is not in a conversation", command.comment.id)
            self.reply(command, MISPLACED)
            _record(self.log, command, "refused")
            return
        logger.info("command: /wonka %s from %s", command.name, command.comment.author)
        self.react(command, "eyes")
        refused = (
            "Superseded by a later `/wonka cancel`."
            if superseded
            else self.act(command)
        )
        if refused:
            self.react(command, "confused")
            self.reply(command, refused)
        else:
            self.react(command, "+1")
        _record(self.log, command, "refused" if refused else "done")

    def act(self, command: Command) -> str | None:
        """Carry out a command; return why it was refused, if it was."""
        if command.name == "apply":
            return self.apply()
        if command.name == "plan":
            self.replan(command.guidance)
            self.log.reload()
            self.log.data.pop("approved_plan_sha256", None)
            self.log.data.pop("retry_after_run", None)
            self.log.set(cancelled=False)
            return None
        if command.name == "cancel":
            self.log.set(cancelled=True)
            return None
        if command.name == "help":
            self.reply(command, HELP)
            return None
        return f"Unknown command `/wonka {command.name}`.\n\n{HELP}"

    def apply(self) -> str | None:
        self.log.set(cancelled=False)
        path = self.workspace.plan
        if not path.is_file():
            return "There is no plan to approve yet; Wonka writes one at its next run."
        plan = path.read_text(encoding="utf-8")
        if refusal(plan) is not None:
            return (
                "The plan refuses the issue, so there is nothing to implement. "
                "Comment `/wonka plan <guidance>` to plan it again."
            )
        self.log.set(
            approved_plan_sha256=plan_hash(plan),
            retry_after_run=len(self.log.data["runs"]),
            cancelled=False,
        )
        return None


def take_commands(
    github: GitHub,
    reference: IssueReference,
    workspace: IssueWorkspace,
    log: IssueLog,
    trust: Trust,
    replan: Callable[[Comment | None], None],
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
