from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from helpers import (
    ISSUE_URL,
    FakeAgentRuns,
    FakeGitHub,
    FakePodman,
    config_file,
    configure,
    container,
    printed,
    steps,
    write_profiles,
)
from langchain_core.exceptions import (
    ModelAPIError,
    ModelAuthenticationError,
    ModelNotFoundError,
    ModelTimeoutError,
)

from wonka import cli, environment
from wonka.config import load_config
from wonka.doctor import command as doctor
from wonka.git import AppError, GitError, GitHubApp
from wonka.models import ModelFactory


@pytest.fixture(autouse=True)
def local_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        doctor.process,
        "run",
        lambda arguments, **kwargs: f"{arguments[0]} version 1.2.3\n",
    )


@pytest.fixture(autouse=True)
def fake_github(github: FakeGitHub) -> FakeGitHub:
    """Keep every local doctor check independent of the host's gh login."""
    return github


@pytest.fixture
def diagnostics(github: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> FakeGitHub:
    monkeypatch.setattr(doctor, "default_branch", lambda *args, **kwargs: "main")
    github.repository_contents[("acme/widgets", "uv.lock", "main")] = (
        b'[[package]]\nname = "pytest"\nversion = "8.0.0"\n'
    )
    return github


def lines(output: str, name: str) -> list[str]:
    return [line for line in output.splitlines() if f"] {name}:" in line]


def test_local_checks_pass_without_provider_keys_or_model_requests(
    monkeypatch: pytest.MonkeyPatch,
    agent_runs: FakeAgentRuns,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY")

    assert cli.main(["doctor"]) == 0

    output, err = capsys.readouterr()
    assert err == ""
    assert "none found" in output
    assert "OPENAI_API_KEY is not set" in output
    assert agent_runs.model.probe_requests == []
    assert lines(output, "model roles plan, review, rebase") == [
        "[PASS] model roles plan, review, rebase: "
        "openai:gpt-5.6-Terra, effort medium, 40 steps; OPENAI_API_KEY is not set"
    ]
    assert lines(output, "model role implement") == [
        "[PASS] model role implement: "
        "openai:gpt-5.6-Terra, effort medium, 120 steps; OPENAI_API_KEY is not set"
    ]
    assert lines(output, "model role refactor") == [
        "[PASS] model role refactor: "
        "openai:gpt-5.6-Terra, effort medium, 60 steps; OPENAI_API_KEY is not set"
    ]
    assert lines(
        output, "model roles triage, amend, pull_request, commit, reply, lessons"
    ) == [
        "[PASS] model roles triage, amend, pull_request, commit, reply, lessons: "
        "openai:gpt-5.6-Terra, effort medium; OPENAI_API_KEY is not set"
    ]


def test_roles_with_their_own_settings_get_their_own_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_profiles(
        '[deep]\nprovider = "openai"\nmodel = "gpt-5.6-Terra"\n'
        'reasoning_effort = "high"\n'
    )
    configure('[roles]\nimplement = "deep"\n[max_agent_steps]\nimplement = 60\n')

    assert cli.main(["doctor"]) == 0

    output = capsys.readouterr().out
    assert lines(output, "model role implement") == [
        "[PASS] model role implement: profile deep (openai:gpt-5.6-Terra), "
        "effort high, 60 steps; OPENAI_API_KEY is set"
    ]
    assert lines(output, "model roles plan, review, rebase")


def test_doctor_passes_with_the_example_config_file(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    example = Path(__file__).parents[2] / "config.example.toml"
    monkeypatch.setenv("WONKA_CONFIG", str(example))

    assert cli.main(["doctor"]) == 0

    assert "[FAIL]" not in capsys.readouterr().out


def test_a_clean_run_prints_only_checks_a_summary_and_the_url_hint(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["doctor"]) == 0

    *checks, summary, hint = capsys.readouterr().out.splitlines()
    assert all(line.startswith("[PASS] ") for line in checks)
    assert summary == f"{len(checks)} passed, 0 failed, 0 not verified"
    assert hint == "Add an issue or repository URL to check repository access too."


def test_only_the_first_line_of_a_version_is_shown(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        doctor.process,
        "run",
        lambda arguments, **kwargs: (
            f"{arguments[0]} version 2.46.0\nhttps://example/\n"
        ),
    )

    assert cli.main(["doctor"]) == 0

    output = capsys.readouterr().out
    assert lines(output, "gh installation") == [
        "[PASS] gh installation: gh version 2.46.0"
    ]
    assert "https://example/" not in output


def test_an_existing_workspace_is_writable_not_created(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["doctor"]) == 0
    assert "workspace: created and writable" in capsys.readouterr().out

    assert cli.main(["doctor"]) == 0
    assert lines(capsys.readouterr().out, "workspace")[0].startswith(
        "[PASS] workspace: writable: "
    )


@pytest.mark.parametrize("executable", ["git", "gh", "uv"])
def test_one_missing_tool_does_not_stop_later_checks(
    executable: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def run(arguments: list[str], **kwargs: object) -> str:
        if arguments[0] == executable:
            raise GitError(f"{executable} is not installed or not on PATH.")
        return f"{arguments[0]} version 2.0\n"

    monkeypatch.setattr(doctor.process, "run", run)

    assert cli.main(["doctor"]) == 1

    output = capsys.readouterr().out
    assert f"[FAIL] {executable} installation" in output
    assert f"Install {executable}" in output
    for other in {"git", "gh", "uv"} - {executable}:
        assert f"[PASS] {other} installation: {other} version 2.0" in output
    assert ", lessons: " in output


def test_enterprise_identity_guidance_and_token_source(
    diagnostics: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\nurl = "https://ghe.example.com"\n')
    monkeypatch.setenv("GH_ENTERPRISE_TOKEN", "enterprise-secret")

    assert cli.main(["doctor"]) == 0

    output = capsys.readouterr().out
    assert "octocat (GH_ENTERPRISE_TOKEN)" in output
    assert "gh auth login --hostname <host>" not in output


def test_enterprise_identity_failure_suggests_host_login(
    diagnostics: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\nurl = "https://ghe.example.com"\n')
    diagnostics.read_failures["identity"] = GitError("not signed in")

    assert cli.main(["doctor"]) == 1
    assert "gh auth login --hostname <host>" in capsys.readouterr().out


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

    monkeypatch.setattr(doctor, "default_branch", remote)

    assert cli.main(["doctor", "https://ghe.example.com/acme/widgets/issues/42"]) == 0

    assert calls == [
        ("https://ghe.example.com/acme/widgets.git", {"GH_HOST": "ghe.example.com"})
    ]
    assert "read issue #42" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("token", "source"), [("gh-secret", "GH_TOKEN"), (None, "gh auth login")]
)
def test_user_identity_names_its_authentication_source(
    token: str | None,
    source: str,
    diagnostics: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    if token is None:
        monkeypatch.delenv("GH_TOKEN", raising=False)
    else:
        monkeypatch.setenv("GH_TOKEN", token)

    assert cli.main(["doctor"]) == 0
    assert f"octocat ({source})" in capsys.readouterr().out


def test_identity_and_debug_output_redact_every_known_secret(
    diagnostics: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("GH_TOKEN", "gh-secret-value")
    monkeypatch.setenv("GH_ENTERPRISE_TOKEN", "enterprise-secret-value")
    monkeypatch.setenv("GITHUB_ENTERPRISE_TOKEN", "github-enterprise-secret-value")
    monkeypatch.setenv("OPENAI_API_KEY", "provider-secret-value")
    diagnostics.read_failures["identity"] = GitError(
        "rejected gh-secret-value, enterprise-secret-value, "
        "github-enterprise-secret-value and provider-secret-value"
    )

    assert cli.main(["doctor", "--debug"]) == 1

    output = capsys.readouterr()
    combined = output.out + output.err
    assert "gh-secret-value" not in combined
    assert "enterprise-secret-value" not in combined
    assert "provider-secret-value" not in combined
    assert "<redacted>" in "\n".join(printed(output.out))
    assert any("<redacted>" in step for step in steps(output.out))
    assert "doctor: starting read-only diagnostics" in steps(output.out)


def test_config_errors_keep_the_normal_filename_and_text(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("[apply]\nmax_rounds = 0\n")

    with pytest.raises(ValueError, match="positive integer") as caught:
        load_config(config_file(), required=True)

    assert cli.main(["doctor"]) == 1
    output = capsys.readouterr().out
    assert f"[FAIL] config file: {str(caught.value).rstrip('.')}. Correct" in output
    assert "[NOT VERIFIED] workspace" in output
    assert "[NOT VERIFIED] model roles: " in output


def test_missing_explicit_config_is_a_checklist_failure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    missing = tmp_path / "missing.toml"
    monkeypatch.setenv("WONKA_CONFIG", str(missing))

    assert cli.main(["doctor"]) == 1
    assert str(missing) in capsys.readouterr().out


def test_workspace_write_failure_is_actionable(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def unwritable(*args: object, **kwargs: object) -> None:
        raise OSError("disk is read-only")

    monkeypatch.setattr(doctor.tempfile, "NamedTemporaryFile", unwritable)

    assert cli.main(["doctor"]) == 1
    output = capsys.readouterr().out
    assert "disk is read-only" in output
    assert "workspace creatable and writable" in output


def test_prompt_overrides_list_matches_and_reject_every_other_filename(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    (prompts / "plan.md").write_text("plan", encoding="utf-8")
    (prompts / "review.md").write_text("review", encoding="utf-8")
    (prompts / "plna.md").write_text("typo", encoding="utf-8")
    (prompts / "security.md").write_text("no rules", encoding="utf-8")

    assert cli.main(["doctor"]) == 1
    output = capsys.readouterr().out
    assert "[PASS] prompt override plan.md" in output
    assert "[PASS] prompt override review.md" in output
    assert "[FAIL] prompt override plna.md" in output
    assert "rename it to one of:" in output
    assert "[FAIL] prompt override security.md" in output
    assert "the security rules cannot be overridden" in output


def test_absent_prompt_directory_is_not_a_failure(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["doctor"]) == 0
    assert "prompt overrides: none; directory" in capsys.readouterr().out


def test_python_runs_on_the_host_without_an_image(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["doctor"]) == 0

    assert lines(capsys.readouterr().out, "sandbox") == [
        "[PASS] sandbox: Python code runs on the host; Go and Node in podman"
    ]


def test_the_sandbox_image_runs_without_a_network(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    configure('[toolchains.python]\nimage = "wonka-python"\n')
    calls: list[list[str]] = []

    def run(arguments: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(arguments)
        listing = arguments[1:3] == ["ps", "-a"]
        return subprocess.CompletedProcess(
            arguments, 0, "[]" if listing else "ran\n", ""
        )

    monkeypatch.setattr(environment.subprocess, "run", run)

    assert cli.main(["doctor"]) == 0

    (probe,) = [arguments for arguments in calls if arguments[1] == "run"]
    assert probe[:7] == [
        "podman",
        "run",
        "--rm",
        "--init",
        "--read-only",
        "--userns=keep-id",
        "--network=none",
    ]
    assert probe[-3:-1] == ["python", "-c"]
    assert probe[-4] == "wonka-python"
    output = capsys.readouterr().out
    assert lines(output, "python sandbox") == [
        "[PASS] python sandbox: runs with --network=none and cannot reach the network"
    ]
    assert lines(output, doctor.LEFTOVER_CONTAINERS) == [
        "[PASS] leftover sandbox containers: none"
    ]


def test_a_sandbox_image_of_a_registry_is_pulled_even_with_a_copy_here(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    image = "ghcr.io/acme/wonka-python:0.1.0"
    configure(f'[toolchains.python]\nimage = "{image}"\n')
    calls: list[list[str]] = []

    def run(arguments: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(arguments)
        listing = arguments[1:3] == ["ps", "-a"]
        return subprocess.CompletedProcess(
            arguments, 0, "[]" if listing else "ran\n", ""
        )

    monkeypatch.setattr(environment.subprocess, "run", run)

    assert cli.main(["doctor"]) == 0

    assert ["podman", "pull", "--quiet", image] in calls
    assert lines(capsys.readouterr().out, "python sandbox image") == [
        f"[PASS] python sandbox image: {image} can be pulled"
    ]


def test_a_sandbox_image_its_registry_refuses_fails_though_a_copy_still_runs(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    configure('[toolchains.python]\nimage = "ghcr.io/acme/wonka-python:0.1.0"\n')

    def run(arguments: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if arguments[1] == "pull":
            return subprocess.CompletedProcess(arguments, 125, "", "unauthorized")
        listing = arguments[1:3] == ["ps", "-a"]
        return subprocess.CompletedProcess(
            arguments, 0, "[]" if listing else "ran\n", ""
        )

    monkeypatch.setattr(environment.subprocess, "run", run)

    assert cli.main(["doctor"]) == 1

    output = capsys.readouterr().out
    assert lines(output, "python sandbox image") == [
        "[FAIL] python sandbox image: podman could not pull "
        "ghcr.io/acme/wonka-python:0.1.0: unauthorized. Install podman, check "
        "[toolchains.python] image, and make its package public or run `podman "
        "login` for its registry."
    ]
    assert lines(output, "python sandbox")[0].startswith("[PASS] python sandbox:")


@pytest.mark.parametrize("image", ["localhost/wonka-python", "wonka-python"])
def test_a_sandbox_image_with_no_registry_is_not_pulled(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], image: str
) -> None:
    configure(f'[toolchains.python]\nimage = "{image}"\n')
    calls: list[list[str]] = []

    def run(arguments: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(arguments)
        listing = arguments[1:3] == ["ps", "-a"]
        return subprocess.CompletedProcess(
            arguments, 0, "[]" if listing else "ran\n", ""
        )

    monkeypatch.setattr(environment.subprocess, "run", run)

    assert cli.main(["doctor"]) == 0

    assert not [arguments for arguments in calls if arguments[1] == "pull"]
    assert lines(capsys.readouterr().out, "python sandbox image") == [
        f"[PASS] python sandbox image: {image} names no registry, so only this machine "
        "can use it"
    ]


def test_a_leftover_container_fails_and_names_wonka_clean(
    monkeypatch: pytest.MonkeyPatch,
    fake_podman: FakePodman,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[toolchains.python]\nimage = "wonka-python"\n')
    monkeypatch.setattr(doctor.sandbox, "probe", lambda image: "runs, offline")
    fake_podman.containers = [container("abc", "acme/widgets/42")]

    assert cli.main(["doctor"]) == 1

    output = capsys.readouterr().out
    assert lines(output, doctor.LEFTOVER_CONTAINERS) == [
        "[FAIL] leftover sandbox containers: left behind by a killed run or a "
        "reboot: abc (exited) of acme/widgets/42. Remove them with `wonka clean`."
    ]


def test_a_container_whose_issue_is_running_is_no_leftover(
    monkeypatch: pytest.MonkeyPatch,
    fake_podman: FakePodman,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[toolchains.python]\nimage = "wonka-python"\n')
    monkeypatch.setattr(doctor.sandbox, "probe", lambda image: "runs, offline")
    monkeypatch.setattr(doctor.sandbox, "issue_in_use", lambda identity: True)
    fake_podman.containers = [container("abc", "acme/widgets/42")]

    cli.main(["doctor"])

    assert lines(capsys.readouterr().out, doctor.LEFTOVER_CONTAINERS) == [
        "[PASS] leftover sandbox containers: none"
    ]


def test_a_failed_podman_listing_fails_instead_of_finding_none(
    monkeypatch: pytest.MonkeyPatch,
    fake_podman: FakePodman,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[toolchains.python]\nimage = "wonka-python"\n')
    monkeypatch.setattr(doctor.sandbox, "probe", lambda image: "runs, offline")
    fake_podman.listing_fails = True

    assert cli.main(["doctor"]) == 1

    assert lines(capsys.readouterr().out, doctor.LEFTOVER_CONTAINERS) == [
        "[FAIL] leftover sandbox containers: podman ps failed: . Check that "
        "podman is installed and `podman ps` works."
    ]


def test_an_unlabelled_container_of_the_image_is_named_but_passes(
    monkeypatch: pytest.MonkeyPatch,
    fake_podman: FakePodman,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[toolchains.python]\nimage = "wonka-python"\n')
    monkeypatch.setattr(doctor.sandbox, "probe", lambda image: "runs, offline")
    fake_podman.containers = [
        container("abc", image="localhost/wonka-python:latest"),
        container("def"),
    ]

    cli.main(["doctor"])

    assert lines(capsys.readouterr().out, doctor.LEFTOVER_CONTAINERS) == [
        "[PASS] leftover sandbox containers: none; of wonka-python without "
        "Wonka's label: abc (exited)"
    ]
    assert fake_podman.removed == []


def test_doctor_without_podman_or_an_image_asks_podman_nothing(
    fake_podman: FakePodman, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(doctor.shutil, "which", lambda name: None)

    assert cli.main(["doctor"]) == 0

    assert fake_podman.calls == []


@pytest.mark.parametrize(
    ("returncode", "stdout", "stderr", "failure"),
    [
        (125, "", "Error: wonka-python: image not known", "image not known"),
        (1, "ran\n", "", "reached the network"),
    ],
)
def test_a_broken_sandbox_image_is_actionable(
    returncode: int,
    stdout: str,
    stderr: str,
    failure: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[toolchains.python]\nimage = "wonka-python"\n')
    monkeypatch.setattr(
        environment.subprocess,
        "run",
        lambda arguments, **kwargs: subprocess.CompletedProcess(
            arguments, returncode, stdout, stderr
        ),
    )

    assert cli.main(["doctor"]) == 1

    output = capsys.readouterr().out
    assert lines(output, "python sandbox")[0].startswith("[FAIL] python sandbox: ")
    assert failure in output
    assert "confirm it stays offline" in output


def test_a_missing_podman_fails_the_sandbox_check(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    configure('[toolchains.python]\nimage = "wonka-python"\n')

    def missing(arguments: list[str], **kwargs: object) -> None:
        raise FileNotFoundError(arguments[0])

    monkeypatch.setattr(environment.subprocess, "run", missing)

    assert cli.main(["doctor"]) == 1

    output = capsys.readouterr().out
    assert lines(output, "python sandbox")[0].startswith(
        "[FAIL] python sandbox: podman is required"
    )
    assert "Install podman" in output


@pytest.mark.parametrize(
    ("outcome", "diagnostic"),
    [
        ("tool_call", "returned the requested doctor_probe tool call"),
        ("text_only", "did not contain the required doctor_probe"),
        (ModelAuthenticationError("bad key"), "was rejected"),
        (ModelNotFoundError("missing"), "unknown model"),
        (ModelTimeoutError("slow"), "request timed out"),
        (ModelAPIError("unavailable"), "provider request failed"),
    ],
)
def test_model_probe_outcomes_and_role_deduplication(
    outcome: str | Exception,
    diagnostic: str,
    agent_runs: FakeAgentRuns,
    capsys: pytest.CaptureFixture[str],
) -> None:
    agent_runs.model.probe_outcome = outcome

    expected = int(outcome != "tool_call")
    assert cli.main(["doctor", "--models"]) == expected

    output = capsys.readouterr().out
    assert diagnostic in output
    assert len(agent_runs.model.probe_requests) == 1
    assert agent_runs.model.bound_tools == [(["doctor_probe"], None)]
    assert len(lines(output, "model probe openai:gpt-5.6-Terra")) == 1


def test_missing_probe_key_skips_client_construction(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY")

    def unexpected(*args: object) -> None:
        raise AssertionError("a model client was constructed")

    monkeypatch.setattr(ModelFactory, "create", unexpected)

    assert cli.main(["doctor", "--models"]) == 1
    output = capsys.readouterr().out
    assert "OPENAI_API_KEY is not set; add it to .env" in output
    assert ", lessons: " in output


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
    monkeypatch.setattr(doctor, "remote_has_branch", lambda *args, **kwargs: True)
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
    monkeypatch.setattr(doctor, "remote_has_branch", lambda *args, **kwargs: False)

    assert cli.main(["doctor", ISSUE_URL]) == 1

    output = capsys.readouterr().out
    assert lines(output, "base branch present")[0].startswith(
        "[FAIL] base branch present: acme/widgets has no branch 'nope'"
    )
    assert lines(output, "uv.lock present")[0].startswith("[NOT VERIFIED]")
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
    assert lines(output, name)[0].startswith(f"[FAIL] {name}:")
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

    monkeypatch.setattr(doctor, "default_branch", denied)

    assert cli.main(["doctor", ISSUE_URL]) == 1
    output = capsys.readouterr().out
    assert "Grant repository contents read access" in output
    for name in (
        "check runs read",
        "uv.lock present",
        "uv.lock includes pytest",
        "go.sum present",
    ):
        assert lines(output, name)[0].startswith(f"[NOT VERIFIED] {name}:")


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
    for name in doctor._repository_check_names(doctor._parse_reference(ISSUE_URL)):
        assert lines(output, name)[0].startswith(f"[NOT VERIFIED] {name}:")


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
    configure('[repositories."acme/widgets"]\ninstall = "a"\ntest = "b"\n')

    assert cli.main(["doctor", ISSUE_URL]) == 0

    assert "[PASS] toolchain detected" in capsys.readouterr().out


def test_config_errors_have_one_full_stop(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[nonsense]\nmodel = "openai:x"\n')
    checklist = doctor.Checklist()

    def read() -> str:
        load_config(config_file(), required=True)
        return "valid"

    checklist.run("config file", read, "Fix it.")
    doctor._models(checklist)
    output = capsys.readouterr().out
    assert ".." not in output
    assert "nonsense. Fix it." in output
    assert "nonsense. Correct the config file" in output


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


def test_each_toolchains_image_is_pulled_and_probed(
    monkeypatch: pytest.MonkeyPatch,
    fake_podman: FakePodman,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure(
        '[toolchains.python]\nimage = "wonka-python"\n'
        '[toolchains.node]\nimage = "registry.example.com/node:26"\n'
    )
    probed: list[str] = []
    monkeypatch.setattr(doctor.sandbox, "pull", lambda image: f"{image} pulled")
    monkeypatch.setattr(
        doctor.sandbox, "probe", lambda image: probed.append(image) or "offline"
    )

    cli.main(["doctor"])

    output = capsys.readouterr().out
    assert "[PASS] node sandbox image: registry.example.com/node:26 pulled" in output
    assert "[PASS] node sandbox: offline" in output
    assert probed == ["wonka-python", "registry.example.com/node:26"]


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
