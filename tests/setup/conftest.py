"""Fixtures shared by the setup tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from fake_github import FakeGH


@pytest.fixture(autouse=True)
def home_setup(fake_gh: FakeGH, monkeypatch: pytest.MonkeyPatch) -> FakeGH:
    """Point setup at `~/.wonka/config.toml` and fake a signed-in `gh`."""
    monkeypatch.delenv("WONKA_CONFIG")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    return fake_gh


@pytest.fixture
def home_env(tmp_path: Path) -> Path:
    return tmp_path / "home" / ".wonka" / ".env"
