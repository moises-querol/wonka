"""Running podman while reading its output as it comes, keeping a bounded part.

The code in a container may print without end, and podman passes all of it
on. Both streams are read at once, so neither fills its pipe and stalls the
container, and each keeps only its first HEAD_BYTES and last TAIL_BYTES: the
start for a `head -N`, the end where failures are reported. Between the two,
a line says how many bytes were left out.
"""

from __future__ import annotations

import io
import subprocess
import threading

HEAD_BYTES = 64 * 1024
TAIL_BYTES = 256 * 1024
_CHUNK_BYTES = 64 * 1024
# How long the readers get to finish once podman has ended: a process podman
# left behind may still hold a pipe open, and must not hold Wonka too.
_DRAIN_SECONDS = 5


class BoundedOutput:
    """One stream's first HEAD_BYTES and last TAIL_BYTES.

    The tail is cut back only once it reaches twice TAIL_BYTES, so a stream
    holds at most HEAD_BYTES, twice TAIL_BYTES, and one chunk.
    """

    def __init__(self) -> None:
        self._head = bytearray()
        self._tail = bytearray()
        self._omitted = 0
        self._lock = threading.Lock()

    def write(self, chunk: bytes) -> None:
        with self._lock:
            room = HEAD_BYTES - len(self._head)
            if room > 0:
                self._head += chunk[:room]
                chunk = chunk[room:]
            self._tail += chunk
            if len(self._tail) >= 2 * TAIL_BYTES:
                cut = len(self._tail) - TAIL_BYTES
                del self._tail[:cut]
                self._omitted += cut

    def text(self) -> str:
        """Return the kept bytes as text, as `subprocess.run(text=True)` would."""
        with self._lock:
            cut = max(len(self._tail) - TAIL_BYTES, 0)
            omitted = self._omitted + cut
            head, tail = bytes(self._head), bytes(self._tail[cut:])
        if not omitted:
            return _decoded(head + tail)
        marker = f"\n[{omitted} bytes of output were left out here.]\n"
        return f"{_decoded(head)}{marker}{_decoded(tail)}"


def _decoded(data: bytes) -> str:
    """Decode output, a cut character replaced, with universal newlines."""
    text = data.decode("utf-8", errors="replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _drain(stream: io.BufferedIOBase, output: BoundedOutput) -> None:
    with stream:
        while chunk := stream.read1(_CHUNK_BYTES):
            output.write(chunk)


def run(
    arguments: list[str], timeout: float | None
) -> subprocess.CompletedProcess[str]:
    """Run podman, returning its exit code and the kept part of its output.

    Like `subprocess.run`, podman is killed and `subprocess.TimeoutExpired`
    raised, with the kept output, once `timeout` passes; podman's own
    `--timeout` and `--rm` stop and remove its container.
    """
    process = subprocess.Popen(  # noqa: S603
        arguments, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    stdout, stderr = BoundedOutput(), BoundedOutput()
    readers = [
        threading.Thread(target=_drain, args=(stream, kept), daemon=True)
        for stream, kept in ((process.stdout, stdout), (process.stderr, stderr))
    ]
    for reader in readers:
        reader.start()
    try:
        returncode = process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        _stop(process, readers)
        raise subprocess.TimeoutExpired(
            arguments, timeout or 0, output=stdout.text(), stderr=stderr.text()
        ) from None
    except BaseException:
        _stop(process, readers)
        raise
    _join(readers)
    return subprocess.CompletedProcess(
        arguments, returncode, stdout.text(), stderr.text()
    )


def _stop(process: subprocess.Popen[bytes], readers: list[threading.Thread]) -> None:
    process.kill()
    process.wait()
    _join(readers)


def _join(readers: list[threading.Thread]) -> None:
    for reader in readers:
        reader.join(_DRAIN_SECONDS)
