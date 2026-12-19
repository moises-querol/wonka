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

from wonka.dashboard import api, inbox, issue, lists, overview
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
    "list.js": "text/javascript",
    "inbox.js": "text/javascript",
    "overview.js": "text/javascript",
    # Bundled so the page needs no font service; their OFL texts sit beside them.
    "inter.woff2": "font/woff2",
    "jetbrains-mono.woff2": "font/woff2",
}


def create_app(store: Callable[[], Store], host: GitHubHost = GITHUB_COM) -> FastAPI:
    """The app over the store `store()` returns; `host` makes the issue links."""
    package = files("wonka.dashboard")
    page = package.joinpath("page.html").read_text(encoding="utf-8")
    assets = {name: package.joinpath(name).read_bytes() for name in _ASSETS}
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

    return app
