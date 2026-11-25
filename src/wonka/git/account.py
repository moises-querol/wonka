"""Who Wonka acts as on GitHub: the user of `gh`, or a GitHub App."""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from time import sleep
from typing import NamedTuple, Protocol

import jwt

from wonka.git.host import GITHUB_COM, GitHubHost
from wonka.git.repository import Identity
from wonka.retry import RETRIES, backoff, rate_limit_backoff

logger = logging.getLogger(__name__)
# A token is renewed when less than this many seconds remain before it expires.
_RENEW_BEFORE = 300
# The JWT is dated a minute back to allow for clock drift, and GitHub accepts
# one valid for at most ten minutes.
_JWT_DRIFT = 60
_JWT_LIFETIME = 540
_TIMEOUT = 30
_BUSY = {500, 502, 503, 504}
_RATE_LIMITED = 429
_MISMATCH = "GitHub rejected app_id and the key in app_key_file: they do not match."
Transport = Callable[[str, str, dict[str, str], bytes | None], tuple[int, object]]


class AppError(Exception):
    """The GitHub App cannot act on a repository."""


class _NotFoundError(AppError):
    """GitHub answered 404."""


class UnreachableError(AppError):
    """GitHub gave no answer, or a passing refusal, after the retries."""


class _Token(NamedTuple):
    value: str
    expires_at: float


class Account(Protocol):
    """Who Wonka's GitHub requests, pushes, commits, and posts belong to."""

    host: GitHubHost

    def name(self) -> str:
        """Return the name that signs Wonka's pull requests and replies."""
        ...

    def environment(self, slug: str) -> dict[str, str]:
        """Return the variables `gh` and git need to act on a repository.

        Given an owner instead of `<owner>/<repository>`, they only allow
        searching that owner's issues.
        """
        ...

    def identity(self, slug: str) -> Identity:
        """Return the identity of commits made in a repository's clone."""
        ...


class UserAccount:
    """Act as the owner of `GH_TOKEN` or of the `gh auth login` session.

    GitHub shows that user for every request and push, so commits and posts
    carry the identity given instead.
    """

    def __init__(self, identity: Identity, host: GitHubHost = GITHUB_COM) -> None:
        self._identity = identity
        self.host = host

    def name(self) -> str:
        return self._identity.name

    def environment(self, slug: str) -> dict[str, str]:
        return self.host.environment

    def identity(self, slug: str) -> Identity:
        return self._identity


def _https(
    method: str, url: str, headers: dict[str, str], body: bytes | None
) -> tuple[int, object]:
    # Every URL starts with the host's https API address, so only https is opened.
    request = urllib.request.Request(url, data=body, headers=headers, method=method)  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT) as response:  # noqa: S310
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        return error.code, None
    except urllib.error.URLError as error:
        raise UnreachableError(
            f"GitHub could not be reached: {error.reason}"
        ) from error
    except OSError as error:  # a connection that drops or times out mid-answer
        raise UnreachableError(f"GitHub could not be reached: {error}") from error


