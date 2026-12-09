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
    "shell.js": "text/javascript",
    "issue.js": "text/javascript",
    "list.js": "text/javascript",
    "pulls.js": "text/javascript",
    "inbox.js": "text/javascript",
    "overview.js": "text/javascript",
    "chart.js": "text/javascript",
    "operations.js": "text/javascript",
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
    assert "/api/sidebar" in client.get("/assets/shell.js").text
    assert "/api/overview" in client.get("/assets/overview.js").text
    assert "/api/pull-requests" in client.get("/assets/pulls.js").text
    assert "/api/inbox" in client.get("/assets/inbox.js").text
    assert "/api/health" in client.get("/assets/operations.js").text
    assert "/api/usage" in client.get("/assets/operations.js").text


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


def test_repository_route_lists_open_issues_unless_asked_for_all(
    client: TestClient,
) -> None:
    hidden = client.get("/api/repositories/acme/widgets")
    shown = client.get("/api/repositories/acme/widgets?status=all&sort=number")

    assert hidden.status_code == 200
    assert [card["number"] for card in hidden.json()["issues"]] == [1]
    assert hidden.json()["issues"][0]["active"] is True
    assert hidden.json()["repository"] == "acme/widgets"
    assert [card["number"] for card in shown.json()["issues"]] == [1, 2]


def test_list_route_takes_its_filters_order_cursor_and_limit(
    client: TestClient,
) -> None:
    first = client.get("/api/issues?status=all&sort=number&limit=1").json()
    second = client.get(
        f"/api/issues?status=all&sort=number&limit=1&cursor={first['cursor']}"
    ).json()
    merged = client.get("/api/issues?status=merged&repository=acme/widgets").json()
    titled = client.get("/api/issues?status=all&q=issue%202").json()
    later = client.get("/api/issues?status=all&since=2999-01-01T00:00:00Z").json()

    assert [card["number"] for card in first["issues"]] == [1]
    assert [card["number"] for card in second["issues"]] == [2]
    assert second["cursor"] is None
    assert [card["number"] for card in merged["issues"]] == [2]
    assert [card["number"] for card in titled["issues"]] == [2]
    assert later["issues"] == []
    assert later["counts"]["issues"] == 2
    assert (first["counts"]["open"], first["counts"]["running"]) == (1, 1)


@pytest.mark.parametrize(
    ("query", "detail"),
    [
        ("sort=size", "No order size."),
        ("cursor=nonsense", "Not a summary cursor: nonsense."),
    ],
)
def test_a_bad_order_or_cursor_is_a_400_naming_it(
    client: TestClient, query: str, detail: str
) -> None:
    for route in ("/api/issues", "/api/repositories/acme/widgets"):
        response = client.get(f"{route}?{query}")

        assert response.status_code == 400, route
        assert response.json()["detail"].startswith(detail), route


@pytest.mark.parametrize("query", ["limit=0", "limit=201", "stale_after=0"])
def test_a_limit_or_stale_rule_out_of_range_is_a_422(
    client: TestClient, query: str
) -> None:
    assert client.get(f"/api/issues?{query}").status_code == 422


def test_overview_route_and_its_stale_rule(client: TestClient) -> None:
    now = client.get("/api/overview").json()
    soon = client.get("/api/overview?stale_after=1").json()

    assert (now["counts"]["running"], now["counts"]["stale"]) == (1, 0)
    assert now["stale_after"] == 7200
    assert [row["slug"] for row in now["repositories"]] == ["acme/widgets"]
    assert soon["stale_after"] == 1
    assert client.get("/api/overview?stale_after=0").status_code == 422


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
        "/api/pull-requests",
        "/api/inbox",
        "/api/overview",
        "/api/issues",
        "/api/repositories/acme/widgets",
        "/api/issues/acme/widgets/1",
        "/api/usage",
        "/api/usage/budget",
        "/api/health",
        "/api/health/checks",
    ):
        response = client.request(method, path)
        assert response.status_code == 405, path
        assert response.json() == {"detail": "Method Not Allowed"}


def test_openapi_schema_names_the_routes(client: TestClient) -> None:
    schema = client.get("/openapi.json").json()

    assert set(schema["paths"]) == {
        "/api/sidebar",
        "/api/pull-requests",
        "/api/inbox",
        "/api/overview",
        "/api/issues",
        "/api/repositories/{owner}/{repository}",
        "/api/issues/{owner}/{repository}/{number}",
        "/api/usage",
        "/api/usage/budget",
        "/api/health",
        "/api/health/deliveries",
        "/api/health/outages",
        "/api/health/held",
        "/api/health/checks",
    }
    assert {
        "Sidebar",
        "PullRequestList",
        "Inbox",
        "IssueList",
        "Overview",
        "IssueCard",
        "IssuePage",
        "Run",
    } <= set(schema["components"]["schemas"])


def test_no_database_answers_an_empty_sidebar(tmp_path: Path) -> None:
    store = open_store(tmp_path / "empty")
    client = TestClient(create_app(lambda: store), base_url=BASE_URL)

    answer = client.get("/api/sidebar").json()

    assert (answer["entries"], answer["counts"]["issues"], answer["error"]) == (
        [],
        0,
        None,
    )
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
