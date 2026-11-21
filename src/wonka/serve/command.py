"""Receive GitHub webhook deliveries and take the next steps they call for."""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
from collections.abc import Callable
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from queue import Queue
from typing import cast

from wonka import sandbox
from wonka.git import GitError, GitHub, IssueReference
from wonka.serve.base import base_delivery, marker_label
from wonka.serve.events import Payload, Router, signed
from wonka.settings import (
    base_branch,
    github_account,
    label,
    prefix,
    serve_address,
    serve_workers,
    status_label_prefix,
)
from wonka.work.command import commands_step, issues_in_review, step

PATH = "/webhook"
HEALTH_PATH = "/healthz"


class StepQueue:
    """The issues waiting for their next step, taken in order by the workers.

    An issue already waiting is not added again, so a burst of deliveries
    starts one step; one added while its step runs gets exactly one more.
    Steps of different issues may run at once, but never two of one issue:
    a worker skips an issue whose step is running.
    """

    def __init__(
        self,
        take: Callable[[IssueReference], object],
        commands: Callable[[IssueReference], object],
    ) -> None:
        self.take = take
        self.commands = commands
        self.controls: list[IssueReference] = []
        self.waiting: list[IssueReference] = []
        self.running: set[IssueReference] = set()
        self.condition = threading.Condition()
        self.threads: list[threading.Thread] = []

    def add(self, reference: IssueReference) -> bool:
        """Queue an issue's next step; return False when one already waits."""
        with self.condition:
            if reference in self.waiting:
                return False
            self.waiting.append(reference)
            self.condition.notify_all()
            return True

    def cancel(self, reference: IssueReference) -> None:
        """Remove waiting work and schedule only command acknowledgements."""
        with self.condition:
            if reference in self.waiting:
                self.waiting.remove(reference)
            if reference not in self.controls:
                self.controls.append(reference)
            self.condition.notify_all()

    def _pick(self) -> tuple[IssueReference, Callable[[IssueReference], object]] | None:
        """Take the first issue not running, command acknowledgements first."""
        for queue, take in ((self.controls, self.commands), (self.waiting, self.take)):
            for reference in queue:
                if reference not in self.running:
                    queue.remove(reference)
                    return reference, take
        return None

    def run_next(self) -> None:
        """Wait for the next issue and take its step; a failure is printed."""
        with self.condition:
            while (picked := self._pick()) is None:
                self.condition.wait()
            reference, take = picked
            self.running.add(reference)
        try:
            take(reference)
        except Exception as error:  # a failed step must not stop the server
            print(
                f"{reference.url}: the step failed: {error or type(error).__name__}",
                file=sys.stderr,
                flush=True,
            )
        finally:
            with self.condition:
                self.running.discard(reference)
                self.condition.notify_all()

    def run_forever(self) -> None:
        while True:
            self.run_next()

    def start(self, workers: int) -> None:
        """Take steps on `workers` threads, so that many issues run at once."""
        for _ in range(workers):
            thread = threading.Thread(target=self.run_forever, daemon=True)
            thread.start()
            self.threads.append(thread)

    def alive(self) -> bool:
        """Whether the workers started and every one of them still runs."""
        return bool(self.threads) and all(t.is_alive() for t in self.threads)


class Receiver:
    """Answers each delivery at once, then routes it on one routing thread.

    GitHub drops a delivery it waits more than ten seconds for, and routing
    may call GitHub several times, so the request thread only checks the
    signature and the JSON before it answers; the routing thread takes the
    deliveries in the order they came and queues the steps they call for.
    """

    def __init__(self, secret: str, router: Router, queue: StepQueue) -> None:
        self.secret = secret
        self.router = router
        self.queue = queue
        self.deliveries: Queue[tuple[str, Payload]] = Queue()
        self.thread: threading.Thread | None = None

    def deliver(self, event: str, signature: str, body: bytes) -> HTTPStatus:
        """Answer one delivery and leave it to the routing thread."""
        if not signed(self.secret, body, signature):
            self.report(event, "refused: missing or wrong signature")
            return HTTPStatus.UNAUTHORIZED
        try:
            payload = json.loads(body)
        except ValueError as error:
            self.report(event, f"ignored: unreadable payload ({error})")
            return HTTPStatus.BAD_REQUEST
        self.deliveries.put((event, payload))
        return HTTPStatus.ACCEPTED

    def route_next(self) -> str:
        """Wait for the next delivery, route it, and print and return its line."""
        event, payload = self.deliveries.get()
        try:
            outcome = self._route(event, payload)
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            outcome = f"ignored: unreadable payload ({error})"
        except GitError as error:
            outcome = f"not queued: {error}"
        except Exception as error:  # a failed delivery must not stop routing
            outcome = f"not routed: {error or type(error).__name__}"
        self.report(event, outcome)
        return outcome

    def route_forever(self) -> None:
        while True:
            self.route_next()

    def start(self) -> None:
        """Route the deliveries on one thread, in the order they came."""
        self.thread = threading.Thread(target=self.route_forever, daemon=True)
        self.thread.start()

    def alive(self) -> bool:
        """Whether the routing thread and every worker thread still run."""
        routing = self.thread is not None and self.thread.is_alive()
        return routing and self.queue.alive()

    def _route(self, event: str, payload: Payload) -> str:
        """Queue the steps one delivery calls for and say what was done."""
        references = self.router.route(event, payload)
        cancelled = [
            reference
            for reference in references
            if self.router.cancels(event, payload, reference)
        ]
        if not references:
            outcome = base_delivery(
                self.router.github,
                payload,
                self.router.base,
                marker_label(status_label_prefix()),
                self.router.label,
            )
            return "no step" if outcome is None else outcome
        for reference in cancelled:
            self.queue.cancel(reference)
        return ", ".join(
            f"{reference.slug}#{reference.number} "
            + (
                "cancelled"
                if reference in cancelled
                else "queued"
                if self.queue.add(reference)
                else "already waiting"
            )
            for reference in references
        )

    @staticmethod
    def report(event: str, outcome: str) -> None:
        print(f"{event or 'unnamed event'}: {outcome}", file=sys.stderr, flush=True)


class _Handler(BaseHTTPRequestHandler):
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
        length = int(self.headers.get("Content-Length") or 0)
        status = cast(Server, self.server).receiver.deliver(
            self.headers.get("X-GitHub-Event", ""),
            self.headers.get("X-Hub-Signature-256", ""),
            self.rfile.read(length),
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
    github = GitHub(github_account())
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
    queue.start(serve_workers())
    receiver = Receiver(secret, router, queue)
    receiver.start()
    host, port = serve_address()
    server = Server((host, port), receiver)
    print(f"Listening on http://{host}:{port}{PATH}", file=sys.stderr, flush=True)
    with server:
        server.serve_forever()
    return 0
