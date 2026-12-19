"""Requests to the JSON APIs that say what is known of a package.

What they answer is untrusted, so its size, the time it takes, and its shape are
bounded here, redirects are not followed, and no error quotes it.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from time import monotonic, sleep
from typing import Any, Self, TypeVar

import httpx2

from wonka.retry import RETRIES, backoff

logger = logging.getLogger(__name__)
A = TypeVar("A")
T = TypeVar("T")
Json = dict[str, Any]
# Called with the pairs of each JSON object, returns what to keep of it.
Keep = Callable[[list[tuple[str, Any]]], Json]
MAX_BYTES = 32 * 1024 * 1024
# OSV itself gives up on a batch after 35 seconds.
_TIMEOUT = 60
# A firewall that drops the connection is found sooner.
_CONNECT_TIMEOUT = 10
# All requests of one check end by then, however slowly they are answered.
MAX_SECONDS = 600
# Requests sent at once.
WORKERS = 8
# What an API answers on something it does not have, or no more.
_MISSING = {httpx2.codes.NOT_FOUND, httpx2.codes.GONE}


class ApiError(Exception):
    """An API gave no usable answer; the message holds none of its text.

    `status` is the HTTP status that refused the request, if one did.
    """

    status: int | None = None


class JsonApi:
    """One API, with retries and one time limit over all its requests.

    Every failure is raised as `error`, whose message names the API.
    """

    def __init__(
        self,
        name: str,
        url: str,
        error: type[ApiError],
        transport: httpx2.BaseTransport | None = None,
        *,
        max_bytes: int | None = None,
    ) -> None:
        self._name = name
        self._max_bytes = MAX_BYTES if max_bytes is None else max_bytes
        self._url = url
        self._error = error
        self._ends = monotonic() + MAX_SECONDS
        self._client = httpx2.Client(
            timeout=httpx2.Timeout(_TIMEOUT, connect=_CONNECT_TIMEOUT),
            follow_redirects=False,
            transport=transport,
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self._client.close()

    def request(
        self,
        method: str,
        path: str,
        body: Json | None = None,
        *,
        keep: Keep | None = None,
    ) -> Json:
        return self._parse(self._answer(method, path, body), keep)

    def data(self, path: str) -> bytes:
        """Return an answer as it is."""
        return self._answer("GET", path)

    def text(self, path: str) -> str:
        """Return an answer that is plain text."""
        try:
            return self.data(path).decode("utf-8")
        except UnicodeDecodeError as error:
            raise self.unreadable("it is not text") from error

    def _answer(self, method: str, path: str, body: Json | None = None) -> bytes:
        problem, status = "", None
        for retry in range(1, RETRIES + 2):
            try:
                status, content = self._send(method, path, body)
            except httpx2.RequestError as error:
                problem, status = (
                    f"it could not be reached ({type(error).__name__})",
                    None,
                )
            else:
                if status == httpx2.codes.OK:
                    return content
                problem = f"it answered {status}"
                if not _is_temporary(status):
                    break
            if retry <= RETRIES:
                sleep(backoff(retry))
        failure = self._error(
            f"{self._name} could not check the packages: {problem} on {path}."
        )
        failure.status = status
        raise failure

    def unreadable(self, reason: str) -> ApiError:
        return self._error(f"{self._name}'s answer cannot be read: {reason}.")

    def objects(self, data: Json, key: str) -> list[Json]:
        """Return a list of objects, empty when missing."""
        return self._items(data, key, dict, "objects")

    def strings(self, data: Json, key: str) -> list[str]:
        """Return a list of texts, empty when missing."""
        return self._items(data, key, str, "text")

    def _items(self, data: Json, key: str, kind: type, what: str) -> list[Any]:
        items = data.get(key)
        if items is None:
            return []
        if not isinstance(items, list):
            raise self.unreadable(f"{key} is not a list")
        if not all(isinstance(item, kind) for item in items):
            raise self.unreadable(f"{key} holds something other than {what}")
        return items

    def _parse(self, content: bytes, keep: Keep | None) -> Json:
        try:
            data = json.loads(content, object_pairs_hook=keep)
        except (ValueError, RecursionError) as error:
            raise self.unreadable("it is not JSON") from error
        if not isinstance(data, dict):
            raise self.unreadable("it is not a JSON object")
        return data

    def _send(self, method: str, path: str, body: Json | None) -> tuple[int, bytes]:
        """Send a request and read its answer, within the size and time limits."""
        self._check_time()
        content = bytearray()
        with self._client.stream(method, f"{self._url}{path}", json=body) as response:
            if response.status_code == httpx2.codes.OK:
                for chunk in response.iter_bytes():
                    self._check_time()
                    content += chunk
                    if len(content) > self._max_bytes:
                        raise self._error(
                            f"{self._name}'s answer on {path} is too large."
                        )
            return response.status_code, bytes(content)

    def _check_time(self) -> None:
        if monotonic() > self._ends:
            raise self._error(f"{self._name} took more than {MAX_SECONDS} seconds.")


def _is_temporary(status: int) -> bool:
    """Whether the same request may succeed later."""
    return status == httpx2.codes.TOO_MANY_REQUESTS or httpx2.codes.is_server_error(
        status
    )


def logged(ask: Callable[[A], T]) -> Callable[[A], T | None]:
    """Turn a question that gets no usable answer into None, and log why."""

    def answer(about: A) -> T | None:
        try:
            return ask(about)
        except ApiError as error:
            logger.warning("dependencies: %s", error)
            return None

    return answer


def found(ask: Callable[[], T]) -> T | None:
    """Return the answer, None when the API says it has none."""
    try:
        return ask()
    except ApiError as error:
        if error.status in _MISSING:
            return None
        raise
