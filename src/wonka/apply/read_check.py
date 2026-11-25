"""The read check: a word hidden in Wonka's review comments for a person to reply with.

With `[github]` `read_check`, a green pull request gets a few review comments
on its changed lines, and one of them holds a word that does not belong. The
pull request stays a draft, and unmerged, until a trusted person replies on it
with that word. A push that changes the pull request's changes, told by their
stable patch id, retires the word and any confirmation; one that only brings
the branch up to date with its base keeps both.

The pull request's head carries the commit status `wonka/read-check`, which
branch protection can require: `pending` while the check is open and
`success` once it passed. Its description names neither the word nor the
comment holding it.
"""

from __future__ import annotations

import logging
import re
import secrets
from dataclasses import dataclass, field
from functools import partial

from wonka import bot, prompts
from wonka.agent import complete
from wonka.apply.comments import mark_checked
from wonka.git import Comment, GitError, GitHub, PullRequest, Repository, Trust
from wonka.git.statuses import StatusState
from wonka.models import ModelFactory, ModelSettings
from wonka.settings import read_check
from wonka.workspace.issue import IssueLog, record_times
from wonka.workspace.log import ReadCheck, ReadCheckStatus, new_model_call

logger = logging.getLogger(__name__)
# Words that belong in no sentence about code.
WORDS = (
    "accordion",
    "avalanche",
    "banjo",
    "cucumber",
    "dinosaur",
    "eggplant",
    "flamingo",
    "giraffe",
    "gondola",
    "hamster",
    "harmonica",
    "igloo",
    "jellyfish",
    "kangaroo",
    "ketchup",
    "lobster",
    "mango",
    "marmalade",
    "narwhal",
    "octopus",
    "pelican",
    "pineapple",
    "porcupine",
    "pretzel",
    "quokka",
    "raccoon",
    "saxophone",
    "sombrero",
    "tambourine",
    "toucan",
    "trampoline",
    "trombone",
    "vulture",
    "waffle",
    "walrus",
    "xylophone",
    "zeppelin",
)
STILL_OPEN = (
    "The read check of this pull request is still open, so it stays a draft "
    "until it passes."
)
STATUS_DESCRIPTIONS: dict[StatusState, str] = {
    "pending": "Waits for a reviewer to reply to the read check",
    "success": "A reviewer passed the read check",
}
_FEWEST, _MOST = 2, 4
# How much of the changes the comments are written from.
_MAX_PARTS, _MAX_PART_LINES = 60, 40
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
_ANSWER = re.compile(r"^\s*(\d+)\s*[:.)-]\s*(\S.*)$")


@dataclass
class Part:
    """One hunk of a diff: its file, its first added line, and its lines."""

    path: str
    line: int = 0
    lines: list[str] = field(default_factory=list)


def changed_parts(diff: str) -> list[Part]:
    """Split a diff into its hunks that add lines, which comments can go on."""
    parts: list[Part] = []
    path: str | None = None
    current: Part | None = None
    line = 0
    for text in diff.splitlines():
        if text.startswith("diff --git "):
            path, current = None, None
            continue
        if current is None and text.startswith("+++ "):
            path = text[6:] if text.startswith("+++ b/") else None
            continue
        hunk = _HUNK.match(text)
        if hunk:
            current = Part(path) if path else None
            if current:
                parts.append(current)
            line = int(hunk[1])
            continue
        if current is None:
            continue
        if text.startswith("+"):
            current.line = current.line or line
            line += 1
        elif text.startswith(" "):
            line += 1
        elif not text.startswith("-"):
            continue
        current.lines.append(text)
    return [part for part in parts if part.line]


def words(text: str) -> set[str]:
    """The words of a text in lower case, punctuation and case ignored."""
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def hide(text: str, word: str) -> str:
    """Put a word between two words of a text, at a random place out of code."""
    pieces = text.split(" ")
    places = [
        index
        for index in range(1, len(pieces))
        if " ".join(pieces[:index]).count("`") % 2 == 0
    ]
    if not places:
        return f"{text} {word}"
    index = secrets.choice(places)
    return " ".join([*pieces[:index], word, *pieces[index:]])


