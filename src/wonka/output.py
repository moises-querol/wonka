"""Name the issue, level, and time of what a command whose output is a log prints.

Off a terminal, where the output is a log, each message starts with its time,
its level, and the issue or repository it is about, and a long one is cut unless
it is an error or Wonka is debugging. A terminal shows messages as they are,
with the issue in front of each line when several run at once.
"""

from __future__ import annotations

import logging
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from textwrap import indent
from typing import TextIO

from wonka.git import IssueReference

# What the messages of this context are about: an issue, or a repository's slug.
# A context variable also reaches the threads an agent runs its tools on.
_subject: ContextVar[IssueReference | str | None] = ContextVar("subject", default=None)
# The part of a command the lines come from, such as `work`'s clean-up.
_part: ContextVar[str | None] = ContextVar("part", default=None)
_CONTINUATION = "  "
# The longest message a log shows whole, without its header.
MAX_MESSAGE_CHARS = 200
_ELLIPSIS = "…"
_LINK_STARTS = ("https://", "http://")


def _subject_name() -> str:
    """The subject as a log names it: `owner/repo#90`, `owner/repo`, or empty."""
    subject = _subject.get()
    if isinstance(subject, IssueReference):
        return f"{subject.slug}#{subject.number}"
    return subject or ""


def set_subject(subject: IssueReference | str | None) -> None:
    """Say what this context prints about from now on."""
    _subject.set(subject)


@contextmanager
def about(subject: IssueReference | str | None) -> Iterator[None]:
    """Say what the block prints about."""
    token = _subject.set(subject)
    try:
        yield
    finally:
        _subject.reset(token)


@contextmanager
def within(part: str) -> Iterator[None]:
    """Mark each line the block logs as coming from `part` of the command."""
    token = _part.set(part)
    try:
        yield
    finally:
        _part.reset(token)


def _cut(text: str) -> str:
    """Cut a long message between words, on one line, and keep the link it ends with."""
    if len(text) <= MAX_MESSAGE_CHARS:
        return text
    words = text.split()
    link = f" {words.pop()}" if words[-1].startswith(_LINK_STARTS) else ""
    line = " ".join(words)
    if len(line) + len(link) <= MAX_MESSAGE_CHARS:
        return line + link
    room = max(MAX_MESSAGE_CHARS - len(link) - len(_ELLIPSIS), 0)
    # One more character tells whether a word ends right at the limit.
    whole_words = line[: room + 1].rpartition(" ")[0]
    return (whole_words or line[:room]) + _ELLIPSIS + link


def _shows_whole(level: int) -> bool:
    """Whether a log shows messages of this level whole, however long."""
    return level >= logging.ERROR or logging.getLogger("wonka").isEnabledFor(
        logging.DEBUG
    )


def _stamped(level: int, text: str, at: datetime | None = None) -> str:
    """Put the header in front of the message, cut to fit; indent its other lines."""
    if not _shows_whole(level):
        text = _cut(text)
    time = (at or datetime.now()).astimezone().isoformat(timespec="seconds")
    first, newline, rest = text.partition("\n")
    header = [time, logging.getLevelName(level), _part.get(), _subject_name(), first]
    return " ".join(filter(None, header)) + newline + indent(rest, _CONTINUATION)


class _StampedFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        at = datetime.fromtimestamp(record.created)
        return _stamped(record.levelno, super().format(record), at)


class MessageStream:
    """Write each message, such as one `print`, with a header of its own.

    A message ends with the write that ends its last line. Each thread builds
    its own, so messages of several threads never mix.
    """

    def __init__(self, stream: TextIO, level: int) -> None:
        self.stream = stream
        self.level = level
        # Takes each whole message; the stream prints it unless told otherwise.
        self.deliver: Callable[[int, str], None] = self.emit
        self._thread = threading.local()

    def write(self, text: str) -> int:
        self._thread.pending = getattr(self._thread, "pending", "") + text
        if text.endswith("\n"):
            self._end_message()
        return len(text)

    def _end_message(self) -> None:
        message = getattr(self._thread, "pending", "").strip("\n")
        self._thread.pending = ""
        if message:
            self.deliver(self.level, message)

    def emit(self, level: int, message: str) -> None:
        self.stream.write(f"{_stamped(level, message)}\n")
        self.stream.flush()

    def flush(self) -> None:
        self._end_message()
        self.stream.flush()

    def __getattr__(self, name: str) -> object:
        return getattr(self.stream, name)


