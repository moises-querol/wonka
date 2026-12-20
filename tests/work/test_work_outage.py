"""How a pass ends when GitHub stays unavailable after the retries."""

from __future__ import annotations

import pytest
from fake_github import FakeGitHub

from wonka import cli
from wonka.git import GitError, IssueReference, LabelledIssue, UnavailableError
from wonka.work import command as work_command

ISSUES = [IssueReference("acme", "widgets", number) for number in range(42, 47)]
OUTAGE = UnavailableError("GitHub still answers with HTTP 503.")
STOPPED = "Stopped this pass, and the next one tries again: "


class Steps:
    """Take each issue's step, failing with the error `failures` gives it."""

    def __init__(self, failures: dict[int, Exception]) -> None:
        self.failures = failures
        self.taken: list[int] = []

    def __call__(self, github: FakeGitHub, reference: IssueReference) -> int:
        self.taken.append(reference.number)
        if reference.number in self.failures:
            raise self.failures[reference.number]
        return 0


def take(
    github: FakeGitHub, monkeypatch: pytest.MonkeyPatch, failures: dict[int, Exception]
) -> list[int]:
    github.labelled = [LabelledIssue(issue) for issue in ISSUES]
    steps = Steps(failures)
    monkeypatch.setattr(work_command, "_work_on", steps)
    assert cli.main(["work", "acme/widgets"]) == 1
    return steps.taken


def test_two_issues_in_a_row_that_meet_an_outage_stop_the_pass(
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    taken = take(github, monkeypatch, dict.fromkeys(range(42, 47), OUTAGE))

    assert taken == [42, 43]
    assert (
        f"{STOPPED}2 issues in a row failed because GitHub is unavailable."
        in capsys.readouterr().err
    )


@pytest.mark.parametrize(
    "failures",
    [
        {42: OUTAGE, 44: OUTAGE, 46: OUTAGE},
        {42: OUTAGE, 43: GitError("gh failed: HTTP 404"), 44: OUTAGE},
        dict.fromkeys(range(42, 47), GitError("gh failed: HTTP 404")),
    ],
    ids=["apart", "another failure between", "no outage"],
)
def test_other_failures_do_not_stop_the_pass(
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failures: dict[int, Exception],
) -> None:
    assert take(github, monkeypatch, failures) == [42, 43, 44, 45, 46]
    assert STOPPED not in capsys.readouterr().err


def test_an_outage_while_listing_a_repository_stops_the_pass_at_once(
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    github.listing_errors["acme/widgets"] = OUTAGE

    assert take(github, monkeypatch, {}) == []

    errors = capsys.readouterr().err
    assert errors.count("HTTP 503") == 1
    assert f"{STOPPED}{OUTAGE}" in errors
