"""Expand links to CodeRabbit Verify scenarios into the fix prompts it posted.

A Verify scenario's page on app.coderabbit.ai needs a CodeRabbit login, so a
comment that only links one says nothing Wonka can read. CodeRabbit posts each
failing scenario's fix prompt in its Verify comment on the same pull request,
and that text is what a link to the scenario stands for.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import replace

from wonka.git import Comment

AUTHOR = "coderabbitai[bot]"
# Hidden in each Verify comment CodeRabbit posts.
VERIFY_MARKER = "<!-- coderabbit-qa-agent"
# A collapsed fix prompt: its summary, then a text fence before the block ends.
_FIX_PROMPT = re.compile(
    r"<summary>[^<]*Fix prompt[^<]*</summary>"
    r"(?:(?!</details>).)*?```text\n(.*?)\n```",
    re.DOTALL,
)
# A scenario's id in a link to it; Markdown in HTML may escape `&` as `&amp;`.
_SCENARIO_LINK = re.compile(
    r"https://app\.coderabbit\.ai/\S*?[?&](?:amp;)?scenario=([\w-]+)"
)
_INTRODUCTION = (
    "CodeRabbit Verify's fix prompt for the scenario `{scenario}`, which the "
    "comment before this one links:"
)


def fix_prompts(comments: Iterable[Comment]) -> dict[str, Comment]:
    """Map each failing scenario's id to its fix prompt, the newest run's winning.

    Each prompt is a copy of the Verify comment it came from, cut down to that
    prompt. Only CodeRabbit's own Verify comments count, so no one else can
    pose as one.
    """
    verify = sorted(
        (
            comment
            for comment in comments
            if comment.bot
            and comment.author.lower() == AUTHOR
            and VERIFY_MARKER in comment.body
        ),
        key=lambda comment: (comment.updated_at, comment.id),
    )
    prompts: dict[str, Comment] = {}
    for comment in verify:
        for match in _FIX_PROMPT.finditer(comment.body):
            text = match[1].strip()
            scenario = _SCENARIO_LINK.search(text)
            if scenario:
                introduction = _INTRODUCTION.format(scenario=scenario[1])
                prompts[scenario[1]] = replace(
                    comment, body=f"{introduction}\n\n{text}", quoted=()
                )
    return prompts


def expand_scenario_links(
    comments: Sequence[Comment], every: Iterable[Comment]
) -> list[Comment]:
    """Quote with each person's comment the fix prompts of the scenarios it links.

    `every` is all the pull request's comments, where the Verify ones are
    found. A link to a scenario with no fix prompt, such as one that passed,
    leaves the comment as it is. The prompts go in `quoted`, never in the
    person's own body.
    """
    prompts = fix_prompts(every)
    return [
        comment if comment.bot else _expanded(comment, prompts) for comment in comments
    ]


def _expanded(comment: Comment, prompts: dict[str, Comment]) -> Comment:
    linked = dict.fromkeys(_SCENARIO_LINK.findall(comment.body))
    quoted = tuple(prompts[scenario] for scenario in linked if scenario in prompts)
    return replace(comment, quoted=quoted) if quoted else comment
