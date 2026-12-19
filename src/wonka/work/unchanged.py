"""Leave out of a pass's output what an earlier pass already said.

A timer or cron runs `work` every few minutes, and most issues then wait for
the same thing as before. What a thread prints on an issue is held until the
issue's step logs something, writes an error, or ends. A step that only ended
prints its message when it differs from the last one on that subject.
"""

from __future__ import annotations

import logging
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import TextIO

from wonka.store import Store
from wonka.work.output import stdout_handler


class _Held:
    """What one thread has printed on its subject and not shown yet."""

    def __init__(self, subject: str) -> None:
        self.subject = subject
        self.text = ""
        self.shown = False


class _Stream:
    """Pass each write to `write`, and everything else to the stream."""

    def __init__(self, stream: TextIO, write: Callable[[str], None]) -> None:
        self.stream = stream
        self._write = write

    def write(self, text: str) -> int:
        self._write(text)
        return len(text)

    def __getattr__(self, name: str) -> object:
        return getattr(self.stream, name)


class UnchangedMessages(logging.Filter):
    """Hold each issue's output, and drop a message that says nothing new."""

    def __init__(self, store: Store, stdout: TextIO, stderr: TextIO) -> None:
        super().__init__()
        self.store = store
        self.stdout = stdout
        self.stderr = stderr
        self.dropped = 0
        self._lock = threading.Lock()
        self._thread = threading.local()

    @property
    def _held(self) -> _Held | None:
        """What this thread holds back, or None once it prints as it goes."""
        held = getattr(self._thread, "held", None)
        return None if held is None or held.shown else held

    @contextmanager
    def on(self, subject: str) -> Iterator[None]:
        """Hold what this thread prints in the block, which is about `subject`."""
        held = self._thread.held = _Held(subject)
        try:
            yield
        except BaseException:
            self._show()
            raise
        finally:
            self._thread.held = None
        if held.shown:
            # Something happened, so the next message is news even if it is
            # the same as before.
            self.store.forget_message(held.subject)
        elif not held.text:
            return
        elif self.store.record_message(held.subject, held.text):
            self.stdout.write(held.text)
            self.stdout.flush()
        else:
            with self._lock:
                self.dropped += 1

    def concerns(self, subject: str) -> None:
        """Make the held message one about `subject` instead."""
        if self._held is not None:
            self._held.subject = subject

    def _show(self) -> None:
        """Print what is held, and the rest of the block as it is written."""
        held = self._held
        if held is None:
            return
        held.shown = True
        self.stdout.write(held.text)
        self.stdout.flush()

    def write_out(self, text: str) -> None:
        if self._held is not None:
            self._held.text += text
        else:
            self.stdout.write(text)

    def write_error(self, text: str) -> None:
        self._show()
        self.stderr.write(text)

    def filter(self, record: logging.LogRecord) -> bool:
        self._show()
        return True


@contextmanager
def only_changes(store: Store) -> Iterator[UnchangedMessages | None]:
    """Hold and drop unchanged messages in the block; a terminal shows them all."""
    stdout, stderr = sys.stdout, sys.stderr
    if stdout.isatty():
        yield None
        return
    messages = UnchangedMessages(store, stdout, stderr)
    handler = stdout_handler()
    sys.stdout = _Stream(stdout, messages.write_out)
    sys.stderr = _Stream(stderr, messages.write_error)
    if handler is not None:
        handler.addFilter(messages)
    try:
        yield messages
    finally:
        sys.stdout, sys.stderr = stdout, stderr
        if handler is not None:
            handler.removeFilter(messages)
        if messages.dropped:
            print(
                f"Messages unchanged since an earlier pass: {messages.dropped}. "
                "`wonka status` shows every issue."
            )
