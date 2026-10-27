from __future__ import annotations

import pytest

from wonka import settings
from wonka.git import GITHUB_COM, GitHubHost


def test_default_is_github_com() -> None:
    assert GitHubHost("https://github.com") == GITHUB_COM
    assert GITHUB_COM.hostname == "github.com"
    assert GITHUB_COM.api_url == "https://api.github.com"
    assert not GITHUB_COM.enterprise
    assert GITHUB_COM.noreply_domain == "users.noreply.github.com"


def test_trailing_slashes_and_surrounding_space_are_normalized() -> None:
    host = GitHubHost("  https://ghe.example.com///  ")

    assert host.web_url == "https://ghe.example.com"
    assert host.api_url == "https://ghe.example.com/api/v3"


@pytest.mark.parametrize(
    "url",
    [
        "http://ghe.example.com",
        "https:///missing",
        "https://ghe.example.com:8443",
        "https://user:secret@ghe.example.com",
    ],
)
def test_invalid_urls_are_refused(url: str) -> None:
    with pytest.raises(ValueError, match="use an"):
        GitHubHost(url)


def test_ghe_com_uses_its_subdomain_for_the_api() -> None:
    host = GitHubHost("https://octocorp.ghe.com")

    assert host.enterprise
    assert host.api_url == "https://api.octocorp.ghe.com"
    assert host.noreply_domain == "users.noreply.octocorp.ghe.com"


def test_github_com_environment_keeps_the_existing_token_variable() -> None:
    assert GITHUB_COM.environment == {}
    assert GITHUB_COM.token_environment("secret") == {"GH_TOKEN": "secret"}


def test_enterprise_environment_targets_the_host_and_enterprise_token() -> None:
    host = GitHubHost("https://ghe.example.com")

    assert host.environment == {"GH_HOST": "ghe.example.com"}
    assert host.token_environment("secret") == {
        "GH_HOST": "ghe.example.com",
        "GH_ENTERPRISE_TOKEN": "secret",
    }


def test_the_host_is_github_com_without_a_url() -> None:
    assert settings.github_host() == GITHUB_COM
