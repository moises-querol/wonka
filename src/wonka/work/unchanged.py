"""Leave out of a pass's log what the pass before already said.

A timer or cron runs `work` every few minutes, and most issues then wait for
the same thing as before. What a step prints on an issue is held until the
step logs progress or ends. A step that only ended prints the messages the
last one on that subject did not.
"""

from __future__ import annotations

import logging
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from wonka.output import MessageStream, set_subject, stdout_handler
from wonka.store import Store

logger = logging.getLogger(__name__)
# The subject of the messages about the whole pass, such as why it is paused.
WHOLE_RUN = "pass"
# The subject of the messages about the containers a killed run left.
CONTAINERS = "containers"


class _Held:
    """What one step has said on its subject, and what of it is not shown yet."""

    def __init__(self, subject: str) -> None:
        self.subject = subject
        self.said: list[str] = []
        self.waiting: list[tuple[int, str]] = []
        self.shown = False


# The threads an agent runs its tools on share the step's messages.
_held: ContextVar[_Held | None] = ContextVar("held", default=None)


class UnchangedMessages(logging.Filter):
    """Hold each subject's messages, and drop those that say nothing new."""

    def __init__(
        self, store: Store, stdout: MessageStream, stderr: MessageStream
    ) -> None:
        super().__init__()
        self.store = store
        self.stdout = stdout
        self.stderr = stderr
        self.dropped = 0
        self._lock = threading.RLock()

    @contextmanager
    def on(self, subject: str) -> Iterator[None]:
        """Hold what the block prints, which is about `subject`."""
        held = _Held(subject)
        token = _held.set(held)
        try:
            yield
        except BaseException:
            self._show(held)
            raise
        finally:
            _held.reset(token)
        if not held.said and not held.shown:
            return
        new = self.store.record_messages(held.subject, held.said)
        for level, message in held.waiting:
            if message in new:
                self.stdout.emit(level, message)
            else:
                with self._lock:
                    self.dropped += 1

    def concerns(self, slug: str) -> None:
        """Make the held messages ones about the repository `slug` instead."""
        held = _held.get()
        if held is not None:
            held.subject = slug
            set_subject(slug)

    def forget(self, subject: str) -> None:
        """Make the next message on `subject` a new one, whatever it says."""
        self.store.record_messages(subject, [])

    def _show(self, held: _Held) -> None:
        """Print what is held, and the rest of the block as it is written."""
        with self._lock:
            held.shown = True
            waiting, held.waiting = held.waiting, []
            for level, message in waiting:
                self.stdout.emit(level, message)

    def _hold(self, level: int, message: str) -> bool:
        """Keep the message until the step ends; return whether it waits."""
        held = _held.get()
        if held is None:
            return False
        with self._lock:
            held.said.append(message)
            if held.shown:
                return False
            held.waiting.append((level, message))
            return True

    def write_out(self, level: int, message: str) -> None:
        if not self._hold(level, message):
            self.stdout.emit(level, message)

    def write_error(self, level: int, message: str) -> None:
        """Print an error at once, and count it as said: its end is news."""
        held = _held.get()
        if held is not None:
            with self._lock:
                held.said.append(message)
        self.stderr.emit(level, message)

    def filter(self, record: logging.LogRecord) -> bool:
        """Hold a warning like a message; progress shows what is held."""
        if record.levelno == logging.INFO:
            held = _held.get()
            if held is not None:
                self._show(held)
        elif record.levelno > logging.INFO:
            return not self._hold(record.levelno, record.getMessage())
        return True


@contextmanager
def only_changes(store: Store) -> Iterator[UnchangedMessages | None]:
    """Drop unchanged messages in the block; a terminal shows them all."""
    stdout, stderr = sys.stdout, sys.stderr
    if not isinstance(stdout, MessageStream) or not isinstance(stderr, MessageStream):
        yield None
        return
    messages = UnchangedMessages(store, stdout, stderr)
    handler = stdout_handler()
    stdout.deliver, stderr.deliver = messages.write_out, messages.write_error
    if handler is not None:
        handler.addFilter(messages)
    try:
        yield messages
    finally:
        stdout.deliver, stderr.deliver = stdout.emit, stderr.emit
        if handler is not None:
            handler.removeFilter(messages)
        if messages.dropped:
            logger.debug(
                "Messages unchanged since an earlier pass: %d. "
                "`wonka status` shows every issue.",
                messages.dropped,
            )
