from __future__ import annotations

import time

import pytest

from wonka.redact import OUTPUT_TAIL_CHARS, log_tail, redact


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("password=hunter2 failed", "hunter2"),
        ("DB_PASSWORD: hunter2", "hunter2"),
        ('{"api_key": "abc 123"}', "abc 123"),
        ("client_secret = 'hunter2'", "hunter2"),
        ("https://user:hunter2@example.com/repo.git", "hunter2"),
        ("Authorization: Bearer abcdefgh12345678", "abcdefgh12345678"),
        ("curl -H 'Bearer abcdefgh12345678'", "abcdefgh12345678"),
        ("got ghp_" + "a" * 36, "ghp_"),
        ("got github_pat_" + "a" * 30, "github_pat_"),
        ("got sk-" + "a" * 30, "sk-"),
        ("got AKIAABCDEFGHIJKLMNOP", "AKIAABCDEFGHIJKLMNOP"),
        ("got xoxb-1234567890", "xoxb-"),
        ("got eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIx.c2lnbmF0dXJl", "eyJ"),
        ("-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----", "abc"),
        ("-----BEGIN PRIVATE KEY-----\nabc cut off here", "abc"),
    ],
)
def test_a_recognizable_secret_is_removed(text: str, secret: str) -> None:
    redacted = redact(text)

    assert secret not in redacted
    assert "<redacted>" in redacted


def test_the_value_of_a_credential_variable_is_removed_wherever_it_appears(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ACME_TOKEN", "plainlooking")

    assert redact("sent plainlooking to it") == "sent <redacted> to it"


def test_a_short_variable_value_does_not_erase_ordinary_words(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ACME_KEY", "test")

    assert redact("1 test failed") == "1 test failed"


@pytest.mark.parametrize(
    "text",
    [
        "FAILED tests/test_a.py::test_b - assert 1 == 2",
        "E   KeyError: 'name'",
        "https://example.com/repo.git",
        "=== 3 passed in 0.12s ===",
    ],
)
def test_ordinary_test_output_is_kept(text: str) -> None:
    assert redact(text) == text


def test_a_log_keeps_only_the_end_of_a_long_output() -> None:
    tail = log_tail("a" * OUTPUT_TAIL_CHARS + "the end")

    assert len(tail) == OUTPUT_TAIL_CHARS
    assert tail.endswith("the end")


def test_the_cut_cannot_leave_half_a_secret() -> None:
    text = "password=" + "s" * OUTPUT_TAIL_CHARS

    assert "s" * 8 not in log_tail(text)


def test_a_long_unbroken_line_is_redacted_in_linear_time() -> None:
    # A minified bundle or a base64 blob: one run of word characters with no
    # credential name in it took seconds once, growing with its square.
    start = time.perf_counter()
    redact("a" * 50_000)
    redact("token" * 10_000)
    assert time.perf_counter() - start < 1


def test_a_credential_name_ending_a_long_run_is_still_found() -> None:
    redacted = redact("x" * 20_000 + "_api_key=hunter2xyz rest")

    assert "hunter2xyz" not in redacted
    assert redacted.endswith("_api_key=<redacted> rest")


def test_a_credential_name_inside_a_run_keeps_the_whole_run_as_its_name() -> None:
    assert redact("a.my-token_v2: hunter2xyz") == "a.my-token_v2: <redacted>"
