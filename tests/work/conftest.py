"""Fixtures shared by the work tests."""

from __future__ import annotations

from pathlib import Path
from subprocess import CompletedProcess

import pytest
from fake_github import FakeGitHub
from helpers import StoredPlan, configure

from wonka.git import (
    IssueReference,
    LabelledIssue,
)

ISSUE = IssueReference("acme", "widgets", 42)


@pytest.fixture(autouse=True)
def fake_github(github: FakeGitHub) -> FakeGitHub:
    """Keep every work CLI test independent of the developer's GitHub login."""
    return github


@pytest.fixture
def labelled(
    planned_issue: str,
    github: FakeGitHub,
    suite_results: list[CompletedProcess[str]],
    tmp_path: Path,
) -> StoredPlan:
    """Issue 42 carries the label; return where its plan goes.

    `work` implements a plan right away, as it did before plan approval. The
    config file ends in `[github]`, so a test adds its settings without the
    header.
    """
    configure("[github]\n")
    # The issues Wonka files carry no label.
    github.filed_issues_listed = False
    github.labelled = [LabelledIssue(ISSUE)]
    github.issue_labels[42] = {"wonka"}
    return StoredPlan(tmp_path / "workspace" / "acme" / "widgets" / "42")
