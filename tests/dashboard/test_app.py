from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from wonka.dashboard.app import create_app
from wonka.git import GITHUB_COM, IssueReference
from wonka.store import Store, open_store
from wonka.workspace.log import LOG_VERSION

BASE_URL = "http://127.0.0.1:8642"


@pytest.fixture
def store(tmp_path: Path) -> Store:
    store = open_store(tmp_path / "workspace")
    for number, status in ((1, "implementing"), (2, "merged")):
        store.save_log(
            IssueReference.from_slug("acme/widgets", number, GITHUB_COM),
            {
                "version": LOG_VERSION,
                "repository": "acme/widgets",
                "issue": {"url": "u", "number": number, "title": f"Issue {number}"},
                "status": status,
                "runs": [],
            },
        )
    return store


@pytest.fixture
def client(store: Store) -> TestClient:
    return TestClient(create_app(lambda: store), base_url=BASE_URL)


def test_page_is_one_html_file_with_no_external_request(client: TestClient) -> None:
    response = client.get("/")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "/api/sidebar" in response.text
    assert "https://" not in response.text
    assert "http://" not in response.text


def test_sidebar_route(client: TestClient) -> None:
    response = client.get("/api/sidebar")

    assert response.status_code == 200
    [entry] = response.json()["entries"]
    assert (entry["kind"], entry["id"], entry["route"], entry["issues"]) == (
        "repository",
        "acme/widgets",
        "/api/repositories/acme/widgets",
        1,
    )
    assert client.get("/api/sidebar?all=1").json()["entries"][0]["issues"] == 2


def test_repository_route_and_its_all_toggle(client: TestClient) -> None:
    hidden = client.get("/api/repositories/acme/widgets")
    shown = client.get("/api/repositories/acme/widgets?all=1")

    assert hidden.status_code == 200
    assert [card["number"] for card in hidden.json()["issues"]] == [1]
    assert hidden.json()["issues"][0]["active"] is True
    assert [card["number"] for card in shown.json()["issues"]] == [1, 2]


def test_unknown_repository_and_path_are_json_404(client: TestClient) -> None:
    for path in ("/api/repositories/acme/missing", "/api/nothing", "/docs", "/redoc"):
        response = client.get(path)
        assert response.status_code == 404, path
        assert response.headers["content-type"] == "application/json", path


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH"])
def test_other_methods_are_json_405(client: TestClient, method: str) -> None:
    for path in ("/", "/api/sidebar", "/api/repositories/acme/widgets"):
        response = client.request(method, path)
        assert response.status_code == 405, path
        assert response.json() == {"detail": "Method Not Allowed"}


def test_openapi_schema_names_the_routes(client: TestClient) -> None:
    schema = client.get("/openapi.json").json()

    assert set(schema["paths"]) == {
        "/api/sidebar",
        "/api/repositories/{owner}/{repository}",
    }
    assert {"Sidebar", "RepositoryView", "IssueCard"} <= set(
        schema["components"]["schemas"]
    )


def test_no_database_answers_an_empty_sidebar(tmp_path: Path) -> None:
    store = open_store(tmp_path / "empty")
    client = TestClient(create_app(lambda: store), base_url=BASE_URL)

    assert client.get("/api/sidebar").json() == {"entries": [], "error": None}
    assert not store.exists()


@pytest.mark.parametrize("host", ["127.0.0.1:8642", "localhost:8642", "localhost"])
def test_local_host_names_are_served(client: TestClient, host: str) -> None:
    assert client.get("/api/sidebar", headers={"host": host}).status_code == 200


@pytest.mark.parametrize("host", ["attacker.example", "attacker.example:8642"])
def test_other_host_names_are_refused_against_dns_rebinding(
    client: TestClient, host: str
) -> None:
    response = client.get("/api/sidebar", headers={"host": host})

    assert response.status_code == 400
