"""A spinner that shows a model request is still running."""

from __future__ import annotations

import itertools
import sys
import threading
import time
from types import TracebackType
from typing import TextIO

FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
_CLEAR_LINE = "\r\x1b[K"


class Spinner:
    """Draw a spinner and the seconds waited on stdout, when it is a terminal.

    Output that is piped or redirected stays clean, so a script still reads
    only what the command prints.
    """

    def __init__(
        self, label: str, stream: TextIO | None = None, interval: float = 0.1
    ) -> None:
        self.label = label
        self.stream = stream or sys.stdout
        self.interval = interval
        self._stopped = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None or not self.stream.isatty():
            return
        self._stopped.clear()
        self._thread = threading.Thread(
            target=self._spin, args=(time.monotonic(),), daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        """Stop drawing and clear the spinner's line."""
        if self._thread is None:
            return
        self._stopped.set()
        self._thread.join()
        self._thread = None

    def _spin(self, started: float) -> None:
        for frame in itertools.cycle(FRAMES):
            waited = int(time.monotonic() - started)
            self.stream.write(f"\r{frame} {self.label} {waited}s")
            self.stream.flush()
            if self._stopped.wait(self.interval):
                break
        self.stream.write(_CLEAR_LINE)
        self.stream.flush()

    def __enter__(self) -> Spinner:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.stop()
