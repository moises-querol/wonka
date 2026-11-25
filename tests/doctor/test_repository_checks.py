"""The doctor's read-only checks of one repository."""

from __future__ import annotations

from pathlib import Path

import pytest
from fake_github import FakeGitHub
from helpers import ISSUE_URL, FakeAgentRuns, check_lines, configure

from wonka import cli
from wonka.doctor import command as doctor
from wonka.doctor import repository
from wonka.doctor.checklist import Checklist, State
from wonka.git import AppError, GitError, GitHubApp


def test_issue_repository_checks_are_read_only_and_aggregate_results(
    diagnostics: FakeGitHub,
    agent_runs: FakeAgentRuns,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["doctor", ISSUE_URL]) == 0

    output = capsys.readouterr().out
    assert "[PASS] issue read: read issue #42: Add a feature" in output
    assert "[PASS] issue comments read" in output
    assert "[PASS] repository clone access" in output
    assert "[PASS] pull requests read" in output
    assert (
        "[PASS] issue, sub-issue, and blocked-by creation: the token's user has "
        "push, triage" in output
    )
    assert "[PASS] check runs read" in output
    assert "[PASS] uv.lock present" in output
    assert "[PASS] uv.lock includes pytest" in output
    assert "[NOT VERIFIED] push permission" in output
    assert "[NOT VERIFIED] pull request creation" in output
    assert "[PASS] push permission" not in output
    assert "[PASS] pull request creation" not in output
    assert diagnostics.content_reads == [("acme/widgets", "uv.lock", "main")]
    assert agent_runs.model.probe_requests == []
    assert list((tmp_path / "workspace").iterdir()) == []


