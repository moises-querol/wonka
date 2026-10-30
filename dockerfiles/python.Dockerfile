# Runs a Python repository's code for Wonka's sandbox: uv installs its locked
# dependencies, and its own environment provides pytest and its other tools.
# Its commands run without a network, so what they would download is here: Node
# for pyright, and the documentation tool for `make docs`.
FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git make nodejs

RUN pip install --no-cache-dir uv==0.11.23

ENV UV_TOOL_DIR=/opt/uv-tools UV_TOOL_BIN_DIR=/usr/local/bin
RUN uv tool install zensical==0.0.73

# The clone is mounted writable, so the code run here is a non-root user that
# Podman maps to the host's own with --userns=keep-id.
RUN useradd --create-home wonka
USER wonka
