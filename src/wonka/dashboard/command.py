"""Serve the dashboard on this machine until Ctrl+C."""

from __future__ import annotations

import argparse

import uvicorn

from wonka.dashboard import HOST
from wonka.dashboard.app import create_app
from wonka.settings import github_host, workspace_store


def run(args: argparse.Namespace) -> int:
    """Print the dashboard's URL, then serve it until uvicorn stops on Ctrl+C.

    It builds no GitHub client or model: it reads only the store.
    """
    app = create_app(workspace_store, github_host())
    print(f"Wonka dashboard on http://{HOST}:{args.port}/ (Ctrl+C stops it)")
    uvicorn.run(app, host=HOST, port=args.port)
    return 0