def test_the_base_branch_is_checked_and_its_lock_file_read(
    diagnostics: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\nbase_branch = "develop"\n')
    monkeypatch.setattr(repository, "remote_has_branch", lambda *args, **kwargs: True)
    diagnostics.repository_contents[("acme/widgets", "uv.lock", "develop")] = (
        b'[[package]]\nname = "pytest"\nversion = "8.0.0"\n'
    )

    assert cli.main(["doctor", ISSUE_URL]) == 0

    output = capsys.readouterr().out
    assert "[PASS] base branch present: base branch develop exists" in output
    assert diagnostics.content_reads == [("acme/widgets", "uv.lock", "develop")]


def test_a_missing_base_branch_fails_doctor(
    diagnostics: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\nbase_branch = "nope"\n')
    monkeypatch.setattr(repository, "remote_has_branch", lambda *args, **kwargs: False)

    assert cli.main(["doctor", ISSUE_URL]) == 1

    output = capsys.readouterr().out
    assert check_lines(output, "base branch present")[0].startswith(
        "[FAIL] base branch present: acme/widgets has no branch 'nope'"
    )
    assert check_lines(output, "uv.lock present")[0].startswith("[NOT VERIFIED]")
    assert diagnostics.content_reads == []


def test_repository_url_skips_issue_only_checks(
    diagnostics: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["doctor", "https://github.com/acme/widgets.git/"]) == 0
    output = capsys.readouterr().out
    assert "issue read" not in output
    assert "issue comments read" not in output


@pytest.mark.parametrize(
    ("failure", "name", "remediation"),
    [
        ("issue", "issue read", "issues on this repository"),
        ("comments", "issue comments read", "issues and their comments"),
        ("pull_requests", "pull requests read", "pull requests read access"),
        ("checks", "check runs read", "checks read access"),
        ("contents", "uv.lock present", "Commit uv.lock"),
    ],
)
def test_repository_permission_failures_do_not_hide_later_checks(
    failure: str,
    name: str,
    remediation: str,
    diagnostics: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    diagnostics.read_failures[failure] = GitError("HTTP 403: forbidden")

    assert cli.main(["doctor", ISSUE_URL]) == 1
    output = capsys.readouterr().out
    assert check_lines(output, name)[0].startswith(f"[FAIL] {name}:")
    assert remediation in output
    assert "push permission" in output
    assert ", lessons: " in output


def test_failed_remote_leaves_branch_dependent_checks_not_verified(
    diagnostics: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def denied(*args: object, **kwargs: object) -> str:
        raise GitError("git failed: permission denied")

    monkeypatch.setattr(repository, "default_branch", denied)

    assert cli.main(["doctor", ISSUE_URL]) == 1
    output = capsys.readouterr().out
    assert "Grant repository contents read access" in output
    for name in (
        "check runs read",
        "uv.lock present",
        "uv.lock includes pytest",
        "go.sum present",
    ):
        assert check_lines(output, name)[0].startswith(f"[NOT VERIFIED] {name}:")


def test_uninstalled_app_prints_link_and_never_passes_dependent_checks(
    diagnostics: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app = object.__new__(GitHubApp)
    monkeypatch.setattr(app, "name", lambda: "wonka[bot]")

    def uninstalled(slug: str) -> dict[str, str]:
        raise AppError(
            "The GitHub App is not installed. Install it at "
            "https://github.com/apps/wonka/installations/new"
        )

    monkeypatch.setattr(app, "environment", uninstalled)
    monkeypatch.setattr(doctor.settings, "github_account", lambda: app)

    assert cli.main(["doctor", ISSUE_URL]) == 1
    output = capsys.readouterr().out
    assert "GitHub App wonka[bot]" in output
    assert "https://github.com/apps/wonka/installations/new" in output
    for name in repository._repository_check_names(doctor._parse_reference(ISSUE_URL)):
        assert check_lines(output, name)[0].startswith(f"[NOT VERIFIED] {name}:")


@pytest.mark.parametrize(
    ("lock", "detail"),
    [
        (b"not = [valid", "not readable TOML"),
        (b"\xff", "not readable TOML"),
        (b'[[package]]\nname = "ruff"\n', "no package named pytest"),
    ],
)
def test_lock_parse_and_pytest_failures(
    lock: bytes,
    detail: str,
    diagnostics: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    diagnostics.repository_contents[("acme/widgets", "uv.lock", "main")] = lock

    assert cli.main(["doctor", ISSUE_URL]) == 1
    output = capsys.readouterr().out
    assert "[PASS] uv.lock present" in output
    assert "[FAIL] uv.lock includes pytest" in output
    assert detail in output


def test_a_go_repository_checks_its_go_sum(
    diagnostics: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    del diagnostics.repository_contents[("acme/widgets", "uv.lock", "main")]
    diagnostics.repository_contents[("acme/widgets", "go.sum", "main")] = b"modules\n"

    assert cli.main(["doctor", ISSUE_URL]) == 0

    output = capsys.readouterr().out
    assert "[PASS] go.sum present" in output
    assert "uv.lock present" not in output
    assert diagnostics.content_reads == [
        ("acme/widgets", "uv.lock", "main"),
        ("acme/widgets", "go.sum", "main"),
        # The image check reads the Go version.
        ("acme/widgets", "go.mod", "main"),
    ]


def test_a_repository_with_no_lock_file_fails_naming_the_setting(
    diagnostics: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    del diagnostics.repository_contents[("acme/widgets", "uv.lock", "main")]

    assert cli.main(["doctor", ISSUE_URL]) == 1

    output = capsys.readouterr().out
    assert "[FAIL] toolchain detected" in output
    assert '[repositories."acme/widgets"]' in output


def test_a_go_module_without_dependencies_needs_no_go_sum(
    diagnostics: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    del diagnostics.repository_contents[("acme/widgets", "uv.lock", "main")]
    diagnostics.repository_contents[("acme/widgets", "go.mod", "main")] = b"module x\n"

    assert cli.main(["doctor", ISSUE_URL]) == 0

    assert "[PASS] go.mod present" in capsys.readouterr().out


def test_a_section_that_names_the_commands_passes_without_a_lock_file(
    diagnostics: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    del diagnostics.repository_contents[("acme/widgets", "uv.lock", "main")]
    configure(
        '[repositories."acme/widgets"]\ninstall = "a"\ntest = "b"\nimage = "x:1"\n'
    )

    assert cli.main(["doctor", ISSUE_URL]) == 0

    output = capsys.readouterr().out
    assert "[PASS] toolchain detected" in output
    assert check_lines(output, "toolchain images") == [
        "[PASS] toolchain images: root (custom): x:1"
    ]


def test_a_section_that_names_the_commands_but_no_image_fails(
    diagnostics: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    del diagnostics.repository_contents[("acme/widgets", "uv.lock", "main")]
    configure('[repositories."acme/widgets"]\ninstall = "a"\ntest = "b"\n')

    assert cli.main(["doctor", ISSUE_URL]) == 1

    (line,) = check_lines(capsys.readouterr().out, "toolchain images")
    assert line.startswith('[FAIL] toolchain images: [repositories."acme/widgets"]')


def test_each_folders_image_is_named_with_its_declared_version(
    diagnostics: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    del diagnostics.repository_contents[("acme/widgets", "uv.lock", "main")]
    contents = diagnostics.repository_contents
    contents[("acme/widgets", "go.mod", "main")] = b"module x\n\ngo 1.25.1\n"
    contents[("acme/widgets", "web/.nvmrc", "main")] = b"v22.3.0\n"
    diagnostics.tree_paths = ["web/package-lock.json"]

    cli.main(["doctor", ISSUE_URL])

    assert check_lines(capsys.readouterr().out, "toolchain images") == [
        "[PASS] toolchain images: root (go): docker.io/library/golang:1.25; "
        "web/ (node): docker.io/library/node:22"
    ]


def test_a_node_repository_checks_its_test_script(
    diagnostics: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    del diagnostics.repository_contents[("acme/widgets", "uv.lock", "main")]
    contents = diagnostics.repository_contents
    contents[("acme/widgets", "package-lock.json", "main")] = b"{}"
    contents[("acme/widgets", "package.json", "main")] = (
        b'{"scripts": {"test": "jest"}}'
    )

    assert cli.main(["doctor", ISSUE_URL]) == 0

    output = capsys.readouterr().out
    assert "[PASS] package-lock.json present" in output
    assert "[PASS] package.json has a test script" in output


def test_a_node_repository_without_a_test_script_fails(
    diagnostics: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    del diagnostics.repository_contents[("acme/widgets", "uv.lock", "main")]
    contents = diagnostics.repository_contents
    contents[("acme/widgets", "package-lock.json", "main")] = b"{}"
    contents[("acme/widgets", "package.json", "main")] = b'{"scripts": {}}'

    assert cli.main(["doctor", ISSUE_URL]) == 1

    output = capsys.readouterr().out
    assert "[FAIL] package.json has a test script" in output
    assert "Add scripts.test" in output


def test_a_package_json_without_its_lock_fails_naming_the_setting(
    diagnostics: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    del diagnostics.repository_contents[("acme/widgets", "uv.lock", "main")]
    diagnostics.repository_contents[("acme/widgets", "package.json", "main")] = b"{}"

    assert cli.main(["doctor", ISSUE_URL]) == 1

    output = capsys.readouterr().out
    assert "[FAIL] toolchain detected" in output
    assert "no package-lock.json" in output
    assert '[repositories."acme/widgets"]' in output


def test_a_top_level_folders_toolchain_is_reported(
    diagnostics: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    diagnostics.tree_paths = ["web/package-lock.json", "web/package.json"]
    diagnostics.repository_languages = {"Python": 700, "TypeScript": 300}

    assert cli.main(["doctor", ISSUE_URL]) == 0

    output = capsys.readouterr().out
    assert "[PASS] toolchain folders: web/ (node)" in output
    assert "[PASS] languages have toolchains: Python, TypeScript counted" in output


def test_a_repository_with_a_toolchain_only_in_a_folder_passes(
    diagnostics: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    del diagnostics.repository_contents[("acme/widgets", "uv.lock", "main")]
    diagnostics.tree_paths = ["api/go.mod"]

    assert cli.main(["doctor", ISSUE_URL]) == 0

    assert "[PASS] toolchain detected: none at the root; in api/" in (
        capsys.readouterr().out
    )


def test_a_large_language_without_a_toolchain_is_a_warning(
    diagnostics: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    diagnostics.tree_paths = ["web/package.json"]
    diagnostics.repository_languages = {"Python": 650, "TypeScript": 350}

    assert cli.main(["doctor", ISSUE_URL]) == 0

    output = capsys.readouterr().out
    assert "[WARN] languages have toolchains: acme/widgets is 10% or more " in output
    assert "TypeScript, but no folder names a toolchain" in output
    assert "1 warned" in output


def test_an_unreadable_tree_fails_the_folder_check(
    diagnostics: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    diagnostics.read_failures["tree"] = GitError("gh failed: HTTP 403")

    assert cli.main(["doctor", ISSUE_URL]) == 1

    output = capsys.readouterr().out
    assert "[FAIL] toolchain folders: gh failed: HTTP 403" in output
    assert "[NOT VERIFIED] languages have toolchains" in output


def test_enterprise_repository_urls_and_ls_remote_environment(
    diagnostics: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\nurl = "https://ghe.example.com"\n')
    calls: list[tuple[str, dict[str, str] | None]] = []

    def remote(url: str, *, environment: dict[str, str] | None = None) -> str:
        calls.append((url, environment))
        return "main"

    monkeypatch.setattr(repository, "default_branch", remote)

    assert cli.main(["doctor", "https://ghe.example.com/acme/widgets/issues/42"]) == 0

    assert calls == [
        ("https://ghe.example.com/acme/widgets.git", {"GH_HOST": "ghe.example.com"})
    ]
    assert "read issue #42" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("settings", "state", "detail"),
    [
        (
            {"has_issues": False, "permissions": {"push": True}},
            "FAIL",
            "acme/widgets has issues turned off",
        ),
        (
            {"has_issues": True, "permissions": {"pull": True}},
            "FAIL",
            "has only pull access to acme/widgets; give it at least the triage role",
        ),
        ({"has_issues": True}, "NOT VERIFIED", "did not show the token's role"),
    ],
)
def test_doctor_says_what_filing_sub_issues_is_missing(
    diagnostics: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
    settings: dict[str, object],
    state: str,
    detail: str,
) -> None:
    diagnostics.repository_settings = settings

    cli.main(["doctor", ISSUE_URL])

    (line,) = check_lines(
        capsys.readouterr().out, "issue, sub-issue, and blocked-by creation"
    )
    assert line.startswith(f"[{state}]")
    assert detail in line


@pytest.mark.parametrize(
    ("granted", "state"),
    [("write", State.PASS), ("read", State.FAIL), (None, State.FAIL)],
)
def test_doctor_checks_the_app_may_write_issues(
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    granted: str | None,
    state: State,
) -> None:
    app = object.__new__(GitHubApp)
    permissions = {"issues": granted} if granted else {}
    monkeypatch.setattr(app, "permissions", lambda slug: permissions)
    github.account = app  # type: ignore[assignment]
    checklist = Checklist()

    repository._issue_writes(checklist, github, "acme/widgets")  # type: ignore[arg-type]

    (result,) = checklist.results
    assert result.state is state
    if state is State.FAIL:
        assert "grant Issues: read and write" in result.detail


def test_a_rust_repository_checks_its_cargo_lock_and_names_its_image(
    diagnostics: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    del diagnostics.repository_contents[("acme/widgets", "uv.lock", "main")]
    contents = diagnostics.repository_contents
    contents[("acme/widgets", "Cargo.lock", "main")] = b"version = 4\n"
    contents[("acme/widgets", "rust-toolchain.toml", "main")] = (
        b'[toolchain]\nchannel = "1.85.0"\n'
    )
    diagnostics.repository_languages = {"Rust": 90, "Shell": 10}
    diagnostics.tree_paths = ["Cargo.lock", "Cargo.toml", "src/lib.rs"]

    assert cli.main(["doctor", ISSUE_URL]) == 0

    output = capsys.readouterr().out
    assert "[PASS] Cargo.lock present" in output
    assert check_lines(output, "toolchain images") == [
        "[PASS] toolchain images: root (rust): docker.io/library/rust:1.85"
    ]
    assert check_lines(output, "languages have toolchains")[0].startswith("[PASS]")


def test_a_cargo_toml_without_its_lock_fails_naming_the_lock_and_the_setting(
    diagnostics: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    del diagnostics.repository_contents[("acme/widgets", "uv.lock", "main")]
    diagnostics.repository_contents[("acme/widgets", "Cargo.toml", "main")] = (
        b'[package]\nname = "widgets"\n'
    )

    assert cli.main(["doctor", ISSUE_URL]) == 1

    (line,) = check_lines(capsys.readouterr().out, "toolchain detected")
    assert line.startswith("[FAIL] toolchain detected")
    assert "no Cargo.lock" in line
    assert '[repositories."acme/widgets"]' in line


def test_doctor_checks_status_writes_only_with_the_read_check(
    diagnostics: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    cli.main(["doctor", ISSUE_URL])
    assert check_lines(capsys.readouterr().out, "read check commit status") == []

    configure("[github]\nread_check = true\n")
    cli.main(["doctor", ISSUE_URL])

    (line,) = check_lines(capsys.readouterr().out, "read check commit status")
    assert line.startswith("[PASS] read check commit status: the token's user has")


@pytest.mark.parametrize(
    ("settings", "state", "detail"),
    [
        (
            {"has_issues": True, "permissions": {"triage": True}},
            "FAIL",
            "has only triage access to acme/widgets; give it at least the write role",
        ),
        ({"has_issues": True}, "NOT VERIFIED", "needs Commit statuses read and write"),
    ],
)
def test_doctor_says_what_setting_the_read_check_status_is_missing(
    diagnostics: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
    settings: dict[str, object],
    state: str,
    detail: str,
) -> None:
    configure("[github]\nread_check = true\n")
    diagnostics.repository_settings = settings

    cli.main(["doctor", ISSUE_URL])

    (line,) = check_lines(capsys.readouterr().out, "read check commit status")
    assert line.startswith(f"[{state}]")
    assert detail in line


@pytest.mark.parametrize(
    ("granted", "state"),
    [("write", State.PASS), ("read", State.FAIL), (None, State.FAIL)],
)
def test_doctor_checks_the_app_may_write_commit_statuses(
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    granted: str | None,
    state: State,
) -> None:
    app = object.__new__(GitHubApp)
    permissions = {"statuses": granted} if granted else {}
    monkeypatch.setattr(app, "permissions", lambda slug: permissions)
    github.account = app  # type: ignore[assignment]
    checklist = Checklist()

    repository._status_writes(checklist, github, "acme/widgets")  # type: ignore[arg-type]

    (result,) = checklist.results
    assert result.state is state
    if state is State.FAIL:
        assert "grant Commit statuses: read and write" in result.detail
