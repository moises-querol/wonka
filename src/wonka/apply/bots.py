"""Runs started only by bots' comments, and the stop that ends a back and forth.

A bot reviews every push and Wonka pushes in answer to every review, so the
two could go on forever without a limit.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Sequence

from wonka.git import Comment
from wonka.workspace.issue import IssueLog

logger = logging.getLogger(__name__)


def ignoring_bots(log: IssueLog) -> bool:
    """Whether bots' comments on the pull request are ignored for now."""
    return "bot_stop" in log.data


def count_run(
    log: IssueLog, trigger: str, comments: Sequence[Comment], limit: int
) -> None:
    """Count a run that starts on bots' comments only, or reset the count.

    A run that addresses a person's comment, or follows a changed plan, resets
    it; runs for CI failures or conflicts leave it as it is. At `limit`, the
    stop is recorded and bots' comments are ignored from the next call on.
    """
    if trigger == "plan_updated" or any(not comment.bot for comment in comments):
        if log.data.get("bot_runs") or ignoring_bots(log):
            logger.debug("bots: count reset")
            log.data.pop("bot_stop", None)
            log.set(bot_runs=0)
        return
    if trigger != "pr_comments" or not comments:
        return
    runs = log.data.get("bot_runs", 0) + 1
    if runs < limit:
        log.set(bot_runs=runs)
        return
    log.set(bot_runs=runs, bot_stop="stopped")
    print(
        f"{runs} runs in a row were started only by comments from bots, as many "
        "as [github] max_bot_runs allows. Later comments from bots on the pull "
        "request are ignored until a person's comment is addressed or the plan "
        "changes.",
        file=sys.stderr,
    )


def report_ignored(log: IssueLog) -> None:
    """Say that bots' comments are being ignored, when they are."""
    if ignoring_bots(log):
        print(
            f"Comments from bots are ignored: {log.data.get('bot_runs', 0)} runs "
            "in a row were started only by them. Comment as a person or change "
            "the plan to resume them.",
            file=sys.stderr,
        )
