"""Podman's output read from both streams into bounded buffers, with fake processes."""

from __future__ import annotations

import os
import subprocess
import threading
from typing import IO

import pytest

from wonka.sandbox import output
from wonka.sandbox.output import HEAD_BYTES, TAIL_BYTES, run

# Far more than a pipe holds, so a stream nobody reads stalls the writer.
_FLOOD_LINES = 200_000


class FloodingProcess:
    """A fake podman that writes to stdout and stderr in turn through real pipes.

    It ends after `lines` lines on each stream with a last line naming the
    stream, or, with `endless`, only when it is killed. A writer blocked on a
    full pipe never ends, as a real process would not.
    """

    def __init__(self, lines: int = _FLOOD_LINES, endless: bool = False) -> None:
        stdout_read, self._stdout = os.pipe()
        stderr_read, self._stderr = os.pipe()
        self.stdout: IO[bytes] = os.fdopen(stdout_read, "rb")
        self.stderr: IO[bytes] = os.fdopen(stderr_read, "rb")
        self.returncode: int | None = None
        self.killed = threading.Event()
        self._lines = lines
        self._endless = endless
        self._writer = threading.Thread(target=self._write, daemon=True)
        self._writer.start()

    def _write(self) -> None:
        number = 0
        while (self._endless or number < self._lines) and not self.killed.is_set():
            os.write(self._stdout, f"out {number}\n".encode())
            os.write(self._stderr, f"err {number}\n".encode())
            number += 1
        os.write(self._stdout, b"stdout end\n")
        os.write(self._stderr, b"stderr end\n")
        os.close(self._stdout)
        os.close(self._stderr)

    def wait(self, timeout: float | None = None) -> int:
        self._writer.join(timeout)
        if self._writer.is_alive():
            raise subprocess.TimeoutExpired("podman", timeout or 0)
        if self.returncode is None:
            self.returncode = 3
        return self.returncode

    def kill(self) -> None:
        self.killed.set()
        self.returncode = -9


def _start(
    monkeypatch: pytest.MonkeyPatch, process: FloodingProcess
) -> list[list[str]]:
    started: list[list[str]] = []

    def popen(arguments: list[str], **kwargs: object) -> FloodingProcess:
        started.append(arguments)
        return process

    monkeypatch.setattr(output.subprocess, "Popen", popen)
    return started


def test_a_flood_on_both_streams_is_drained_and_keeps_its_start_and_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = _start(monkeypatch, FloodingProcess())

    result = run(["podman", "run", "image"], timeout=60)

    assert started == [["podman", "run", "image"]]
    assert result.returncode == 3
    for stream, name in ((result.stdout, "out"), (result.stderr, "err")):
        assert len(stream) < HEAD_BYTES + TAIL_BYTES + 200
        assert stream.startswith(f"{name} 0\n{name} 1\n")
        assert f"\n{name} {_FLOOD_LINES - 1}\n" in stream[-100:]
        assert "bytes of output were left out here" in stream
    assert result.stdout.endswith("stdout end\n")
    assert result.stderr.endswith("stderr end\n")


def test_a_flood_past_the_timeout_kills_podman_and_keeps_the_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = FloodingProcess(endless=True)
    _start(monkeypatch, process)

    with pytest.raises(subprocess.TimeoutExpired) as stopped:
        run(["podman", "run", "image"], timeout=0.5)

    assert process.killed.is_set()
    stdout = str(stopped.value.output)
    assert len(stdout) < HEAD_BYTES + TAIL_BYTES + 200
    assert stdout.startswith("out 0\n")
    assert stdout.endswith("stdout end\n")
    assert str(stopped.value.stderr).endswith("stderr end\n")


def test_short_output_is_kept_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    _start(monkeypatch, FloodingProcess(lines=2))

    result = run(["podman", "run", "image"], timeout=60)

    assert result.stdout == "out 0\nout 1\nstdout end\n"
    assert result.stderr == "err 0\nerr 1\nstderr end\n"
