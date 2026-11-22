from __future__ import annotations

import pytest

from wonka.bot import mentions


@pytest.mark.parametrize(
    "body",
    [
        "@wonka please look",
        "Thanks, @Wonka!",
        "cc @wonka[bot]",
        "First line\n\n(@wonka)",
    ],
)
def test_a_mention_of_the_account_anywhere_counts(body: str) -> None:
    assert mentions(body, "wonka[bot]")


@pytest.mark.parametrize(
    "body",
    [
        "Wonka should look",
        "@wonkatron please look",
        "@acme/wonka please look",
        "@wonka/team please look",
        "write to me@wonka.example",
        "@wonka-dev please look",
    ],
)
def test_other_accounts_teams_and_addresses_are_no_mention(body: str) -> None:
    assert not mentions(body, "wonka[bot]")


def test_a_user_account_is_matched_by_its_login() -> None:
    assert mentions("@octocat look", "octocat")
