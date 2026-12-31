"""Receive GitHub webhook deliveries and take the next steps they call for."""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import threading
import traceback
from collections.abc import Callable
from datetime import UTC, datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from queue import Queue
from typing import cast

from wonka import sandbox
from wonka.git import GitError, IssueReference
from wonka.model_errors import explained
from wonka.output import about, print_at, print_warning
from wonka.serve.base import base_delivery, marker_label
from wonka.serve.conditions import observations
from wonka.serve.events import Payload, Router, payload_slug
from wonka.serve.store import Delivery, DeliveryStore, delivery_id
from wonka.settings import (
    base_branch,
    forge,
    label,
    prefix,
    serve_address,
    serve_shutdown_seconds,
    serve_workers,
    status_label_prefix,
    workspace_root,
    workspace_store,
)
from wonka.store import SchemaChangedError, Store
from wonka.work.command import commands_step, step
from wonka.work.in_review import issues_in_review

PATH = "/webhook"
HEALTH_PATH = "/healthz"
# The largest delivery the server reads: GitHub sends no payload above 25 MB.
MAX_BODY_BYTES = 25 * 1024 * 1024
# How long the server waits for a silent connection's next bytes.
IDLE_TIMEOUT_SECONDS = 30
_STOP_SIGNALS = (signal.SIGTERM, signal.SIGINT)
# A routing call that fails is tried this many times in all, the delay
# between two attempts doubling from the first.
ROUTE_ATTEMPTS = 5
ROUTE_DELAY_SECONDS = 2.0


class StepQueue:
    """The issues waiting for their next step, taken in order by the workers.

    An issue already waiting is not added again, so a burst of deliveries
    starts one step; one added while its step runs gets exactly one more.
    Steps of different issues may run at once, but never two of one issue:
    a worker skips an issue whose step is running.

    Each waiting step remembers the deliveries that wait on it, and once every
    step a delivery waits on has finished, `finished` gets its id.

    A step that finds the database upgraded by a newer Wonka keeps its
    deliveries stored and calls `schema_changed`, which stops serve.
    """

    def __init__(
        self,
        take: Callable[[IssueReference], object],
        commands: Callable[[IssueReference], object],
    ) -> None:
        self.take = take
        self.commands = commands
        self.finished: Callable[[list[str]], object] = lambda deliveries: None
        self.schema_changed: Callable[[SchemaChangedError], object] = lambda error: None
        self.controls: list[IssueReference] = []
        self.waiting: list[IssueReference] = []
        self.running: set[IssueReference] = set()
        # The deliveries waiting on each queued step, keyed by whether it is
        # a command acknowledgement and by its issue; and on how many steps.
        self.holds: dict[tuple[bool, IssueReference], list[str]] = {}
        self.counts: dict[str, int] = {}
        self.stopping = False
        self.condition = threading.Condition()
        self.threads: list[threading.Thread] = []

    def add(self, reference: IssueReference, delivery: str | None = None) -> bool:
        """Queue an issue's next step; return False when one already waits."""
        with self.condition:
            added = reference not in self.waiting
            if added:
                self.waiting.append(reference)
                self.condition.notify_all()
            self._hold(False, reference, delivery)
            return added

    def cancel(self, reference: IssueReference, delivery: str | None = None) -> None:
        """Remove waiting work and schedule only command acknowledgements."""
        with self.condition:
            if reference in self.waiting:
                self.waiting.remove(reference)
            # Deliveries that waited on the removed step wait on its stand-in.
            moved = self.holds.pop((False, reference), [])
            self.holds.setdefault((True, reference), []).extend(moved)
            if reference not in self.controls:
                self.controls.append(reference)
            self._hold(True, reference, delivery)
            self.condition.notify_all()

    def queue(
        self,
        delivery: str,
        references: list[IssueReference],
        cancelled: list[IssueReference],
    ) -> list[str]:
        """Queue one delivery's steps at once; return what was done for each."""
        with self.condition:
            for reference in cancelled:
                self.cancel(reference, delivery)
            return [
                "cancelled"
                if reference in cancelled
                else "queued"
                if self.add(reference, delivery)
                else "already waiting"
                for reference in references
            ]

    def _hold(
        self, control: bool, reference: IssueReference, delivery: str | None
    ) -> None:
        if delivery is None or delivery in self.holds.get((control, reference), []):
            return
        self.holds.setdefault((control, reference), []).append(delivery)
        self.counts[delivery] = self.counts.get(delivery, 0) + 1

    def _release(self, deliveries: list[str]) -> list[str]:
        """Count one finished step off each delivery; return those now done."""
        done = []
        for delivery in deliveries:
            self.counts[delivery] -= 1
            if not self.counts[delivery]:
                del self.counts[delivery]
                done.append(delivery)
        return done

    def _pick(
        self,
    ) -> tuple[IssueReference, Callable[[IssueReference], object], bool] | None:
        """Take the first issue not running, command acknowledgements first."""
        for queue, take, control in (
            (self.controls, self.commands, True),
            (self.waiting, self.take, False),
        ):
            for reference in queue:
                if reference not in self.running:
                    queue.remove(reference)
                    return reference, take, control
        return None

    def run_next(self) -> None:
        """Wait for the next issue and take its step; a failure is printed.

        Once the queue stops, no new step is taken.
        """
        with self.condition:
            picked = None
            while not self.stopping and (picked := self._pick()) is None:
                self.condition.wait()
            if picked is None:
                return
            reference, take, control = picked
            held = self.holds.pop((control, reference), [])
            self.running.add(reference)
        ended = False  # an exit that ends the thread leaves its deliveries stored
        try:
            with about(reference):
                take(reference)
            ended = True
        except SchemaChangedError as error:
            self.schema_changed(error)
        except Exception as error:  # a failed step must not stop the server
            ended = True
            with about(reference):
                print_at(
                    logging.ERROR,
                    f"The step failed: {error or type(error).__name__}",
                    reference.url,
                )
        finally:
            with self.condition:
                done = self._release(held) if ended else []
            try:
                if done:
                    self.finished(done)
            finally:
                # Only now, as serve exits once no step is running.
                with self.condition:
                    self.running.discard(reference)
                    self.condition.notify_all()

    def run_forever(self) -> None:
        while not self.stopping:
            self.run_next()

    def start(self, workers: int) -> None:
        """Take steps on `workers` threads, so that many issues run at once."""
        for _ in range(workers):
            thread = threading.Thread(target=self.run_forever, daemon=True)
            thread.start()
            self.threads.append(thread)

    def stop(self) -> None:
        """Take no new step; the steps running go on."""
        with self.condition:
            self.stopping = True
            self.condition.notify_all()

    def drain(self, seconds: float) -> bool:
        """Wait up to `seconds` for the running steps; whether they all finished."""
        with self.condition:
            return self.condition.wait_for(lambda: not self.running, seconds)

    def alive(self) -> bool:
        """Whether the workers started and every one of them still runs."""
        return bool(self.threads) and all(t.is_alive() for t in self.threads)


