from __future__ import annotations

import json
from pathlib import Path

from wonka.git import IssueReference
from wonka.workspace import IssueWorkspace


def test_each_issue_has_its_own_folder(tmp_path: Path) -> None:
    first = IssueWorkspace.for_issue(tmp_path, IssueReference("acme", "widgets", 1))
    second = IssueWorkspace.for_issue(tmp_path, IssueReference("acme", "widgets", 2))

    assert first.root == tmp_path / "acme" / "widgets" / "1"
    assert first.repository == first.root / "repo"
    assert first.plan == first.root / "plan.md"
    assert first.repository != second.repository


def test_log_round_trips_and_records_when_it_changed(tmp_path: Path) -> None:
    workspace = IssueWorkspace(tmp_path)
    assert workspace.read_log() == {}

    workspace.write_log({"status": "planned"})

    log = workspace.read_log()
    assert log["status"] == "planned"
    assert log["updated_at"]
    assert json.loads(workspace.log.read_text(encoding="utf-8")) == log
    assert list(tmp_path.iterdir()) == [workspace.log]
