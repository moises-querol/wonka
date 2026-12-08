from __future__ import annotations

from typing import Any

import pytest
import uvicorn
from fastapi import FastAPI

from wonka import cli


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The calls to uvicorn, which serves nothing in the tests."""
    calls: list[dict[str, Any]] = []

    def serve(app: object, **options: Any) -> None:
        calls.append({"app": app, **options})

    monkeypatch.setattr(uvicorn, "run", serve)
    return calls


def test_dashboard_serves_on_localhost_at_the_default_port(
    served: list[dict[str, Any]], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["dashboard"]) == 0

    [call] = served
    assert isinstance(call["app"], FastAPI)
    assert (call["host"], call["port"]) == ("127.0.0.1", 8642)
    assert "http://127.0.0.1:8642/" in capsys.readouterr().out


def test_dashboard_port_flag(
    served: list[dict[str, Any]], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["dashboard", "--port", "9000"]) == 0

    assert served[0]["port"] == 9000
    assert "http://127.0.0.1:9000/" in capsys.readouterr().out


def test_dashboard_rejects_a_port_that_is_no_number(
    served: list[dict[str, Any]], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit, match="2"):
        cli.main(["dashboard", "--port", "web"])

    assert served == []
