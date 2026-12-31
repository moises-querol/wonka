from __future__ import annotations

import pytest

from wonka.git import DEFAULT_HOST, Host


def test_default_is_github_com() -> None:
    assert Host("https://github.com") == DEFAULT_HOST
    assert DEFAULT_HOST.hostname == "github.com"
    assert DEFAULT_HOST.api_url == "https://api.github.com"
    assert not DEFAULT_HOST.enterprise
    assert DEFAULT_HOST.noreply_domain == "users.noreply.github.com"


def test_trailing_slashes_and_surrounding_space_are_normalized() -> None:
    host = Host("  https://ghe.example.com///  ")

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
        Host(url)


def test_ghe_com_uses_its_subdomain_for_the_api() -> None:
    host = Host("https://octocorp.ghe.com")

    assert host.enterprise
    assert host.api_url == "https://api.octocorp.ghe.com"
    assert host.noreply_domain == "users.noreply.octocorp.ghe.com"


def test_github_com_environment_keeps_the_existing_token_variable() -> None:
    assert DEFAULT_HOST.environment == {}
    assert DEFAULT_HOST.token_environment("secret") == {"GH_TOKEN": "secret"}


def test_enterprise_environment_targets_the_host_and_enterprise_token() -> None:
    host = Host("https://ghe.example.com")

    assert host.environment == {"GH_HOST": "ghe.example.com"}
    assert host.token_environment("secret") == {
        "GH_HOST": "ghe.example.com",
        "GH_ENTERPRISE_TOKEN": "secret",
    }
