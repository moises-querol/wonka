"""Serve the dashboard on this machine until Ctrl+C."""

from __future__ import annotations

import argparse

import uvicorn

from wonka.dashboard.app import create_app
from wonka.settings import github_host, workspace_store

# The address the dashboard listens on: this machine only, never the network.
HOST = "127.0.0.1"
# The default port: free to use, and not one a common local server takes.
DEFAULT_PORT = 8642


def run(args: argparse.Namespace) -> int:
    """Print the dashboard's URL, then serve it until uvicorn stops on Ctrl+C.

    It builds no GitHub client or model: it reads only the store.
    """
    app = create_app(workspace_store, github_host())
    print(f"Wonka dashboard on http://{HOST}:{args.port}/ (Ctrl+C stops it)")
    uvicorn.run(app, host=HOST, port=args.port)
    return 0
