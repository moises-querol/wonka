from __future__ import annotations

import pytest

from wonka.bot import IDENTITY
from wonka.git import (
    GitError,
    NotFoundError,
    UnavailableError,
    UserAccount,
    github,
    process,
)
from wonka.git.github import GitHub

ACCOUNT = UserAccount(IDENTITY)


class FlakyGh:
    """Fail a `gh` call with each of `failures` in turn, then answer."""

    def __init__(self, *failures: str) -> None:
        self.failures = list(failures)
        self.calls = 0

    def __call__(self, arguments: list[str], **kwargs: object) -> str:
        self.calls += 1
        if self.failures:
            raise GitError(self.failures.pop(0))
        return "{}"


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    waited: list[float] = []
    monkeypatch.setattr(process, "sleep", waited.append)
    return waited


BAD_GATEWAY = "gh failed: gh: Bad Gateway (HTTP 502)"


# What `gh` prints when GitHub's error answer carries no message.
UNAVAILABLE = "gh failed: gh: HTTP 503"


NOT_SENT = "gh failed: dial tcp: lookup api.github.com: no such host"


RATE_LIMITED = "gh failed: gh: API rate limit exceeded for user (HTTP 403)"


@pytest.mark.parametrize(
    "failure",
    [
        BAD_GATEWAY,
        UNAVAILABLE,
        NOT_SENT,
        RATE_LIMITED,
        "gh failed: gh: HTTP 429",
        "gh did not finish within 60 seconds.",
        "gh failed: read tcp: connection reset by peer",
        "gh failed: SSL error while reading the answer",
    ],
)
def test_a_read_is_retried_after_a_passing_failure(
    monkeypatch: pytest.MonkeyPatch, waits: list[float], failure: str
) -> None:
    fake = FlakyGh(failure)
    monkeypatch.setattr(github, "run", fake)

    GitHub(ACCOUNT)._api("a/b", "repos/a/b")

    assert fake.calls == 2
    assert len(waits) == 1


def test_a_rate_limit_waits_far_longer_than_a_network_failure(
    monkeypatch: pytest.MonkeyPatch, waits: list[float]
) -> None:
    monkeypatch.setattr(github, "run", FlakyGh(RATE_LIMITED, BAD_GATEWAY))

    GitHub(ACCOUNT)._api("a/b", "repos/a/b")

    assert waits[0] >= 30
    assert waits[1] <= 4


@pytest.mark.parametrize("method", ["POST", "PUT"])
def test_a_write_that_may_have_happened_is_not_repeated(
    monkeypatch: pytest.MonkeyPatch, waits: list[float], method: str
) -> None:
    fake = FlakyGh(BAD_GATEWAY)
    monkeypatch.setattr(github, "run", fake)

    with pytest.raises(GitError, match="HTTP 502") as raised:
        GitHub(ACCOUNT)._api("a/b", "--method", method, "repos/a/b", fields={"x": 1})

    assert fake.calls == 1
    assert waits == []
    assert str(raised.value) == BAD_GATEWAY


def test_a_comment_is_not_posted_twice_after_a_lost_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FlakyGh("gh did not finish within 60 seconds.")
    monkeypatch.setattr(github, "run", fake)

    with pytest.raises(GitError):
        GitHub(ACCOUNT).reply_in_thread("a/b", 1, 2, "Done.")

    assert fake.calls == 1


@pytest.mark.parametrize("failure", [NOT_SENT, RATE_LIMITED])
def test_a_write_github_did_not_carry_out_is_retried(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    fake = FlakyGh(failure)
    monkeypatch.setattr(github, "run", fake)

    GitHub(ACCOUNT)._api("a/b", "--method", "POST", "repos/a/b", fields={"x": 1})

    assert fake.calls == 2


@pytest.mark.parametrize(
    "arguments",
    [
        ("--method", "PATCH", "repos/a/b"),
        ("--method", "DELETE", "repos/a/b"),
        ("graphql", "--raw-field", "query=mutation { x }"),
    ],
)
def test_a_write_that_repeats_harmlessly_is_retried(
    monkeypatch: pytest.MonkeyPatch, arguments: tuple[str, ...]
) -> None:
    fake = FlakyGh(BAD_GATEWAY)
    monkeypatch.setattr(github, "run", fake)

    GitHub(ACCOUNT)._api("a/b", *arguments)

    assert fake.calls == 2


@pytest.mark.parametrize(
    ("failure", "raised"),
    [
        ("gh failed: gh: Not Found (HTTP 404)", NotFoundError),
        ("gh failed: gh: Bad credentials (HTTP 401)", GitError),
        ("gh failed: gh: Validation Failed (HTTP 422)", GitError),
    ],
)
def test_a_lasting_failure_is_raised_at_once(
    monkeypatch: pytest.MonkeyPatch,
    waits: list[float],
    failure: str,
    raised: type[Exception],
) -> None:
    fake = FlakyGh(failure)
    monkeypatch.setattr(github, "run", fake)

    with pytest.raises(raised):
        GitHub(ACCOUNT)._api("a/b", "repos/a/b")

    assert fake.calls == 1
    assert waits == []


def test_a_lasting_outage_is_explained_once_the_retries_are_spent(
    monkeypatch: pytest.MonkeyPatch, waits: list[float]
) -> None:
    fake = FlakyGh(*[UNAVAILABLE] * 9)
    monkeypatch.setattr(github, "run", fake)

    with pytest.raises(UnavailableError) as raised:
        GitHub(ACCOUNT)._api("a/b", "repos/a/b")

    assert str(raised.value) == (
        "GitHub still answers with a server error (HTTP 503) after 4 tries. The "
        "problem is on GitHub's side and usually passes on its own."
    )
    assert process.is_passing(raised.value)
    assert fake.calls == 4
    assert len(waits) == 3


def test_the_last_failure_is_raised_once_the_retries_are_spent(
    monkeypatch: pytest.MonkeyPatch, waits: list[float]
) -> None:
    fake = FlakyGh(*["gh failed: read tcp: connection reset by peer"] * 9)
    monkeypatch.setattr(github, "run", fake)

    with pytest.raises(UnavailableError, match="connection reset by peer"):
        GitHub(ACCOUNT)._api("a/b", "repos/a/b")

    assert fake.calls == 4
    assert len(waits) == 3


def test_the_longest_wait_doubles_with_each_retry(
    monkeypatch: pytest.MonkeyPatch, waits: list[float]
) -> None:
    monkeypatch.setattr(github, "run", FlakyGh(*[UNAVAILABLE] * 3))

    GitHub(ACCOUNT)._api("a/b", "repos/a/b")

    assert len(waits) == 3
    for waited, longest in zip(waits, (2, 4, 8), strict=True):
        assert longest / 2 <= waited <= longest


def test_a_spent_rate_limit_is_not_an_outage(
    monkeypatch: pytest.MonkeyPatch, waits: list[float]
) -> None:
    monkeypatch.setattr(github, "run", FlakyGh(*[RATE_LIMITED] * 9))

    with pytest.raises(GitError, match="rate limit") as raised:
        GitHub(ACCOUNT)._api("a/b", "repos/a/b")

    assert not isinstance(raised.value, UnavailableError)
