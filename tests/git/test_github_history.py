"""The GitHub reads the history of a finished issue needs."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fake_github import FakeGh

from wonka.bot import IDENTITY
from wonka.git import PullRequestTimes, UserAccount
from wonka.git.github import GitHub

ACCOUNT = UserAccount(IDENTITY)
OPENED = "2026-10-13T09:00:00Z"
ENDED = "2026-10-14T10:00:00Z"


@pytest.mark.parametrize(
    ("response", "times"),
    [
        (
            {"state": "open", "created_at": OPENED, "merged_at": None},
            PullRequestTimes("open", OPENED, None),
        ),
        (
            {"state": "closed", "created_at": OPENED, "closed_at": ENDED},
            PullRequestTimes("closed", OPENED, ENDED),
        ),
        (
            {
                "state": "closed",
                "created_at": OPENED,
                "closed_at": ENDED,
                "merged_at": ENDED,
            },
            PullRequestTimes("merged", OPENED, ENDED),
        ),
    ],
)
def test_pull_request_times_read_the_state_and_when_it_opened_and_ended(
    gh: FakeGh, response: dict[str, Any], times: PullRequestTimes
) -> None:
    gh.responses = {"repos/acme/widgets/pulls/7": json.dumps(response)}

    assert GitHub(ACCOUNT).pull_request_times("acme/widgets", 7) == times