def comment_texts(
    model: ModelSettings, plan: str, parts: list[Part], count: int
) -> tuple[list[tuple[Part, str]], dict[str, object]]:
    """Have the model explain why `count` of the parts were changed.

    Returns each part it chose with its comment, at most `count` and one per
    part, and the token usage. A line naming no part is dropped.
    """
    numbered = "\n\n".join(
        prompts.fence(
            "diff",
            "\n".join(part.lines[:_MAX_PART_LINES]),
            number=number,
            path=part.path,
        )
        for number, part in enumerate(parts, start=1)
    )
    text, usage = complete(
        model=ModelFactory.create(model),
        system_prompt=prompts.load("read_check.md"),
        request="\n\n".join(
            [
                prompts.fence("plan", plan),
                f"Changes:\n{numbered}",
                f"Write {count} comments.",
            ]
        ),
    )
    chosen: dict[int, str] = {}
    for match in map(_ANSWER.match, text.splitlines()):
        if match and 1 <= int(match[1]) <= len(parts) and len(chosen) < count:
            chosen.setdefault(int(match[1]), match[2].strip())
    return [(parts[number - 1], comment) for number, comment in chosen.items()], usage


def is_open(log: IssueLog) -> bool:
    """Whether the read check holds the pull request back: on, and not passed."""
    return read_check() and "confirmed" not in log.data.get("read_check", {})


def _changes(
    repository: Repository, pull_request: PullRequest
) -> tuple[str, str] | None:
    """The pull request's diff and its patch id, or None when they cannot be read."""
    try:
        diff = repository.branch_diff(pull_request.head_commit)
        return diff, repository.patch_id(diff)
    except GitError as error:
        logger.debug("read check: the changes cannot be read: %s", error)
        return None


def follow(
    github: GitHub,
    repository: Repository,
    slug: str,
    pull_request: PullRequest | None,
    log: IssueLog,
    trust: Trust,
) -> None:
    """Keep the read check in step with the pull request and its new replies.

    Changes that differ from the word's retire it and its confirmation. A
    trusted reply holding the word confirms the read and is checked off, so
    it starts no run; any other reply in a thread of Wonka's read check
    comments is told the check is still open. The head's commit status
    follows: `pending` after new changes, the check's state otherwise.
    """
    state = log.data.get("read_check")
    if not read_check() or pull_request is None or state is None:
        return
    changes = _changes(repository, pull_request)
    if changes is None:
        return
    if changes[1] != state["patch_id"]:
        # Only the word goes: the comment's sentence still explains the change.
        bot.post(
            "remove the read check's word",
            partial(github.edit_review_comment, slug, state["comment"], state["text"]),
        )
        log.data.pop("read_check")
        log.save()
        # Planting the next word sets `pending` again should this write fail.
        _set_status(github, slug, pull_request.head_commit, "pending")
        print("The pull request's changes changed, so its read check starts again.")
        return
    state["head"] = pull_request.head_commit
    if "confirmed" not in state:
        _read_replies(github, slug, pull_request, log, trust, state)
    _show_status(github, slug, state)
    log.set(read_check=state)


def _set_status(github: GitHub, slug: str, head: str, state: StatusState) -> bool:
    """Set the read check's commit status on a head; a refusal is printed."""
    return bot.attempt(
        f"set the read check's commit status on {head[:7]}",
        partial(
            github.set_commit_status, slug, head, state, STATUS_DESCRIPTIONS[state]
        ),
    )


def _show_status(github: GitHub, slug: str, state: ReadCheck) -> None:
    """Have the check's head show its state, unless GitHub accepted it already."""
    status: StatusState = "success" if "confirmed" in state else "pending"
    wanted = ReadCheckStatus(head=state["head"], state=status)
    if state.get("status") != wanted and _set_status(
        github, slug, state["head"], status
    ):
        state["status"] = wanted


