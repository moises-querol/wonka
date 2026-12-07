from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from fake_github import FakeGitHub
from helpers import (
    FakeAgentRuns,
    FakePodman,
    check_lines,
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
from wonka.config_file import load_config
from wonka.doctor import command as doctor
from wonka.git import GitError
from wonka.models import ModelFactory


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
    assert check_lines(output, "model roles plan, review, rebase") == [
        "[PASS] model roles plan, review, rebase: "
        "openai:gpt-5.6-Terra, effort medium, 40 steps; OPENAI_API_KEY is not set"
    ]
    assert check_lines(output, "model role implement") == [
        "[PASS] model role implement: "
        "openai:gpt-5.6-Terra, effort medium, 120 steps; OPENAI_API_KEY is not set"
    ]
    assert check_lines(output, "model role refactor") == [
        "[PASS] model role refactor: "
        "openai:gpt-5.6-Terra, effort medium, 60 steps; OPENAI_API_KEY is not set"
    ]
    assert check_lines(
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
    assert check_lines(output, "model role implement") == [
        "[PASS] model role implement: profile deep (openai:gpt-5.6-Terra), "
        "effort high, 60 steps; OPENAI_API_KEY is set"
    ]
    assert check_lines(output, "model roles plan, review, rebase")


def test_a_keyless_provider_on_this_machine_is_called_local(
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_profiles(
        '[small]\nprovider = "ollama"\nmodel = "ministral-3:14b"\n'
        '[remote]\nprovider = "vllm"\nmodel = "qwen3"\n'
    )
    configure(
        '[providers.vllm]\napi = "openai-chat"\n'
        'base_url = "http://gpu.example.com:8000/v1"\n'
        '[roles]\ntriage = "small"\ncommit = "remote"\n'
    )

    assert cli.main(["doctor"]) == 0

    output = capsys.readouterr().out
    assert check_lines(output, "model role triage") == [
        "[PASS] model role triage: profile small (ollama:ministral-3:14b), "
        "effort medium; no provider key required (local)"
    ]
    assert check_lines(output, "model role commit") == [
        "[PASS] model role commit: profile remote (vllm:qwen3), "
        "effort medium; no provider key required"
    ]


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
    assert check_lines(output, "gh installation") == [
        "[PASS] gh installation: gh version 2.46.0"
    ]
    assert "https://example/" not in output


def test_an_existing_workspace_is_writable_not_created(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["doctor"]) == 0
    assert "workspace: created and writable" in capsys.readouterr().out

    assert cli.main(["doctor"]) == 0
    assert check_lines(capsys.readouterr().out, "workspace")[0].startswith(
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


def test_pythons_built_in_image_is_pulled_and_probed_without_an_image_setting(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[list[str]] = []

    def run(arguments: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(arguments)
        listing = arguments[1:3] == ["ps", "-a"]
        return subprocess.CompletedProcess(
            arguments, 0, "[]" if listing else "ran\n", ""
        )

    monkeypatch.setattr(environment.subprocess, "run", run)

    assert cli.main(["doctor"]) == 0

    image = "ghcr.io/astral-sh/uv:debian"
    assert ["podman", "pull", "--quiet", image] in calls
    (probe,) = [arguments for arguments in calls if arguments[1] == "run"]
    assert "--network=none" in probe
    assert probe[-4:-1] == [image, "python", "-c"]
    output = capsys.readouterr().out
    assert check_lines(output, "sandbox") == [
        "[PASS] sandbox: every repository's code runs in podman"
    ]
    assert check_lines(output, "python sandbox image") == [
        f"[PASS] python sandbox image: {image} can be pulled"
    ]
    assert check_lines(output, "python sandbox") == [
        "[PASS] python sandbox: runs with --network=none and cannot reach the network"
    ]
    assert "on the host" not in output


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
    assert check_lines(output, "python sandbox") == [
        "[PASS] python sandbox: runs with --network=none and cannot reach the network"
    ]
    assert check_lines(output, doctor.LEFTOVER_CONTAINERS) == [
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
    assert check_lines(capsys.readouterr().out, "python sandbox image") == [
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
    assert check_lines(output, "python sandbox image") == [
        "[FAIL] python sandbox image: podman could not pull "
        "ghcr.io/acme/wonka-python:0.1.0: unauthorized. Install podman, check "
        "[toolchains.python] image, and make its package public or run `podman "
        "login` for its registry."
    ]
    assert check_lines(output, "python sandbox")[0].startswith("[PASS] python sandbox:")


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
    assert check_lines(capsys.readouterr().out, "python sandbox image") == [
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
    assert check_lines(output, doctor.LEFTOVER_CONTAINERS) == [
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

    assert check_lines(capsys.readouterr().out, doctor.LEFTOVER_CONTAINERS) == [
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

    assert check_lines(capsys.readouterr().out, doctor.LEFTOVER_CONTAINERS) == [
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

    assert check_lines(capsys.readouterr().out, doctor.LEFTOVER_CONTAINERS) == [
        "[PASS] leftover sandbox containers: none; of wonka-python without "
        "Wonka's label: abc (exited)"
    ]
    assert fake_podman.removed == []


def test_doctor_without_podman_fails_the_sandbox_check_naming_podman_and_passt(
    fake_podman: FakePodman,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(doctor.shutil, "which", lambda name: None)

    assert cli.main(["doctor"]) == 1

    assert fake_podman.calls == []
    output = capsys.readouterr().out
    assert check_lines(output, "sandbox") == [
        "[FAIL] sandbox: podman is not installed, and every repository's code "
        "runs in a Podman container. Install podman and passt."
    ]
    assert not check_lines(output, "python sandbox")
    assert not check_lines(output, doctor.LEFTOVER_CONTAINERS)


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
    assert check_lines(output, "python sandbox")[0].startswith(
        "[FAIL] python sandbox: "
    )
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
    assert check_lines(output, "python sandbox")[0].startswith(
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
    assert len(check_lines(output, "model probe openai:gpt-5.6-Terra")) == 1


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


def test_only_pythons_image_is_pulled_and_probed(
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
    assert "[PASS] python sandbox image: wonka-python pulled" in output
    assert "node sandbox" not in output
    assert probed == ["wonka-python"]


def test_pythons_image_takes_its_default_version(
    monkeypatch: pytest.MonkeyPatch,
    fake_podman: FakePodman,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure(
        '[toolchains.python]\nimage = "registry.example.com/uv:{version}"\n'
        'default_version = "trixie"\n'
    )
    probed: list[str] = []
    monkeypatch.setattr(doctor.sandbox, "pull", lambda image: f"{image} pulled")
    monkeypatch.setattr(
        doctor.sandbox, "probe", lambda image: probed.append(image) or "offline"
    )

    cli.main(["doctor"])

    assert probed == ["registry.example.com/uv:trixie"]


def test_a_python_image_with_no_version_to_fill_fails_naming_the_table(
    fake_podman: FakePodman, capsys: pytest.CaptureFixture[str]
) -> None:
    configure('[toolchains.python]\nimage = "registry.example.com/uv:{version}"\n')

    assert cli.main(["doctor"]) == 1

    (line,) = check_lines(capsys.readouterr().out, "python sandbox image")
    assert line.startswith("[FAIL] python sandbox image: [toolchains.python] image")
    assert "default_version" in line


def test_doctor_in_a_container_checks_the_sandbox_through_container_host(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    marker = tmp_path / ".containerenv"
    marker.touch()
    monkeypatch.setattr(doctor, "CONTAINER_MARKERS", (marker,))
    socket = "unix:///run/user/1000/podman/podman.sock"
    monkeypatch.setenv("CONTAINER_HOST", socket)
    calls: list[list[str]] = []
    sockets: list[str | None] = []

    def run(arguments: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(arguments)
        sockets.append(doctor.os.environ.get("CONTAINER_HOST"))
        listing = arguments[1:3] == ["ps", "-a"]
        return subprocess.CompletedProcess(
            arguments, 0, "[]" if listing else "ran\n", ""
        )

    monkeypatch.setattr(environment.subprocess, "run", run)

    assert cli.main(["doctor"]) == 0

    output = capsys.readouterr().out
    assert check_lines(output, "sandbox") == [
        f"[PASS] sandbox: every repository's code runs in podman through "
        f"CONTAINER_HOST {socket}"
    ]
    assert check_lines(output, "python sandbox")[0].startswith("[PASS]")
    assert check_lines(output, doctor.LEFTOVER_CONTAINERS)[0].startswith("[PASS]")
    assert [arguments[1] for arguments in calls] == ["pull", "run", "ps"]
    assert sockets == [socket] * 3


@pytest.mark.parametrize("marker", [".containerenv", ".dockerenv"])
def test_doctor_in_a_container_without_container_host_fails_naming_it(
    marker: str,
    tmp_path: Path,
    fake_podman: FakePodman,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / marker).touch()
    monkeypatch.setattr(
        doctor,
        "CONTAINER_MARKERS",
        (tmp_path / ".containerenv", tmp_path / ".dockerenv"),
    )

    assert cli.main(["doctor"]) == 1

    assert fake_podman.calls == []
    output = capsys.readouterr().out
    assert check_lines(output, "sandbox") == [
        "[FAIL] sandbox: Wonka runs in a container and CONTAINER_HOST is not "
        "set, so podman cannot start a sandbox next to it. Mount the host "
        "user's Podman socket and set CONTAINER_HOST to it."
    ]
    assert not check_lines(output, "python sandbox")
    assert not check_lines(output, doctor.LEFTOVER_CONTAINERS)


@pytest.mark.parametrize(
    ("table", "line"),
    [
        (
            "",
            "clones deleted when an issue finishes, records kept 30 days, lessons kept",
        ),
        (
            "[retention]\nclone_days = 7\nlessons = false\n",
            "clones kept 7 days, records kept 30 days, no lessons",
        ),
        (
            "[retention]\nclone_days = 7\nrecord_days = 0\n",
            "clones deleted when an issue finishes, records deleted when an "
            "issue finishes, lessons kept",
        ),
        ("[retention]\nrecord_days = 0\nlessons = false\n", "zero retention"),
    ],
)
def test_doctor_reports_the_retention_in_force(
    table: str, line: str, capsys: pytest.CaptureFixture[str]
) -> None:
    configure(table)

    assert cli.main(["doctor"]) == 0

    assert check_lines(capsys.readouterr().out, "retention") == [
        f"[PASS] retention: {line}"
    ]
