from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, cast

import pytest
from langchain_core.exceptions import ModelTimeoutError
from langchain_core.language_models import BaseChatModel

from wonka import agent, models, providers
from wonka.agent import TimeLimitError
from wonka.providers import ModelSettings, Provider


class _StreamServer(ThreadingHTTPServer):
    """A model server whose streamed answer never brings a word of it.

    It sends an SSE comment every 50 ms, as a server keeping the connection
    alive does, or with `pings` False, nothing after the headers. The Gemini
    client fails on a comment, so it gets blank lines instead.
    """

    daemon_threads = True
    pings = True
    ping = b": ping\n\n"


class _StreamHandler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.flush()
        for _ in range(200):
            time.sleep(0.05)
            if cast(_StreamServer, self.server).pings:
                try:
                    self.wfile.write(cast(_StreamServer, self.server).ping)
                    self.wfile.flush()
                except OSError:
                    return

    def log_message(self, format: str, *args: Any) -> None:
        pass


@pytest.fixture
def stream_server(monkeypatch: pytest.MonkeyPatch) -> Iterator[_StreamServer]:
    monkeypatch.setenv("STREAM_SERVER_KEY", "key")
    server = _StreamServer(("127.0.0.1", 0), _StreamHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def _served_model(server: _StreamServer, api: str, timeout: int) -> BaseChatModel:
    host, port = server.server_address[:2]
    path = {"anthropic": "/anthropic", "gemini": ""}.get(api, "/v1")
    provider = Provider(
        "server",
        api,
        base_url=f"http://{host}:{port}{path}",
        api_key_env="STREAM_SERVER_KEY",
    )
    # No retries: each would wait for real, and other tests cover them.
    return models.ModelFactory.create(
        ModelSettings(provider, "m", None, timeout, 20, max_retries=0)
    )


@pytest.mark.parametrize("api", providers.APIS)
def test_a_stream_kept_alive_without_an_answer_ends_at_the_time_limit(
    stream_server: _StreamServer, api: str
) -> None:
    if api == "gemini":
        stream_server.ping = b"\n\n"
    started = time.monotonic()

    with pytest.raises(TimeLimitError, match="time limit of 1 seconds"):
        agent.run_agent(
            name="test",
            model=_served_model(stream_server, api, timeout=5),
            system_prompt="Do the work.",
            tools=[],
            request="Finish.",
            max_steps=5,
            max_seconds=1,
            on_progress=lambda progress: None,
        )

    # Neither the request's timeout nor the server's 10 s answer ended it.
    assert time.monotonic() - started < 4


@pytest.mark.parametrize("api", providers.APIS)
def test_a_stream_that_goes_silent_is_a_model_timeout(
    stream_server: _StreamServer, api: str
) -> None:
    stream_server.pings = False

    with pytest.raises(ModelTimeoutError):
        _served_model(stream_server, api, timeout=1).invoke("hi")
