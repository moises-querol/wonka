"""Fixtures shared by the serve tests."""

from __future__ import annotations

import pytest

from wonka import settings
from wonka.serve.store import DeliveryStore


@pytest.fixture
def store() -> DeliveryStore:
    """The deliveries the receiver stores, in the test's workspace."""
    return DeliveryStore(settings.workspace_root())


@pytest.fixture
def slept() -> list[float]:
    """The delays a receiver waited between attempts, recorded, not waited."""
    return []