class GitHubApp:
    """Act as a GitHub App's installation, one repository at a time.

    The App signs a JWT with its private key to ask GitHub for installation
    tokens. Each token is limited to one repository, or to reading an owner's
    issues, and kept until it nearly expires. Tokens reach `gh` and git only
    through their environment, never through arguments, logs, or messages.
    """

    def __init__(
        self,
        app_id: str,
        key_file: Path,
        *,
        transport: Transport = _https,
        clock: Callable[[], float] = time.time,
        host: GitHubHost = GITHUB_COM,
    ) -> None:
        try:
            self._key = key_file.read_text(encoding="utf-8")
        except OSError as error:
            raise AppError(
                f"app_key_file {key_file} cannot be read: {error.strerror}."
            ) from error
        self._app_id = app_id
        self.host = host
        self._key_file = key_file
        self._transport = transport
        self._clock = clock
        self._lock = threading.Lock()
        self._slug: str | None = None
        self._identity: Identity | None = None
        self._tokens: dict[str, _Token] = {}
        self._permissions: dict[str, dict[str, str]] = {}

    def name(self) -> str:
        return f"{self._app_slug()}[bot]"

    def environment(self, slug: str) -> dict[str, str]:
        return self.host.token_environment(self._token(slug))

    def identity(self, slug: str) -> Identity:
        """Name the App's bot account, with the email GitHub links to it."""
        if self._identity is None:
            name = self.name()
            user = self._request(
                "GET", f"/users/{urllib.parse.quote(name)}", self._token(slug)
            )
            email = f"{user['id']}+{name}@{self.host.noreply_domain}"
            self._identity = Identity(name, email)
        return self._identity

    def permissions(self, slug: str) -> dict[str, str]:
        """Return what the installation's token for a repository may do.

        GitHub names each permission, such as `issues`, with `read` or `write`.
        """
        self._token(slug)
        with self._lock:
            return dict(self._permissions.get(slug, {}))

    def _app_slug(self) -> str:
        if self._slug is None:
            try:
                app = self._request("GET", "/app", self._jwt())
            except _NotFoundError:
                # GitHub answers 404 for an unknown App ID and 401 for a wrong key.
                raise AppError(_MISMATCH) from None
            self._slug = str(app["slug"])
        return self._slug

    def _token(self, slug: str) -> str:
        with self._lock:
            cached = self._tokens.get(slug)
            if cached and cached.expires_at - self._clock() > _RENEW_BEFORE:
                return cached.value
            app = self._app_slug()
            owner, _, repository = slug.partition("/")
            if repository:
                paths = [f"/repos/{slug}/installation"]
                scope: dict[str, object] = {"repositories": [repository]}
            else:
                # An owner's token only searches issues, across every repository
                # the App is installed on.
                paths = [f"/orgs/{owner}/installation", f"/users/{owner}/installation"]
                scope = {"permissions": {"issues": "read"}}
            installation = self._installation(slug, app, paths)
            payload = self._request(
                "POST",
                f"/app/installations/{installation['id']}/access_tokens",
                self._jwt(),
                scope,
            )
            expires = datetime.fromisoformat(str(payload["expires_at"]))
            self._tokens[slug] = _Token(str(payload["token"]), expires.timestamp())
            granted = payload.get("permissions")
            self._permissions[slug] = (
                {str(name): str(level) for name, level in granted.items()}
                if isinstance(granted, dict)
                else {}
            )
            return self._tokens[slug].value

    def _installation(self, slug: str, app: str, paths: list[str]) -> dict[str, object]:
        for path in paths:
            try:
                return self._request("GET", path, self._jwt())
            except _NotFoundError:
                continue
        raise AppError(
            f"The GitHub App is not installed on {slug}. Install it at "
            f"{self.host.web_url}/apps/{app}/installations/new"
        )

    def _jwt(self) -> str:
        now = int(self._clock())
        claims = {
            "iat": now - _JWT_DRIFT,
            "exp": now + _JWT_LIFETIME,
            "iss": self._app_id,
        }
        try:
            return jwt.encode(claims, self._key, algorithm="RS256")
        except (ValueError, TypeError, jwt.PyJWTError) as error:
            raise AppError(
                f"app_key_file {self._key_file} does not hold the App's private key."
            ) from error

    def _request(
        self,
        method: str,
        path: str,
        token: str,
        body: dict[str, object] | None = None,
    ) -> dict[str, object]:
        """Call the REST API and return the object it answers with."""
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        data = json.dumps(body).encode() if body is not None else None
        if data is not None:
            headers["Content-Type"] = "application/json"
        url = f"{self.host.api_url}{path}"
        status, payload = self._answer(method, url, headers, data)
        if status == 404:
            raise _NotFoundError(f"GitHub answered 404 to {method} {path}.")
        if status == 401:
            raise AppError(_MISMATCH)
        if status == _RATE_LIMITED or status in _BUSY:
            raise UnreachableError(f"GitHub answered {status} to {method} {path}.")
        if not 200 <= status < 300 or not isinstance(payload, dict):
            raise AppError(f"GitHub answered {status} to {method} {path}.")
        return payload

    def _answer(
        self, method: str, url: str, headers: dict[str, str], data: bytes | None
    ) -> tuple[int, object]:
        """Send a request, retrying passing failures.

        Every request repeats safely: the only write asks for a new token.
        """
        for retry in range(1, RETRIES + 1):
            try:
                status, payload = self._transport(method, url, headers, data)
            except UnreachableError as error:
                delay = backoff(retry)
                logger.debug("%s; retry %d of %d in %ds", error, retry, RETRIES, delay)
            else:
                if status == _RATE_LIMITED:
                    delay = rate_limit_backoff(retry)
                elif status in _BUSY:
                    delay = backoff(retry)
                else:
                    return status, payload
                logger.debug(
                    "GitHub answered %d; retry %d of %d in %ds",
                    status,
                    retry,
                    RETRIES,
                    delay,
                )
            sleep(delay)
        return self._transport(method, url, headers, data)
