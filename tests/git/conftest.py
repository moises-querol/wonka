"""Fixtures shared by the git tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from fake_github import FakeGh

from wonka.git import Repository, github


@pytest.fixture
def gh(monkeypatch: pytest.MonkeyPatch) -> FakeGh:
    fake = FakeGh({})
    monkeypatch.setattr(github, "run", fake)
    return fake


@pytest.fixture
def repository(origin: Path, tmp_path: Path) -> Repository:
    return Repository.clone(str(origin), tmp_path / "workspace" / "repo")
