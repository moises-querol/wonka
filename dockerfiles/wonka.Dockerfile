# Wonka itself, installed from the release wheel in dist/, with the git, gh,
# uv, and Podman client it calls. The build context is dist/ alone:
#   uv build --no-sources
#   podman build -f dockerfiles/wonka.Dockerfile -t wonka dist/
# Podman here is only a client: the sandboxes run next to this container,
# through the host user's Podman socket that CONTAINER_HOST names.
FROM docker.io/library/python:3.13-slim-trixie

LABEL org.opencontainers.image.source=https://github.com/moises-querol/wonka

ARG DEBIAN_FRONTEND=noninteractive
COPY --from=ghcr.io/astral-sh/uv:0.11.23 /uv /uvx /usr/local/bin/

# Debian's gh lags far behind, so it comes from GitHub's own repository.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl git podman-remote \
    && curl -fsSLo /usr/share/keyrings/githubcli-archive-keyring.gpg \
        https://cli.github.com/packages/githubcli-archive-keyring.gpg \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
        > /etc/apt/sources.list.d/github-cli.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends gh \
    && ln -s /usr/bin/podman-remote /usr/local/bin/podman \
    && rm -rf /var/lib/apt/lists/*

COPY *.whl /tmp/dist/
RUN uv pip install --system --no-cache /tmp/dist/*.whl && rm -rf /tmp/dist

RUN useradd --create-home wonka
USER wonka
# HOME is the host's, where only ~/.wonka is mounted, so podman, gh, and uv
# keep their own files under /tmp, which any user may write.
ENV PYTHONUNBUFFERED=1 \
    XDG_CONFIG_HOME=/tmp/xdg/config \
    XDG_CACHE_HOME=/tmp/xdg/cache \
    XDG_DATA_HOME=/tmp/xdg/data \
    XDG_STATE_HOME=/tmp/xdg/state

ENTRYPOINT ["wonka"]