def _repository(payload: object) -> str | None:
    """The repository a delivery is about, for its log line, if it names one."""
    try:
        return payload_slug(cast(Payload, payload))
    except (AttributeError, TypeError):
        return None


class Receiver:
    """Stores each delivery and answers, then routes it on one routing thread.

    GitHub drops a delivery it waits more than ten seconds for, and routing
    may call GitHub several times, so the request thread only checks the
    signature and the JSON and stores the delivery before it answers; the
    routing thread takes the deliveries in the order they came and queues
    the steps they call for. A delivery leaves the store once those finish.

    Before it routes a delivery, it keeps in `conditions`, Wonka's store,
    what the delivery says of the pull requests of issues in it.
    """

    def __init__(
        self,
        secret: str,
        router: Router,
        queue: StepQueue,
        store: DeliveryStore,
        sleep: Callable[[float], object] | None = None,
        conditions: Callable[[], Store] = workspace_store,
    ) -> None:
        self.secret = secret
        self.forge = router.forge
        self.router = router
        self.queue = queue
        self.store = store
        self.conditions = conditions
        queue.finished = store.complete
        self.stopping = threading.Event()
        # Waiting between attempts ends early once the server stops.
        self.sleep = sleep or self.stopping.wait
        self.deliveries: Queue[Delivery | None] = Queue()
        self.thread = threading.Thread(target=self.route_forever, daemon=True)
        # Why serve must exit to run again on a newer Wonka, once it must.
        self.schema_error: SchemaChangedError | None = None
        self.on_stop: Callable[[], object] = self.stop
        queue.schema_changed = self.schema_changed

    def deliver(
        self, event: str, signature: str, body: bytes, delivery: str = ""
    ) -> HTTPStatus:
        """Store one delivery, answer it, and leave it to the routing thread."""
        if self.stopping.is_set():
            self.report(event, "refused: the server is shutting down", logging.WARNING)
            return HTTPStatus.SERVICE_UNAVAILABLE
        if not self.forge.signed(self.secret, body, signature):
            self.report(event, "refused: missing or wrong signature", logging.WARNING)
            return HTTPStatus.UNAUTHORIZED
        try:
            payload = json.loads(body)
        except ValueError as error:
            self.report(
                event, f"ignored: unreadable payload ({error})", logging.WARNING
            )
            return HTTPStatus.BAD_REQUEST
        with about(_repository(payload)):
            return self._keep(event, payload, delivery)

    def _keep(self, event: str, payload: Payload, delivery: str) -> HTTPStatus:
        """Store a delivery for the routing thread, unless it came before."""
        try:
            stored = self.store.add(delivery, event, payload)
        except OSError as error:
            self.report(
                event,
                f"refused: the delivery could not be stored ({error})",
                logging.ERROR,
            )
            return HTTPStatus.INTERNAL_SERVER_ERROR
        if stored is None:
            self.report(event, f"ignored: delivery {delivery_id(delivery)} came before")
        else:
            self.deliveries.put(stored)
        return HTTPStatus.ACCEPTED

    def recover(self) -> int:
        """Queue the stored deliveries a previous run left, before any new one."""
        pending = self.store.pending()
        for delivery in pending:
            self.deliveries.put(delivery)
        if pending:
            print_at(logging.INFO, f"Routing {len(pending)} stored deliveries again")
        return len(pending)

    def route_next(self) -> str:
        """Wait for the next delivery, route it, and print and return its line.

        A `GitError` is tried again after a growing delay, up to
        `ROUTE_ATTEMPTS` times; then, or at once for a payload that lacks what
        routing reads, the delivery is dropped. Once the server stops, the
        delivery is left in the store for the next start.
        """
        delivery = self.deliveries.get()
        if delivery is None or self.stopping.is_set():
            return "stopped"
        with about(_repository(delivery.payload)):
            return self._route_stored(delivery)

    def _route_stored(self, delivery: Delivery) -> str:
        name = f"delivery {delivery.id}"
        level = logging.ERROR  # a dropped delivery is lost until GitHub resends it
        attempt = 0
        while True:
            attempt += 1
            try:
                outcome, held = self._route(delivery)
                level = logging.INFO
            except SchemaChangedError as error:
                self.schema_changed(error)
                return "stopped"
            except (KeyError, TypeError, ValueError, AttributeError) as error:
                outcome, held = f"dropped {name}: unreadable payload ({error})", False
            except GitError as error:
                if attempt < ROUTE_ATTEMPTS:
                    delay = ROUTE_DELAY_SECONDS * 2 ** (attempt - 1)
                    self.report(
                        delivery.event,
                        f"{name} not routed, trying again in {delay:g}s: {error}",
                        logging.WARNING,
                    )
                    self.sleep(delay)
                    if self.stopping.is_set():
                        return "stopped"
                    continue
                outcome = f"dropped {name} after {attempt} attempts: {error}"
                held = False
            except Exception as error:  # a failed delivery must not stop routing
                reason = error or type(error).__name__
                outcome, held = f"dropped {name}: not routed: {reason}", False
            break
        if not held:
            self.store.complete([delivery.id])
        self.report(delivery.event, outcome, level)
        return outcome

    def route_forever(self) -> None:
        while not self.stopping.is_set():
            self.route_next()

    def start(self) -> None:
        """Route the deliveries on one thread, in the order they came."""
        self.thread.start()

    def stop(self) -> None:
        """Refuse new deliveries, stop routing, and take no new step."""
        self.stopping.set()
        self.queue.stop()
        self.deliveries.put(None)

    def schema_changed(self, error: SchemaChangedError) -> None:
        """Stop serve, so it exits and runs again on the newer Wonka.

        The deliveries not done stay stored, and the next start routes them.
        """
        if self.schema_error is None:
            self.schema_error = error
            with about(None):
                print_warning(f"Stopping: {error}")
        self.on_stop()

    def alive(self) -> bool:
        """Whether serve is not stopping and every one of its threads runs."""
        return (
            not self.stopping.is_set() and self.thread.is_alive() and self.queue.alive()
        )

    def _route(self, delivery: Delivery) -> tuple[str, bool]:
        """Queue the steps a delivery calls for; say what was done and whether
        the delivery waits on a step."""
        event, payload = delivery.event, delivery.payload
        self._learn(event, payload)
        references = list(dict.fromkeys(self.router.route(event, payload)))
        cancelled = [
            reference
            for reference in references
            if self.router.cancels(event, payload, reference)
        ]
        if not references:
            outcome = base_delivery(
                self.router.forge,
                payload,
                self.router.base,
                marker_label(status_label_prefix()),
                self.router.label,
            )
            return ("no step" if outcome is None else outcome), False
        outcomes = self.queue.queue(delivery.id, references, cancelled)
        return ", ".join(
            f"{reference.slug}#{reference.number} {outcome}"
            for reference, outcome in zip(references, outcomes, strict=True)
        ), True

    def _learn(self, event: str, payload: Payload) -> None:
        """Keep what a delivery says of the pull requests of issues in the
        store; a value the store refuses is reported, and routing goes on."""
        slug = payload_slug(payload)
        found = [] if slug is None else observations(event, payload)
        at = datetime.now(UTC).isoformat(timespec="seconds")
        for seen in found:
            for reference in self.router.branch_issues(str(slug), seen.branch):
                try:
                    self.conditions().learn_pull_request(
                        reference,
                        seen.number,
                        lambda condition, seen=seen: seen.apply(condition, at),
                    )
                except ValueError as error:
                    self.report(event, f"not learned: {error}", logging.WARNING)

    @staticmethod
    def report(event: str, outcome: str, level: int = logging.INFO) -> None:
        print_at(level, f"{event or 'unnamed event'}: {outcome}")


