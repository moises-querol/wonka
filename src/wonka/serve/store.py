"""The deliveries `wonka serve` accepted and has not finished, kept on disk.

Each accepted delivery is one JSON file in `pending/`, named by the order it
came in and its `X-GitHub-Delivery` id, and written in full before GitHub is
answered. It is removed once the steps it queued finish, and its id joins a
bounded list of completed ids, so a delivery GitHub sends again starts nothing.
A stored payload stays as untrusted as the delivery it came from.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import tempfile
import threading
import uuid
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from wonka.serve.events import Payload

FOLDER = "serve_deliveries"  # not a GitHub owner: owners have no underscore
COMPLETED_KEPT = 1000
_GUID = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE
)
_NAME = re.compile(r"(?P<order>\d{12})-(?P<id>[0-9a-z-]+)\.json")


@dataclass(frozen=True)
class Delivery:
    """One accepted delivery: its safe id, its event, and its untrusted payload."""

    id: str
    event: str
    payload: Payload


def delivery_id(header: str) -> str:
    """Turn `X-GitHub-Delivery` into an id safe to put in a file name.

    GitHub sends a GUID, kept as it is; anything else is replaced by its hash,
    and a missing header by a new random id, which no later delivery repeats.
    """
    if _GUID.fullmatch(header):
        return header.lower()
    if not header:
        return str(uuid.uuid4())
    return "x-" + hashlib.sha256(header.encode("utf-8")).hexdigest()[:32]


def pending_times(root: Path) -> list[datetime]:
    """When each delivery not finished was stored under the workspace `root`,
    oldest first, read without changing a file, as another process may."""
    folder = root / FOLDER / "pending"
    times = []
    for path in folder.glob("*.json") if folder.is_dir() else ():
        if not _NAME.fullmatch(path.name):
            continue
        try:
            times.append(datetime.fromtimestamp(path.stat().st_mtime, UTC))
        except FileNotFoundError:
            continue  # it finished meanwhile
    return sorted(times)


class DeliveryStore:
    """Accepted deliveries until they finish, and the ids of finished ones."""

    def __init__(self, root: Path) -> None:
        self.pending_folder = root / FOLDER / "pending"
        self.completed_file = root / FOLDER / "completed.json"
        self.lock = threading.Lock()
        self.files: dict[str, Path] = {}
        self.completed: deque[str] = deque(self._read_completed(), COMPLETED_KEPT)
        self.order = 0
        for path in self._pending_paths():
            match = _NAME.fullmatch(path.name)
            if match:
                self.files[match["id"]] = path
                self.order = max(self.order, int(match["order"]))

    def add(self, header: str, event: str, payload: Payload) -> Delivery | None:
        """Store a delivery on disk; None when its id is stored or completed."""
        identifier = delivery_id(header)
        with self.lock:
            if identifier in self.files or identifier in self.completed:
                return None
            self.order += 1
            path = self.pending_folder / f"{self.order:012d}-{identifier}.json"
            text = json.dumps({"event": event, "payload": payload})
            _write_atomically(path, text)
            self.files[identifier] = path
        return Delivery(identifier, event, payload)

    def pending(self) -> list[Delivery]:
        """Return the stored deliveries not finished, in the order they came."""
        deliveries = []
        with self.lock:
            for identifier, path in sorted(self.files.items(), key=lambda i: i[1]):
                try:
                    stored = json.loads(path.read_text(encoding="utf-8"))
                    deliveries.append(
                        Delivery(identifier, str(stored["event"]), stored["payload"])
                    )
                except (OSError, ValueError, KeyError, TypeError) as error:
                    print(
                        f"delivery {identifier}: dropped: unreadable file ({error})",
                        file=sys.stderr,
                        flush=True,
                    )
                    self._remove(identifier)
        return deliveries

    def complete(self, identifiers: Iterable[str]) -> None:
        """Remove finished deliveries and remember their ids."""
        with self.lock:
            for identifier in identifiers:
                self._remove(identifier)
                if identifier not in self.completed:
                    self.completed.append(identifier)
            _write_atomically(self.completed_file, json.dumps(list(self.completed)))

    def _remove(self, identifier: str) -> None:
        path = self.files.pop(identifier, None)
        if path is not None:
            path.unlink(missing_ok=True)

    def _pending_paths(self) -> list[Path]:
        if not self.pending_folder.is_dir():
            return []
        for leftover in self.pending_folder.glob(".*.tmp"):
            leftover.unlink(missing_ok=True)  # a write a crash cut short
        return sorted(self.pending_folder.glob("*.json"))

    def _read_completed(self) -> list[str]:
        try:
            ids = json.loads(self.completed_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return [i for i in ids if isinstance(i, str)] if isinstance(ids, list) else []


def _write_atomically(path: Path, text: str) -> None:
    """Write a whole file or nothing: a crash leaves the old one or the new one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        Path(temporary).replace(path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
