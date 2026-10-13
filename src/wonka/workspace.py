"""Per-issue workspace folders and their log."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from wonka.git import IssueReference

LOG_VERSION = 1


@dataclass(frozen=True)
class IssueWorkspace:
    """The folder holding one issue's clone, plan, and log.

    Each issue has its own folder and clone, so several issues of the same
    repository can be worked on at the same time.
    """

    root: Path

    @classmethod
    def for_issue(cls, base: Path, reference: IssueReference) -> IssueWorkspace:
        return cls(
            base / reference.owner / reference.repository / str(reference.number)
        )

    @property
    def repository(self) -> Path:
        return self.root / "repo"

    @property
    def plan(self) -> Path:
        return self.root / "plan.md"

    @property
    def log(self) -> Path:
        return self.root / "log.json"

    def read_log(self) -> dict[str, object]:
        """Return the issue's log, or an empty one when none was written yet."""
        if not self.log.is_file():
            return {}
        return json.loads(self.log.read_text(encoding="utf-8"))

    def write_log(self, log: dict[str, object]) -> None:
        """Replace the log in one step so readers never see a partial file."""
        log["updated_at"] = datetime.now(UTC).isoformat(timespec="seconds")
        temporary = self.log.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(log, indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, self.log)
