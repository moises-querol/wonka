"""The store keeps accepted deliveries on disk until the steps they queued finish."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from wonka import settings
from wonka.serve import store as store_module
from wonka.serve.store import (
    FOLDER,
    Delivery,
    DeliveryStore,
    delivery_id,
    pending_times,
)

FIRST = "72d3162e-cc78-11e3-81ab-4c9367dc0958"
SECOND = "8a1f0c2e-cc78-11e3-81ab-4c9367dc0958"
PAYLOAD = {"action": "labeled", "issue": {"number": 42}}


def pending_names() -> list[str]:
    folder = settings.workspace_root() / FOLDER / "pending"
    return sorted(path.name for path in folder.iterdir())


def test_a_delivery_is_written_in_full_before_add_returns(
    store: DeliveryStore,
) -> None:
    assert store.add(FIRST, "issues", PAYLOAD) == Delivery(FIRST, "issues", PAYLOAD)

    [name] = pending_names()
    assert name == f"000000000001-{FIRST}.json"
    path = settings.workspace_root() / FOLDER / "pending" / name
    assert json.loads(path.read_text()) == {"event": "issues", "payload": PAYLOAD}


def test_a_new_store_reads_the_deliveries_back_in_the_order_they_came(
    store: DeliveryStore,
) -> None:
    store.add(SECOND, "issues", {"n": 1})
    store.add(FIRST, "push", {"n": 2})

    restarted = DeliveryStore(settings.workspace_root())

    assert restarted.pending() == [
        Delivery(SECOND, "issues", {"n": 1}),
        Delivery(FIRST, "push", {"n": 2}),
    ]
    restarted.add("", "ping", {})
    assert pending_names()[-1].startswith("000000000003-")


def test_an_id_stored_or_completed_is_not_stored_again(store: DeliveryStore) -> None:
    store.add(FIRST, "issues", PAYLOAD)

    assert store.add(FIRST, "issues", PAYLOAD) is None
    assert store.add(FIRST.upper(), "issues", PAYLOAD) is None
    store.complete([FIRST])
    assert pending_names() == []
    assert store.add(FIRST, "issues", PAYLOAD) is None
    assert DeliveryStore(settings.workspace_root()).add(FIRST, "issues", {}) is None


def test_deliveries_without_an_id_are_each_stored(store: DeliveryStore) -> None:
    first = store.add("", "issues", PAYLOAD)
    second = store.add("", "issues", PAYLOAD)

    assert first is not None
    assert second is not None
    assert first.id != second.id
    assert len(pending_names()) == 2


@pytest.mark.parametrize("header", ["../../etc/passwd", "a/b", "x" * 300, "é\n"])
def test_an_id_that_is_not_a_guid_never_names_a_path(
    store: DeliveryStore, header: str
) -> None:
    delivery = store.add(header, "issues", PAYLOAD)

    assert delivery is not None
    assert delivery.id == delivery_id(header)
    assert delivery.id.startswith("x-")
    assert len(delivery.id) == 34
    assert pending_names() == [f"000000000001-{delivery.id}.json"]
    assert store.add(header, "issues", PAYLOAD) is None


def test_only_the_latest_completed_ids_are_kept(
    store: DeliveryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store_module, "COMPLETED_KEPT", 2)
    small = DeliveryStore(settings.workspace_root())
    ids = [f"0000000{n}-0000-0000-0000-000000000000" for n in range(3)]
    for identifier in ids:
        small.add(identifier, "issues", PAYLOAD)
        small.complete([identifier])

    completed = settings.workspace_root() / FOLDER / "completed.json"
    assert json.loads(completed.read_text()) == ids[1:]


def test_an_unreadable_stored_file_is_dropped_with_a_line(
    store: DeliveryStore, capsys: pytest.CaptureFixture[str]
) -> None:
    store.add(FIRST, "issues", PAYLOAD)
    store.add(SECOND, "issues", PAYLOAD)
    folder = settings.workspace_root() / FOLDER / "pending"
    (folder / f"000000000001-{FIRST}.json").write_text("{")

    restarted = DeliveryStore(settings.workspace_root())

    assert restarted.pending() == [Delivery(SECOND, "issues", PAYLOAD)]
    assert capsys.readouterr().err.startswith(
        f"delivery {FIRST}: dropped: unreadable file"
    )
    assert pending_names() == [f"000000000002-{SECOND}.json"]


def test_a_write_a_crash_cut_short_is_removed(store: DeliveryStore) -> None:
    store.add(FIRST, "issues", PAYLOAD)
    folder = settings.workspace_root() / FOLDER / "pending"
    (folder / ".half.tmp").write_text('{"event"')

    restarted = DeliveryStore(settings.workspace_root())

    assert restarted.pending() == [Delivery(FIRST, "issues", PAYLOAD)]
    assert pending_names() == [f"000000000001-{FIRST}.json"]


def test_pending_times_say_when_each_unfinished_delivery_came(
    store: DeliveryStore,
) -> None:
    root = settings.workspace_root()
    store.add(FIRST, "issues", PAYLOAD)
    store.add(SECOND, "issues", PAYLOAD)
    folder = root / FOLDER / "pending"
    for at, path in enumerate(sorted(folder.glob("*.json"))):
        os.utime(path, (1_800_000_000 - at * 60, 1_800_000_000 - at * 60))
    leftover = folder / ".000000000003-x.json.tmp"
    leftover.write_text("{")
    store.complete([])

    assert pending_times(root) == [
        datetime.fromtimestamp(1_800_000_000 - 60, UTC),
        datetime.fromtimestamp(1_800_000_000, UTC),
    ]
    assert leftover.exists()


def test_pending_times_are_empty_before_serve_stored_any(tmp_path: Path) -> None:
    assert pending_times(tmp_path) == []
