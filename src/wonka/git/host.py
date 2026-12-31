"""The one code host Wonka uses, and the addresses derived from it."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit


@dataclass(frozen=True)
class Host:
    """A normalized code host web URL and the addresses derived from it."""

    web_url: str = "https://github.com"

    def __post_init__(self) -> None:
        value = self.web_url.strip().rstrip("/")
        parsed = urlsplit(value)
        if parsed.scheme != "https" or not parsed.hostname:
            raise ValueError(
                "use an https address with a host name, such as "
                "https://github.example.com."
            )
        if parsed.username or parsed.password or ":" in parsed.netloc:
            raise ValueError("use an address without a port, user name, or password.")
        if parsed.query or parsed.fragment:
            raise ValueError("use an address without a query or fragment.")
        object.__setattr__(
            self,
            "web_url",
            urlunsplit((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", "")),
        )

    @property
    def hostname(self) -> str:
        return urlsplit(self.web_url).hostname or ""

    @property
    def enterprise(self) -> bool:
        return self.hostname != "github.com"

    @property
    def api_url(self) -> str:
        if self.hostname == "github.com":
            return "https://api.github.com"
        if self.hostname.endswith(".ghe.com"):
            subdomain = self.hostname.removesuffix(".ghe.com")
            return f"https://api.{subdomain}.ghe.com"
        return f"{self.web_url}/api/v3"

    @property
    def noreply_domain(self) -> str:
        return (
            "users.noreply.github.com"
            if not self.enterprise
            else f"users.noreply.{self.hostname}"
        )

    @property
    def environment(self) -> dict[str, str]:
        return {"GH_HOST": self.hostname} if self.enterprise else {}

    @property
    def token_variable(self) -> str:
        """The variable that holds a token for this host, as `gh` reads it."""
        return "GH_ENTERPRISE_TOKEN" if self.enterprise else "GH_TOKEN"

    @property
    def hostname_arguments(self) -> list[str]:
        """The `gh` arguments that pick this host; none for github.com."""
        return ["--hostname", self.hostname] if self.enterprise else []

    def token_environment(self, token: str) -> dict[str, str]:
        return {**self.environment, self.token_variable: token}


DEFAULT_HOST = Host()