def _read_replies(
    github: GitHub,
    slug: str,
    pull_request: PullRequest,
    log: IssueLog,
    trust: Trust,
    state: ReadCheck,
) -> None:
    """Confirm the read from a trusted reply holding the word, or answer the rest."""
    for comment in github.pull_request_comments(slug, pull_request.number):
        if comment.bot or bot.REPLY_MARKER in comment.body:
            continue
        if trust.trusts(comment) and state["word"] in words(comment.body):
            state["confirmed"] = {
                "by": comment.author,
                "head": pull_request.head_commit,
                "comment": comment.id,
            }
            mark_checked(log, [comment], "skipped")
            print(f"{comment.author} passed the pull request's read check.")
            break
        if _unanswered_reply(comment, state):
            _say_still_open(github, slug, pull_request, comment)
            state["answered"].append(comment.id)


def _unanswered_reply(comment: Comment, state: ReadCheck) -> bool:
    return (
        comment.kind == "review_comment"
        and comment.in_reply_to in state["comments"]
        and comment.id not in state["answered"]
    )


def _say_still_open(
    github: GitHub, slug: str, pull_request: PullRequest, comment: Comment
) -> None:
    bot.post(
        f"reply to comment {comment.id}",
        partial(
            github.reply_in_thread,
            slug,
            pull_request.number,
            comment.in_reply_to or comment.id,
            bot.signed_reply(STILL_OPEN, github.account.name()),
        ),
    )


def plant(
    github: GitHub,
    repository: Repository,
    slug: str,
    pull_request: PullRequest,
    log: IssueLog,
    model: ModelSettings,
    plan: str,
) -> None:
    """Post review comments on the pull request's changes, one holding the word.

    Only once per set of changes: a check already planted is left alone. The
    model call is kept in the last run, so the daily budget counts it.
    """
    if not read_check() or "read_check" in log.data:
        return
    changes = _changes(repository, pull_request)
    if changes is None:
        return
    diff, patch = changes
    parts = changed_parts(diff)[:_MAX_PARTS]
    if not parts:
        return
    count = min(len(parts), _FEWEST + secrets.randbelow(_MOST - _FEWEST + 1))
    call = new_model_call("read_check", model)
    log.data["runs"][-1].setdefault("model_calls", []).append(call)
    with record_times(call, log.save):
        chosen, call["usage"] = comment_texts(model, plan, parts, count)
    log.save()
    if not chosen:
        print("Could not write the read check's comments; the next call tries again.")
        return
    taken = words(diff) | {word for _, text in chosen for word in words(text)}
    word = secrets.choice([word for word in WORDS if word not in taken])
    holder = secrets.randbelow(len(chosen))
    name = github.account.name()
    bodies = [
        bot.signed_reply(hide(text, word) if index == holder else text, name)
        for index, (_, text) in enumerate(chosen)
    ]
    try:
        posted = github.add_review(
            slug,
            pull_request.number,
            pull_request.head_commit,
            [
                (part.path, part.line, body)
                for (part, _), body in zip(chosen, bodies, strict=True)
            ],
        )
    except GitError as error:
        print(f"Could not post the read check's comments: {error}")
        return
    holding = next(
        (comment for comment in posted if comment.body == bodies[holder]),
        posted[holder],
    )
    state = ReadCheck(
        word=word,
        head=pull_request.head_commit,
        patch_id=patch,
        comments=[comment.id for comment in posted],
        comment=holding.id,
        text=bot.signed_reply(chosen[holder][1], name),
        answered=[],
    )
    _show_status(github, slug, state)
    log.set(read_check=state)
    print(
        f"Posted {len(posted)} review comment(s) for the read check; the pull "
        "request stays a draft until a person passes it."
    )
