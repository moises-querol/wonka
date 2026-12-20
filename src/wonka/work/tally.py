"""How a pass of issues is going: its failures, and the error that stops it."""

from __future__ import annotations

import threading
from typing import Literal

from wonka.git import UnavailableError

# How one issue's step ended; `unavailable` failed because GitHub was.
Outcome = Literal["done", "failed", "unavailable"]
# One issue alone may meet a server error that no other issue does.
_MAX_UNAVAILABLE_IN_A_ROW = 2


def failure(error: BaseException) -> Outcome:
    """Return the outcome of a step that ended with `error`."""
    return "unavailable" if isinstance(error, UnavailableError) else "failed"


class Tally:
    """The failures of a pass, shared by the threads that take its issues.

    A fatal error, or GitHub being unavailable to issue after issue, would
    fail every issue, so the threads stop taking new ones, the ones already
    running end, and the error is raised after them.
    """

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.failures = 0
        self.unavailable_in_a_row = 0
        self.fatal: Exception | KeyboardInterrupt | None = None

    def stopped(self) -> bool:
        with self.lock:
            return self.fatal is not None

    def ended(self, outcome: Outcome) -> None:
        """Count a step that ended, and stop the pass when GitHub is unavailable."""
        with self.lock:
            if outcome != "done":
                self.failures += 1
            if outcome != "unavailable":
                self.unavailable_in_a_row = 0
                return
            self.unavailable_in_a_row += 1
            if (
                self.fatal is None
                and self.unavailable_in_a_row >= _MAX_UNAVAILABLE_IN_A_ROW
            ):
                self.fatal = UnavailableError(
                    f"{self.unavailable_in_a_row} issues in a row failed because "
                    "GitHub is unavailable."
                )

    def stop(self, error: Exception | KeyboardInterrupt) -> None:
        with self.lock:
            if self.fatal is None:
                self.fatal = error