class _PrefixedOutput:
    """Write each line with the issue the current worker thread works on."""

    def __init__(self, stream: TextIO) -> None:
        self.stream = stream
        self._lock = threading.Lock()
        self._at_line_start = True

    def write(self, text: str) -> int:
        with self._lock:
            for number, part in enumerate(text.split("\n")):
                if number:
                    self.stream.write("\n")
                    self._at_line_start = True
                self._write(part)
        return len(text)

    def _write(self, part: str) -> None:
        """Write one line's text, in front of it the issue the thread works on."""
        if not part:
            return
        if self._at_line_start:
            self.stream.write(_issue_prefix())
            self._at_line_start = False
        self.stream.write(part)

    def flush(self) -> None:
        self.stream.flush()

    def isatty(self) -> bool:
        return self.stream.isatty()

    def __getattr__(self, name: str) -> object:
        return getattr(self.stream, name)


def _issue_prefix() -> str:
    """Return what this worker thread works on, ready to print in front."""
    name = _subject_name()
    return f"{name}: " if name else ""


class _IssuePrefixFilter(logging.Filter):
    """Put the issue a worker thread works on in front of each log message."""

    def filter(self, record: logging.LogRecord) -> bool:
        prefix = _issue_prefix()
        if prefix:
            record.msg = f"{prefix}{record.msg}"
        return True


def stdout_handler() -> logging.StreamHandler | None:
    """Return the handler that writes Wonka's steps to stdout, if any.

    It writes to the stream itself, also while `sys.stdout` is wrapped.
    """
    stdout = sys.stdout
    if isinstance(stdout, _PrefixedOutput | MessageStream):
        stdout = stdout.stream
    return next(
        (
            handler
            for handler in logging.getLogger("wonka").handlers
            if isinstance(handler, logging.StreamHandler) and handler.stream is stdout
        ),
        None,
    )


@contextmanager
def stamped_output() -> Iterator[None]:
    """Give each message of the block its header, unless stdout is a terminal."""
    stdout, stderr = sys.stdout, sys.stderr
    if stdout.isatty():
        yield
        return
    handler = stdout_handler()
    formatter = handler.formatter if handler is not None else None
    if handler is not None:
        handler.setFormatter(_StampedFormatter())
    sys.stdout = MessageStream(stdout, logging.INFO)
    sys.stderr = MessageStream(stderr, logging.ERROR)
    try:
        yield
    finally:
        sys.stdout.flush()
        sys.stderr.flush()
        sys.stdout, sys.stderr = stdout, stderr
        if handler is not None:
            handler.setFormatter(formatter)


def is_stamped() -> bool:
    """Whether each message names its subject, so no text needs to."""
    return isinstance(sys.stdout, MessageStream)


def print_at(level: int, text: str, name: object = None) -> None:
    """Print a message with its level in a log, errors on stderr.

    Elsewhere, such as on a terminal, it goes to stderr as it is, after the
    `name` of what it is about, which a log's header gives.
    """
    stream = sys.stderr if level >= logging.ERROR else sys.stdout
    if isinstance(stream, MessageStream):
        stream.deliver(level, text)
        return
    shown = text if name is None else f"{name}: {text}"
    print(shown, file=sys.stderr, flush=True)


def print_warning(text: str, name: object = None) -> None:
    """Print a problem Wonka carries on from, as `print_at` does."""
    print_at(logging.WARNING, text, name)


def print_issue(reference: IssueReference) -> None:
    """Print the issue the next lines are about, unless each one names it."""
    if not is_stamped():
        print(f"Issue {reference.url}", flush=True)


def print_error(subject: IssueReference | str, error: Exception) -> None:
    """Print the failure of an issue or a repository on stderr."""
    name = subject.url if isinstance(subject, IssueReference) else subject
    with about(subject):
        print_at(logging.ERROR, str(error) or type(error).__name__, name)


@contextmanager
def prefixed_by_issue(workers: int) -> Iterator[None]:
    """Prefix a terminal's lines with their issue when several run at once."""
    if workers < 2 or is_stamped():
        yield
        return
    stream = sys.stdout
    handler = stdout_handler()
    prefix_filter = _IssuePrefixFilter()
    sys.stdout = _PrefixedOutput(stream)
    if handler is not None:
        handler.addFilter(prefix_filter)
    try:
        yield
    finally:
        sys.stdout = stream
        if handler is not None:
            handler.removeFilter(prefix_filter)
