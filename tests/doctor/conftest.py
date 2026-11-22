"""Fixtures shared by the doctor tests."""

from __future__ import annotations

import pytest
from fake_github import FakeGitHub

from wonka.doctor import command as doctor
from wonka.doctor import repository


@pytest.fixture(autouse=True)
def local_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        doctor.process,
        "run",
        lambda arguments, **kwargs: f"{arguments[0]} version 1.2.3\n",
    )


@pytest.fixture(autouse=True)
def fake_github(github: FakeGitHub) -> FakeGitHub:
    """Keep every local doctor check independent of the host's gh login."""
    return github


@pytest.fixture
def diagnostics(github: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> FakeGitHub:
    monkeypatch.setattr(repository, "default_branch", lambda *args, **kwargs: "main")
    github.repository_contents[("acme/widgets", "uv.lock", "main")] = (
        b'[[package]]\nname = "pytest"\nversion = "8.0.0"\n'
    )
    return github
