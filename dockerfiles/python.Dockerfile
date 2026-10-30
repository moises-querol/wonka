# Runs a Python repository's code for Wonka's sandbox: uv installs its locked
# dependencies, and its own environment provides pytest and its other tools.
FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git make

RUN pip install --no-cache-dir uv==0.11.23
