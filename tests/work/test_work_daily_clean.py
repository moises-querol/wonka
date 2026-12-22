"""A `work` pass runs the clean-up of `wonka clean` at most once a day."""

from __future__ import annotations

from datetime import timedelta

import pytest
from fake_github import FakeGitHub

from wonka import cli
from wonka.clean import retention
from wonka.settings import workspace_store
from wonka.work import daily_clean
from wonka.work.daily_clean import CLEAN_INTERVAL


def test_a_pass_cleans_up_after_it_took_its_issues_when_none_ran_before(
    daily_cleans: list[bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    passes_before_clean: list[str | None] = []

    def clean(purge: bool) -> None:
        passes_before_clean.append(workspace_store().last_pass())
        daily_cleans.append(purge)

    monkeypatch.setattr(daily_clean, "clean", clean)

    assert cli.main(["work", "acme/widgets"]) == 0

    assert daily_cleans == [False]
    assert passes_before_clean[0] is not None
    assert workspace_store().last_clean() is not None


def test_a_pass_skips_the_clean_up_within_a_day_of_the_last(
    daily_cleans: list[bool],
) -> None:
    an_hour_ago = retention.now() - timedelta(hours=1)
    workspace_store().record_clean(an_hour_ago)

    assert cli.main(["work", "acme/widgets"]) == 0
    assert cli.main(["work", "acme/widgets"]) == 0

    assert daily_cleans == []
    assert workspace_store().last_clean() == an_hour_ago.isoformat(timespec="seconds")


def test_a_pass_cleans_up_once_a_day_has_gone_since_the_last(
    daily_cleans: list[bool],
) -> None:
    workspace_store().record_clean(
        retention.now() - CLEAN_INTERVAL - timedelta(minutes=1)
    )

    assert cli.main(["work", "acme/widgets"]) == 0
    assert cli.main(["work", "acme/widgets"]) == 0

    assert daily_cleans == [False]


def test_a_manual_clean_counts_as_the_day_s_clean_up(
    github: FakeGitHub, daily_cleans: list[bool]
) -> None:
    assert cli.main(["clean"]) == 0

    assert cli.main(["work", "acme/widgets"]) == 0

    assert daily_cleans == []


def test_a_failed_clean_up_is_logged_and_fails_neither_the_pass_nor_the_next(
    daily_cleans: list[bool],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fails(purge: bool) -> None:
        daily_cleans.append(purge)
        raise OSError("No space left on device")

    monkeypatch.setattr(daily_clean, "clean", fails)

    assert cli.main(["work", "acme/widgets"]) == 0
    assert cli.main(["work", "acme/widgets"]) == 0

    assert (
        "The daily clean-up failed, and runs again in a day: No space left on device"
        in capsys.readouterr().err
    )
    assert daily_cleans == [False]
