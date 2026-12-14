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


ASSETS = {
    "page.css": "text/css",
    "util.js": "text/javascript",
    "issue.js": "text/javascript",
    "list.js": "text/javascript",
    "inbox.js": "text/javascript",
}


def test_page_and_its_assets_make_no_external_request(client: TestClient) -> None:
    page = client.get("/")

    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html")
    for name, media_type in ASSETS.items():
        assert f'"/assets/{name}"' in page.text, name
        asset = client.get(f"/assets/{name}")
        assert asset.status_code == 200, name
        assert asset.headers["content-type"].startswith(media_type), name
        for text in (page.text, asset.text):
            assert "https://" not in text, name
            assert "http://" not in text, name
    assert "/api/sidebar" in client.get("/assets/list.js").text
    assert "/api/inbox" in client.get("/assets/inbox.js").text


@pytest.mark.parametrize("name", ["page.html", "app.py", "..%2Fapp.py", "missing.js"])
def test_only_the_named_assets_are_served(client: TestClient, name: str) -> None:
    response = client.get(f"/assets/{name}")

    assert response.status_code == 404
    assert response.headers["content-type"] == "application/json"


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


def test_issue_route(client: TestClient) -> None:
    response = client.get("/api/issues/acme/widgets/1")

    assert response.status_code == 200
    page = response.json()
    assert (page["kind"], page["slug"], page["number"]) == ("issue", "acme/widgets", 1)
    assert page["card"]["title"] == "Issue 1"
    assert page["plan_error"] == "No plan is stored for this issue."
    assert page["raw_log"]["status"] == "implementing"


def test_inbox_route(store: Store, client: TestClient) -> None:
    assert client.get("/api/inbox").json() == {"entries": [], "error": None}
    issue = IssueReference.from_slug("acme/widgets", 1, GITHUB_COM)
    log = store.log(issue)
    assert log is not None
    log["waiting"] = {
        "situation": "refused",
        "phase": "Refused",
        "next_step": "`/wonka plan <guidance>` to plan it again.",
        "since": "2026-12-01T10:00:00+00:00",
    }
    store.save_log(issue, log)

    response = client.get("/api/inbox")

    assert response.status_code == 200
    [entry] = response.json()["entries"]
    assert (entry["slug"], entry["number"], entry["phase"]) == (
        "acme/widgets",
        1,
        "Refused",
    )


def test_unknown_repository_and_path_are_json_404(client: TestClient) -> None:
    for path in (
        "/api/repositories/acme/missing",
        "/api/issues/acme/widgets/3",
        "/api/issues/acme/missing/1",
        "/api/nothing",
        "/docs",
        "/redoc",
    ):
        response = client.get(path)
        assert response.status_code == 404, path
        assert response.headers["content-type"] == "application/json", path


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH"])
def test_other_methods_are_json_405(client: TestClient, method: str) -> None:
    for path in (
        "/",
        "/assets/list.js",
        "/api/sidebar",
        "/api/inbox",
        "/api/repositories/acme/widgets",
        "/api/issues/acme/widgets/1",
    ):
        response = client.request(method, path)
        assert response.status_code == 405, path
        assert response.json() == {"detail": "Method Not Allowed"}


def test_openapi_schema_names_the_routes(client: TestClient) -> None:
    schema = client.get("/openapi.json").json()

    assert set(schema["paths"]) == {
        "/api/sidebar",
        "/api/inbox",
        "/api/repositories/{owner}/{repository}",
        "/api/issues/{owner}/{repository}/{number}",
    }
    assert {
        "Sidebar",
        "Inbox",
        "RepositoryView",
        "IssueCard",
        "IssuePage",
        "Run",
    } <= set(schema["components"]["schemas"])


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
