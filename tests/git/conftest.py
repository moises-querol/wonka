"""Fixtures shared by the git tests."""

from __future__ import annotations

import pytest
from helpers import FakeGh

from wonka.git import github


@pytest.fixture
def gh(monkeypatch: pytest.MonkeyPatch) -> FakeGh:
    fake = FakeGh({})
    monkeypatch.setattr(github, "run", fake)
    return fake
