"""Prefix each line of output with the issue a worker thread works on."""

from __future__ import annotations

import logging
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TextIO

from wonka.git import IssueReference

_current_issue = threading.local()


def _issue_prefix() -> str:
    """Return the issue this worker thread works on, ready to print in front."""
    reference = getattr(_current_issue, "reference", None)
    return f"{reference.slug}#{reference.number}: " if reference is not None else ""


def _set_current_issue(reference: IssueReference | None) -> None:
    _current_issue.reference = reference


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
    if isinstance(stdout, _PrefixedOutput):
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
def _prefixed_by_issue(workers: int) -> Iterator[None]:
    """Prefix each line with the issue it concerns when several run at once."""
    if workers < 2:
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
