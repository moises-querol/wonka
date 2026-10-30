# Runs Wonka itself, installed from the release wheel, with the tools it calls
# and no build tooling. The build context is the repository root, so the wheel
# in dist/ is reachable.
FROM python:3.12-slim

# Debian's repositories lack gh, so install it from GitHub's own.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git podman wget \
    && mkdir -p /etc/apt/keyrings \
    && wget -nv -O /etc/apt/keyrings/githubcli-archive-keyring.gpg \
        https://cli.github.com/packages/githubcli-archive-keyring.gpg \
    && chmod go+r /etc/apt/keyrings/githubcli-archive-keyring.gpg \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
        > /etc/apt/sources.list.d/github-cli.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends gh \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir uv==0.11.23

COPY dist/ /tmp/dist/
RUN uv pip install --system /tmp/dist/*.whl \
    && rm -rf /tmp/dist

ENV HOME=/home/wonka
RUN useradd --create-home wonka
USER wonka

ENTRYPOINT ["wonka"]
