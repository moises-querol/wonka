"""The GitHub reads an estimate of a milestone needs."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fake_github import FakeGh

from wonka.bot import IDENTITY
from wonka.git import GitHub, IssueReference, PullRequestTimes, UserAccount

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


def test_milestones_lists_every_title_open_or_closed(gh: FakeGh) -> None:
    gh.responses = {
        "repos/acme/widgets/milestones?state=all&per_page=100": json.dumps(
            [{"title": "v1", "number": 1}]
        )
        + json.dumps([{"title": "v2", "number": 2}])
    }

    assert GitHub(ACCOUNT).milestones("acme/widgets") == ("v1", "v2")
    assert "--paginate" in gh.calls[0]


def test_a_listed_issue_names_its_milestone(gh: FakeGh) -> None:
    issue = {"html_url": "https://github.com/acme/widgets/issues/3", "state": "open"}
    gh.responses = {
        "repos/acme/widgets/issues": json.dumps(
            [{**issue, "milestone": {"title": "v1"}}, {**issue, "milestone": None}]
        )
    }

    listed = GitHub(ACCOUNT).labelled_issues("acme/widgets", "wonka")

    assert [item.milestone for item in listed] == ["v1", ""]


def test_issue_details_read_when_the_issue_was_opened(gh: FakeGh) -> None:
    gh.responses = {
        "repos/acme/widgets/issues/3": json.dumps(
            {"title": "Add", "body": "", "state": "open", "created_at": OPENED}
        )
    }

    issue = GitHub(ACCOUNT).issue_details(IssueReference("acme", "widgets", 3))

    assert issue.created_at == OPENED
