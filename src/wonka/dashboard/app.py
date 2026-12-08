"""The dashboard's HTTP app: its page and the read-only JSON API it polls.

The routes are plain `def` functions, which FastAPI runs in its thread pool,
so they call the synchronous store as they are. There is no Swagger or ReDoc
page, which would load scripts from a CDN; `/openapi.json` stays.

Only requests naming this machine as their host are served: a web page that
rebinds its own DNS name to 127.0.0.1 gets a 400, not the store's issues.
"""

from __future__ import annotations

from collections.abc import Callable
from importlib.resources import files
from typing import Annotated

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import HTMLResponse

from wonka.dashboard import api
from wonka.git import GITHUB_COM, GitHubHost
from wonka.store import Store

# The host names a browser on this machine sends; the port is not compared.
_LOCAL_HOSTS = ["127.0.0.1", "localhost"]
# The query parameter that also shows finished issues, as `?all=1`.
_ALL = Query(alias="all", description="Also show merged and closed issues.")


def create_app(store: Callable[[], Store], host: GitHubHost = GITHUB_COM) -> FastAPI:
    """The app over the store `store()` returns; `host` makes the issue links."""
    page = files("wonka.dashboard").joinpath("page.html").read_text(encoding="utf-8")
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

    @app.get("/api/sidebar", response_model=api.Sidebar)
    def sidebar(show_all: Annotated[bool, _ALL] = False) -> api.Sidebar:
        """The sidebar's entries: one per repository with stored issues."""
        return api.sidebar(store(), host, show_all)

    @app.get(
        "/api/repositories/{owner}/{repository}", response_model=api.RepositoryView
    )
    def repository_view(
        owner: str, repository: str, show_all: Annotated[bool, _ALL] = False
    ) -> api.RepositoryView:
        """The repository's issue cards and their step traces."""
        slug = f"{owner}/{repository}"
        view = api.repository(store(), slug, host, show_all)
        if view is None:
            raise HTTPException(status_code=404, detail=f"No issues of {slug}.")
        return view

    return app
