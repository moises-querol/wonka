from __future__ import annotations

import json
from pathlib import Path

import pytest

from wonka.git import IssueReference
from wonka.workspace import budget as budget_module
from wonka.workspace.budget import daily_tokens_spent, record_daily_tokens
from wonka.workspace.issue import IssueWorkspace


def test_daily_tokens_accumulate_in_one_file_shared_by_its_repository(
    tmp_path: Path,
) -> None:
    workspace = IssueWorkspace.for_issue(
        tmp_path, IssueReference("acme", "widgets", 42)
    )
    workspace.root.mkdir(parents=True)
    assert daily_tokens_spent(workspace, "acme/widgets") == 0

    record_daily_tokens(workspace, "acme/widgets", 120)
    record_daily_tokens(workspace, "acme/widgets", 30)

    assert daily_tokens_spent(workspace, "acme/widgets") == 150
    assert daily_tokens_spent(workspace, "other/gadgets") == 0
    budget = workspace.budget("acme/widgets")
    assert json.loads(budget.read_text(encoding="utf-8"))["tokens"] == 150

    restarted = IssueWorkspace.for_issue(
        tmp_path, IssueReference("acme", "widgets", 43)
    )
    assert daily_tokens_spent(restarted, "acme/widgets") == 150


def test_a_new_utc_day_starts_the_daily_total_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    day = ["2026-01-01"]
    monkeypatch.setattr(budget_module, "_today", lambda: day[0])
    workspace = IssueWorkspace.for_issue(
        tmp_path, IssueReference("acme", "widgets", 42)
    )
    record_daily_tokens(workspace, "acme/widgets", 100)
    assert daily_tokens_spent(workspace, "acme/widgets") == 100

    day[0] = "2026-01-02"

    assert daily_tokens_spent(workspace, "acme/widgets") == 0
    record_daily_tokens(workspace, "acme/widgets", 25)
    assert daily_tokens_spent(workspace, "acme/widgets") == 25
    saved = json.loads(workspace.budget("acme/widgets").read_text(encoding="utf-8"))
    assert saved == {"day": "2026-01-02", "tokens": 25}
