"""A `work` pass runs the clean-up of `wonka clean` at most once a day."""

from __future__ import annotations

import logging
from datetime import timedelta

import pytest
from fake_github import FakeGitHub
from helpers import stamped

from wonka import cli
from wonka.clean import retention
from wonka.output import about
from wonka.settings import workspace_store
from wonka.work import daily_clean
from wonka.work.daily_clean import CLEAN_INTERVAL


def test_a_pass_cleans_up_after_it_took_its_issues_when_none_ran_before(
    daily_cleans: list[bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    passes_before_clean: list[str | None] = []

    cleans_before_clean: list[str | None] = []

    def clean(purge: bool) -> None:
        passes_before_clean.append(workspace_store().last_pass())
        cleans_before_clean.append(workspace_store().last_clean())
        daily_cleans.append(purge)

    monkeypatch.setattr(daily_clean, "clean", clean)

    assert cli.main(["work", "acme/widgets"]) == 0

    assert daily_cleans == [False]
    assert passes_before_clean[0] is not None
    # The time is kept as the clean-up starts.
    assert cleans_before_clean == [workspace_store().last_clean()]
    assert cleans_before_clean[0] is not None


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


@pytest.mark.parametrize("arguments", [["clean"], ["clean", "--purge"]])
def test_a_manual_clean_counts_as_the_day_s_clean_up(
    github: FakeGitHub, daily_cleans: list[bool], arguments: list[str]
) -> None:
    assert cli.main(arguments) == 0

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


def test_each_line_of_the_clean_up_is_marked_in_work_s_log(
    daily_cleans: list[bool],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def clean(purge: bool) -> None:
        print("Nothing to delete.")
        with about("acme/widgets"):
            print("Forgot the 2 lesson(s) of acme/widgets")
        logging.getLogger("wonka.clean").warning("Could not optimize the store")
        raise OSError("No space left on device")

    monkeypatch.setattr(daily_clean, "clean", clean)

    assert cli.main(["work", "acme/widgets"]) == 0

    output = capsys.readouterr()
    assert "INFO clean-up Nothing to delete." in stamped(output.out)
    assert (
        "INFO clean-up acme/widgets Forgot the 2 lesson(s) of acme/widgets"
        in stamped(output.out)
    )
    assert "WARNING clean-up Could not optimize the store" in stamped(output.out)
    assert (
        "ERROR clean-up The daily clean-up failed, and runs again in a day: "
        "No space left on device" in stamped(output.err)
    )
