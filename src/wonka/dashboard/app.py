"""The dashboard's HTTP app: its page, its assets, and the read-only JSON API.

The routes are plain `def` functions, which FastAPI runs in its thread pool,
so they call the synchronous store as they are. There is no Swagger or ReDoc
page, which would load scripts from a CDN; `/openapi.json` stays.

Only requests naming this machine as their host are served: a web page that
rebinds its own DNS name to 127.0.0.1 gets a 400, not the store's issues.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from importlib.resources import files
from typing import Annotated

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import HTMLResponse, Response

from wonka.dashboard import (
    api,
    health,
    inbox,
    issue,
    lists,
    overview,
    pull_requests,
    usage,
)
from wonka.dashboard.groups import STALE_AFTER
from wonka.git import GITHUB_COM, GitHubHost
from wonka.store import Store

# The host names a browser on this machine sends; the port is not compared.
_LOCAL_HOSTS = ["127.0.0.1", "localhost"]
# The query parameter that also shows finished issues, as `?all=1`.
_ALL = Query(alias="all", description="Also show merged and closed issues.")
# How long an active issue goes unsaved before the overview calls it stale.
_STALE_SECONDS = int(STALE_AFTER.total_seconds())
_STALE_AFTER = Query(
    ge=1, description="Seconds without a save that make an active issue stale."
)
# The files the page loads beside itself, by name, and their media types.
_ASSETS = {
    "page.css": "text/css",
    "util.js": "text/javascript",
    "issue.js": "text/javascript",
    "shell.js": "text/javascript",
    "list.js": "text/javascript",
    "pulls.js": "text/javascript",
    "inbox.js": "text/javascript",
    "overview.js": "text/javascript",
    "chart.js": "text/javascript",
    "operations.js": "text/javascript",
}
_DAYS = Query(description="The days the usage covers, up to today: 7, 30 or 90.")
_BY = Query(description="Split the tokens by model or by repository.")
_KIND = Query(description="Count one kind of tokens, or `all` of them.")


def create_app(
    store: Callable[[], Store],
    host: GitHubHost = GITHUB_COM,
    sources: health.Sources = health.Sources(),  # noqa: B008 - frozen, never changed
) -> FastAPI:
    """The app over the store `store()` returns; `host` makes the issue links,
    and `sources` gives the operations view what it reads beside the store."""
    checks = None if sources.checks is None else health.CheckCache(sources.checks)
    package = files("wonka.dashboard")
    page = package.joinpath("page.html").read_text(encoding="utf-8")
    assets = {
        name: package.joinpath(name).read_text(encoding="utf-8") for name in _ASSETS
    }
    app = FastAPI(
        title="Wonka dashboard",
        summary="The issues in Wonka's store, read only.",
        docs_url=None,
        redoc_url=None,
    )
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=_LOCAL_HOSTS, www_redirect=False
    )

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def index() -> str:
        return page

    @app.get("/assets/{name}", include_in_schema=False)
    def asset(name: str) -> Response:
        if name not in assets:
            raise HTTPException(status_code=404, detail=f"No asset {name}.")
        return Response(assets[name], media_type=_ASSETS[name])

    @app.get("/api/sidebar", response_model=api.Sidebar)
    def sidebar(show_all: Annotated[bool, _ALL] = False) -> api.Sidebar:
        """The sidebar's entries: one per repository with stored issues."""
        return api.sidebar(store(), host, show_all)

    @app.get("/api/pull-requests", response_model=pull_requests.PullRequestList)
    def pull_request_list(
        params: Annotated[pull_requests.PullRequestParams, Query()],
    ) -> pull_requests.PullRequestList:
        """A page of the pull requests Wonka opened, across repositories."""
        try:
            return pull_requests.pull_request_list(store(), params, host)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error

    @app.get("/api/inbox", response_model=inbox.Inbox)
    def inbox_view() -> inbox.Inbox:
        """The issues of every repository that wait for a person, oldest first."""
        return inbox.inbox(store(), host)

    @app.get("/api/overview", response_model=overview.Overview)
    def overview_view(
        stale_after: Annotated[int, _STALE_AFTER] = _STALE_SECONDS,
    ) -> overview.Overview:
        """Counts across every repository, per repository, and the oldest
        failed and stale issues."""
        return overview.overview(store(), host, timedelta(seconds=stale_after))

    @app.get("/api/issues", response_model=lists.IssueList)
    def issue_list(params: Annotated[lists.ListParams, Query()]) -> lists.IssueList:
        """A page of the issues of every repository, or of `repository`."""
        return _listed(params)

    @app.get("/api/repositories/{owner}/{repository}", response_model=lists.IssueList)
    def repository_view(
        owner: str, repository: str, params: Annotated[lists.ListParams, Query()]
    ) -> lists.IssueList:
        """A page of the repository's issues, as `/api/issues` lists them."""
        slug = f"{owner}/{repository}"
        listed = _listed(params.model_copy(update={"repository": slug}))
        if listed.error is None and listed.counts.issues == 0:
            raise HTTPException(status_code=404, detail=f"No issues of {slug}.")
        return listed

    def _listed(params: lists.ListParams) -> lists.IssueList:
        try:
            return lists.issue_list(store(), params, host)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error

    @app.get(
        "/api/issues/{owner}/{repository}/{number}", response_model=issue.IssuePage
    )
    def issue_page(owner: str, repository: str, number: int) -> issue.IssuePage:
        """The issue's page: its header, plan, runs, and raw log."""
        slug = f"{owner}/{repository}"
        page = issue.issue_page(store(), slug, number, host)
        if page is None:
            raise HTTPException(status_code=404, detail=f"No issue {slug}#{number}.")
        return page

    @app.get("/api/usage", response_model=usage.Usage)
    def usage_view(
        days: Annotated[int, _DAYS] = usage.RANGES[0],
        by: Annotated[usage.GroupBy, _BY] = "model",
        kind: Annotated[usage.Kind, _KIND] = "all",
    ) -> usage.Usage:
        """Tokens per day by model or repository, with each one's statistics."""
        try:
            return usage.usage(store(), days, by, kind)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error

    @app.get("/api/usage/budget", response_model=usage.Budget)
    def budget_view() -> usage.Budget:
        """Each repository's tokens today against the daily budget."""
        return usage.budget(store(), sources.budget())

    def _deliveries() -> health.Deliveries:
        workspace = sources.workspace
        return health.answered(
            health.Deliveries(),
            lambda: health.deliveries(None if workspace is None else workspace()),
        )

    def _outages() -> health.Outages:
        return health.answered(health.Outages(), lambda: health.outages(store()))

    def _held() -> health.Held:
        return health.answered(health.Held(), lambda: health.held(store(), host))

    def _checks() -> health.Checks:
        return health.answered(health.Checks(), lambda: health.checks(checks))

    @app.get("/api/health", response_model=health.Health)
    def health_view() -> health.Health:
        """Every health part, each read on its own, and whether all are ok."""
        parts = {
            "deliveries": _deliveries(),
            "outages": _outages(),
            "held": _held(),
            "checks": _checks(),
        }
        return health.Health(ok=all(part.ok for part in parts.values()), **parts)

    @app.get("/api/health/deliveries", response_model=health.Deliveries)
    def deliveries_view() -> health.Deliveries:
        """The webhook deliveries `wonka serve` has not finished."""
        return _deliveries()

    @app.get("/api/health/outages", response_model=health.Outages)
    def outages_view() -> health.Outages:
        """The models that are out."""
        return _outages()

    @app.get("/api/health/held", response_model=health.Held)
    def held_view() -> health.Held:
        """The working and held issues, with their step and its age."""
        return _held()

    @app.get("/api/health/checks", response_model=health.Checks)
    def checks_view() -> health.Checks:
        """The local `wonka doctor` checks, kept for a minute."""
        return _checks()

    return app