def _body_length(header: str | None) -> int | None:
    """Return the length a Content-Length header gives, or None to refuse it.

    None when the header is missing, is not plain digits, or is above
    `MAX_BODY_BYTES`. The digits are counted first, as `int` raises on
    thousands of them.
    """
    digits = (header or "").strip()
    if not (digits.isascii() and digits.isdigit()):
        return None
    if len(digits) > len(str(MAX_BODY_BYTES)):
        return None
    length = int(digits)
    return length if length <= MAX_BODY_BYTES else None


class _Handler(BaseHTTPRequestHandler):
    # The base class puts it on the socket, and closes a connection that times out.
    timeout = IDLE_TIMEOUT_SECONDS

    def do_GET(self) -> None:
        if self.path != HEALTH_PATH:
            self._answer(HTTPStatus.NOT_FOUND)
        elif cast(Server, self.server).receiver.alive():
            self._answer(HTTPStatus.OK)
        else:
            self._answer(HTTPStatus.SERVICE_UNAVAILABLE)

    def do_POST(self) -> None:
        if self.path != PATH:
            self._answer(HTTPStatus.NOT_FOUND)
            return
        length = _body_length(self.headers.get("Content-Length"))
        if length is None:
            self._answer(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            return
        forge = cast(Server, self.server).receiver.forge
        status = cast(Server, self.server).receiver.deliver(
            self.headers.get(forge.event_header, ""),
            self.headers.get(forge.signature_header, ""),
            self.rfile.read(length),
            self.headers.get(forge.delivery_header, ""),
        )
        self._answer(status)

    def _answer(self, status: HTTPStatus) -> None:
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        """Leave each delivery's one line to the receiver."""


class Server(ThreadingHTTPServer):
    """The webhook server; created open, it serves once asked to."""

    def __init__(self, address: tuple[str, int], receiver: Receiver) -> None:
        super().__init__(address, _Handler)
        self.receiver = receiver

    def handle_error(self, request: object, client_address: tuple[str, int]) -> None:
        """Print a request that broke, such as by a closed connection, at once."""
        # The cause comes first, as a log cuts the traceback.
        cause = traceback.format_exception_only(sys.exception())[-1].strip()
        print_warning(
            f"Could not answer a request from {client_address[0]}: {cause}\n"
            f"{traceback.format_exc().rstrip()}"
        )


@explained
def run(args: argparse.Namespace) -> int:
    secret = os.getenv("WONKA_WEBHOOK_SECRET")
    if not secret:
        print(
            "wonka serve needs WONKA_WEBHOOK_SECRET, the secret of the GitHub "
            "webhook, in the environment or .env.",
            file=sys.stderr,
        )
        return 1
    sandbox.remove_leftover_containers()
    github = forge()
    router = Router(
        github,
        label(),
        prefix(),
        base_branch(),
        lambda slug: issues_in_review(github, slug),
    )
    queue = StepQueue(
        lambda reference: step(github, reference),
        lambda reference: commands_step(github, reference),
    )
    receiver = Receiver(secret, router, queue, DeliveryStore(workspace_root()))
    host, port = serve_address()
    server = Server((host, port), receiver)

    def shut_down() -> None:
        """Stop taking work, and end `serve_forever` from another thread."""
        if receiver.stopping.is_set():
            return
        with about(None):
            print_at(logging.INFO, "Shutting down")
        receiver.stop()
        threading.Thread(target=server.shutdown, daemon=True).start()

    def stop(signum: int, frame: object) -> None:
        shut_down()

    # A step or routing that finds the schema upgraded shuts serve down too.
    receiver.on_stop = shut_down
    receiver.recover()
    queue.start(serve_workers())
    receiver.start()
    handlers = {name: signal.signal(name, stop) for name in _STOP_SIGNALS}
    print_at(logging.INFO, f"Listening on http://{host}:{port}{PATH}")
    try:
        with server:
            server.serve_forever()
    finally:
        for name, handler in handlers.items():
            signal.signal(name, handler)
        receiver.stop()
    if not queue.drain(serve_shutdown_seconds()):
        print_warning(
            f"Stopped with {len(queue.running)} steps still running; the "
            "deliveries they came from stay stored for the next start"
        )
    if receiver.schema_error is not None:
        # A service manager starts serve again, on the newer Wonka.
        raise receiver.schema_error
    return 0
