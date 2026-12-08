from __future__ import annotations

from typing import Any

import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.testclient import TestClient
from helpers import configure

from wonka import cli, settings
from wonka.serve.store import FOLDER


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


def test_dashboard_reads_the_budget_and_deliveries_of_the_config_file(
    served: list[dict[str, Any]],
) -> None:
    configure("[budget]\nmax_tokens_per_repository_per_day = 5000\n")
    pending = settings.workspace_root() / FOLDER / "pending"
    pending.mkdir(parents=True)
    (pending / f"000000000001-{'a' * 8}.json").write_text("{}")

    assert cli.main(["dashboard"]) == 0

    client = TestClient(served[0]["app"], base_url="http://127.0.0.1:8642")
    assert client.get("/api/usage/budget").json()["limit"] == 5000
    assert client.get("/api/health/deliveries").json()["pending"] == 1
