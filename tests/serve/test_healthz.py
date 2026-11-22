"""`GET /healthz` says whether serve can still route deliveries and take steps."""

from __future__ import annotations

import http.client
import threading
from collections.abc import Iterator

import pytest

from wonka.git import IssueReference
from wonka.serve.command import Receiver, Server, StepQueue
from wonka.serve.store import Delivery, DeliveryStore

ISSUE = IssueReference("acme", "widgets", 42)
# A thread the test ends on purpose exits through an uncaught SystemExit.
thread_exits = pytest.mark.filterwarnings(
    "ignore::pytest.PytestUnhandledThreadExceptionWarning"
)


def _ignore(reference: IssueReference) -> None:
    """Stand in for a step the test does not look at."""


def _stop(reference: IssueReference) -> None:
    """End the worker thread that takes it, as an uncaught exit would."""
    raise SystemExit


class StoppingRouter:
    """Ends the routing thread on the first delivery it routes."""

    def route(self, event: str, payload: object) -> list[IssueReference]:
        raise SystemExit


@pytest.fixture
def receiver(store: DeliveryStore) -> Receiver:
    return Receiver("hush", StoppingRouter(), StepQueue(_stop, _ignore), store)  # type: ignore[arg-type]


@pytest.fixture
def server(receiver: Receiver) -> Iterator[Server]:
    server = Server(("127.0.0.1", 0), receiver)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def get(server: Server, path: str) -> tuple[int, bytes]:
    connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1])
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def test_healthz_answers_200_with_no_body_while_every_thread_runs(
    server: Server, receiver: Receiver
) -> None:
    receiver.queue.start(2)
    receiver.start()
    assert get(server, "/healthz") == (200, b"")


def test_healthz_answers_503_before_the_threads_start(server: Server) -> None:
    assert get(server, "/healthz") == (503, b"")


@thread_exits
def test_healthz_answers_503_once_a_worker_thread_dies(
    server: Server, receiver: Receiver
) -> None:
    receiver.queue.start(2)
    receiver.start()
    receiver.queue.add(ISSUE)
    for _ in range(500):
        if not all(t.is_alive() for t in receiver.queue.threads):
            break
        threading.Event().wait(0.01)
    assert sum(t.is_alive() for t in receiver.queue.threads) == 1
    assert get(server, "/healthz") == (503, b"")


@thread_exits
def test_healthz_answers_503_once_the_routing_thread_dies(
    server: Server, receiver: Receiver
) -> None:
    receiver.queue.start(1)
    receiver.start()
    receiver.deliveries.put(Delivery("1", "issues", {}))
    receiver.thread.join(5)
    assert receiver.queue.alive()
    assert get(server, "/healthz") == (503, b"")


@pytest.mark.parametrize("path", ["/", "/webhook", "/healthz/", "/healthz?x=1"])
def test_every_other_get_is_not_found(
    server: Server, receiver: Receiver, path: str
) -> None:
    receiver.queue.start(1)
    receiver.start()
    assert get(server, path)[0] == 404


def test_healthz_answers_503_once_serve_is_shutting_down(
    server: Server, receiver: Receiver
) -> None:
    receiver.queue.start(1)
    receiver.start()
    assert get(server, "/healthz")[0] == 200

    receiver.stop()

    assert get(server, "/healthz") == (503, b"")
