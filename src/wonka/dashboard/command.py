"""Serve the dashboard on this machine until Ctrl+C."""

from __future__ import annotations

import argparse

import uvicorn

from wonka.dashboard.app import create_app
from wonka.dashboard.health import Sources
from wonka.doctor.checklist import Checklist, Result
from wonka.doctor.command import offline_checks
from wonka.settings import (
    github_host,
    max_tokens_per_repository_per_day,
    workspace_root,
    workspace_store,
)

# The address the dashboard listens on: this machine only, never the network.
HOST = "127.0.0.1"
# The default port: free to use, and not one a common local server takes.
DEFAULT_PORT = 8642


def run(args: argparse.Namespace) -> int:
    """Print the dashboard's URL, then serve it until uvicorn stops on Ctrl+C.

    It builds no GitHub client or model: it reads the store, the deliveries
    `wonka serve` keeps, the config file, and the local doctor checks.
    """

    def checks() -> list[Result]:
        checklist = Checklist(echo=False)
        offline_checks(checklist, args.dotenv)
        return checklist.results

    sources = Sources(workspace_root, max_tokens_per_repository_per_day, checks)
    app = create_app(workspace_store, github_host(), sources)
    print(f"Wonka dashboard on http://{HOST}:{args.port}/ (Ctrl+C stops it)")
    uvicorn.run(app, host=HOST, port=args.port)
    return 0
