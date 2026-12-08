from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fake_github import FakeGitHub
from langchain_core.language_models.fake_chat_models import FakeListChatModel

from wonka import cli
from wonka.config import ROLES
from wonka.estimate import command
from wonka.git import IssueReference, LabelledIssue
from wonka.models import ModelFactory
from wonka.settings import model_settings
from wonka.store import HistoryRow
from wonka.store.sqlite import SQLiteStore

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)


class _Clock(datetime):
    @classmethod
    def now(cls, tz: object = None) -> _Clock:
        return cls.fromtimestamp(NOW.timestamp(), UTC)


def _issue(number: int, milestone: str = "v1") -> LabelledIssue:
    return LabelledIssue(
        IssueReference("acme", "widgets", number),
        title=f"Issue {number}",
        milestone=milestone,
    )


def _merged(slug: str, model: str, count: int, tokens: int) -> list[HistoryRow]:
    """`count` merged `M` python issues: two hours of work, a day's wait."""
    return [
        HistoryRow(
            slug=slug,
            number=number,
            model=model,
            tokens=tokens,
            outcome="merged",
            planned_size="M",
            toolchains=("python",),
            working_seconds=7_200,
            started_at="2026-01-01T00:00:00+00:00",
            ended_at="2026-01-02T02:00:00+00:00",
        )
        for number in range(100, 100 + count)
    ]


@pytest.fixture
def store(tmp_path: Path) -> SQLiteStore:
    return SQLiteStore(tmp_path / "workspace" / "wonka.db")


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch) -> str:
    """The label of the model every role runs; sizing answers `S`."""
    monkeypatch.setattr(command, "datetime", _Clock)
    sizing_model = FakeListChatModel(responses=["## Category\nfeat, S"])
    monkeypatch.setattr(ModelFactory, "create", lambda settings: sizing_model)
    return model_settings(ROLES)["implement"].label


def test_the_estimate_prints_each_issue_and_the_totals(
    github: FakeGitHub,
    store: SQLiteStore,
    model: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    github.tree_paths = ["uv.lock", "app.py"]
    github.labelled = [_issue(1), _issue(2), _issue(3, "v2")]
    github.milestone_titles = ["v1", "v2"]
    github.blocked_by_links = {2: [1, 9]}
    store.save_plan(_issue(1).reference, "Edit `app.py`.\n\n## Category\nfeat, M\n")
    store.add_history(
        [
            *_merged("acme/widgets", model, 5, 2_000_000),
            *_merged("other/widgets", model, 9, 1),
        ]
    )

    assert (
        cli.main(["estimate", "acme/widgets", "--milestone", "v1", "--workers", "1"])
        == 0
    )

    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0] == (
        "Estimate of the open issues labelled `wonka` in milestone 'v1' of "
        "acme/widgets, 1 at once"
    )
    assert lines[4].split() == [
        "#1", "M", "python", "-", "2.0M", "2.0h", "1.0d",
        "2026-12-08", "11:00", "2026-12-08", "11:00", "project",
    ]  # fmt: skip
    assert lines[5].split() == [
        "#2", "S*", "python", "#1,", "acme/widgets#9", "1.5M", "20m", "1.0d",
        "2026-12-09", "11:20", "2026-12-09", "11:20", "built-in",
    ]  # fmt: skip
    assert f"Total tokens: {model} 3.5M" in lines
    assert "Longest blocked chain: #1 -> #2" in lines
    assert "Finish: 2026-12-09 11:20 (median), 2026-12-09 11:20 (80th percentile)" in (
        lines
    )
    assert "Blockers outside the estimate, assumed to finish first: acme/widgets#9" in (
        lines
    )
    assert "#3" not in out


def test_a_young_project_borrows_its_owners_history_never_another_owners(
    github: FakeGitHub,
    store: SQLiteStore,
    model: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    github.tree_paths = ["uv.lock"]
    github.labelled = [_issue(1)]
    store.save_plan(_issue(1).reference, "## Category\nfeat, M\n")
    store.add_history(
        [
            *_merged("acme/widgets", model, 2, 4_000_000),
            *_merged("acme/gadgets", model, 3, 1_000_000),
            *_merged("other/widgets", model, 9, 9_000_000),
        ]
    )

    assert cli.main(["estimate", "acme/widgets", "--workers", "2"]) == 0

    row = capsys.readouterr().out.splitlines()[4].split()
    assert row[4] == "1.0M"
    assert row[-1] == "owner"


def test_an_estimate_gathers_the_history_of_newly_finished_issues(
    github: FakeGitHub,
    store: SQLiteStore,
    model: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store.save_log(
        _issue(5).reference,
        {
            "version": 1,
            "repository": "acme/widgets",
            "status": "pr_open",
            "pull_request": {"number": 15, "url": "https://example/pr"},
            "runs": [{"run": 1, "model": model, "usage": {"x": {"input_tokens": 7}}}],
        },
    )
    github.pull_request_states[15] = "merged"

    assert cli.main(["estimate", "acme/widgets"]) == 0

    assert [row.number for row in store.history("acme")] == [5]
    assert capsys.readouterr().out == (
        "acme/widgets has no open issues labelled `wonka`.\n"
    )


def test_an_unknown_milestone_is_refused_naming_the_known_ones(
    github: FakeGitHub, model: str, capsys: pytest.CaptureFixture[str]
) -> None:
    github.labelled = [_issue(1)]
    github.milestone_titles = ["v1"]

    with pytest.raises(SystemExit):
        cli.main(["estimate", "acme/widgets", "--milestone", "v9"])

    assert "acme/widgets has no milestone 'v9'. Its milestones: 'v1'." in (
        capsys.readouterr().err
    )


def test_issues_that_need_no_work_say_so(
    github: FakeGitHub,
    store: SQLiteStore,
    model: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    github.labelled = [replace(_issue(1), milestone="")]
    store.save_plan(_issue(1).reference, "## Refused\nNot code.\n")

    assert cli.main(["estimate", "acme/widgets"]) == 0

    assert capsys.readouterr().out == (
        "acme/widgets has no work left in its open issues labelled `wonka`.\n"
    )
