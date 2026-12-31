"""The `wonka sandbox` command, with every podman call faked."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
from helpers import (
    NODE_IMAGE,
    PASTA_HELP,
    PASTA_VERSION,
    PYTHON_IMAGE,
    SANDBOX_IMAGE,
    StoredPlan,
    configure,
    podman_variables,
    sandbox,
)

from wonka import cli
from wonka.sandbox import podman
from wonka.sandbox.podman import ISSUE_LABEL


@pytest.fixture
def issue_folder(tmp_path: Path) -> Path:
    folder = tmp_path / "workspace" / "acme" / "widgets" / "42"
    (folder / "repo" / ".git").mkdir(parents=True)
    (folder / "repo" / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    sandbox()
    return folder


@pytest.fixture
def podman_calls(
    monkeypatch: pytest.MonkeyPatch, issue_folder: Path
) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_run(arguments: list[str], **kwargs: object) -> object:
        calls.append(
            {
                "arguments": arguments,
                "locked": StoredPlan(issue_folder).held(),
                **kwargs,
            }
        )
        if arguments[0] == "pasta":
            printed = PASTA_HELP if "--help" in arguments else PASTA_VERSION
            return subprocess.CompletedProcess(arguments, 0, printed, "")
        return subprocess.CompletedProcess(arguments, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    return calls


@pytest.mark.parametrize(
    "issue",
    [
        "acme/widgets#42",
        "acme/widgets/42",
        "https://github.com/acme/widgets/issues/42",
    ],
)
def test_an_issue_is_named_by_its_url_or_its_short_form(
    issue: str, podman_calls: list[dict[str, Any]]
) -> None:
    assert cli.main(["sandbox", issue]) == 0

    assert len(podman_calls) == 1


def test_a_short_form_cannot_lead_out_of_the_workspace(
    issue_folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as stopped:
        cli.main(["sandbox", "../widgets/42"])

    assert stopped.value.code == 2
    assert "Not an issue on https://github.com: ../widgets/42." in (
        capsys.readouterr().err
    )


def test_a_session_is_a_shell_without_network_in_the_labelled_container(
    podman_calls: list[dict[str, Any]], issue_folder: Path
) -> None:
    cli.main(["sandbox", "acme/widgets/42"])

    arguments = podman_calls[0]["arguments"]
    repository = issue_folder / "repo"
    assert "--network=none" in arguments
    assert f"{ISSUE_LABEL}=acme/widgets/42" in arguments
    assert f"{repository / '.git'}:{repository / '.git'}:ro" in arguments
    assert "UV_FROZEN=1" in arguments
    assert arguments[-2:] == [SANDBOX_IMAGE, "bash"]


def test_a_session_leaves_its_output_on_the_terminal(
    podman_calls: list[dict[str, Any]],
) -> None:
    cli.main(["sandbox", "acme/widgets/42"])

    assert "capture_output" not in podman_calls[0]


def test_a_command_after_the_separator_runs_with_its_own_flags(
    podman_calls: list[dict[str, Any]],
) -> None:
    cli.main(["sandbox", "acme/widgets/42", "--", "pytest", "-x", "--lf"])

    assert podman_calls[0]["arguments"][-4:] == [SANDBOX_IMAGE, "pytest", "-x", "--lf"]


def test_a_later_separator_belongs_to_the_command(
    podman_calls: list[dict[str, Any]],
) -> None:
    cli.main(["sandbox", "acme/widgets/42", "--", "git", "log", "--", "src"])

    assert podman_calls[0]["arguments"][-4:] == ["git", "log", "--", "src"]


def test_a_separator_without_a_command_opens_the_shell(
    podman_calls: list[dict[str, Any]],
) -> None:
    cli.main(["sandbox", "acme/widgets/42", "--"])

    assert podman_calls[0]["arguments"][-2:] == [SANDBOX_IMAGE, "bash"]


def test_a_command_without_the_separator_is_refused(
    podman_calls: list[dict[str, Any]],
) -> None:
    with pytest.raises(SystemExit) as stopped:
        cli.main(["sandbox", "acme/widgets/42", "make", "test"])

    assert stopped.value.code == 2
    assert podman_calls == []


def test_a_session_loses_what_it_writes_to_the_clone(
    podman_calls: list[dict[str, Any]], issue_folder: Path
) -> None:
    cli.main(["sandbox", "acme/widgets/42"])

    arguments = podman_calls[0]["arguments"]
    repository = issue_folder / "repo"
    assert f"{repository}:{repository}:O" in arguments
    assert f"{repository}:{repository}:rw" not in arguments


@pytest.mark.parametrize("flag", ["--write", "--install"])
def test_write_and_install_keep_what_they_write_to_the_clone(
    flag: str, podman_calls: list[dict[str, Any]], issue_folder: Path
) -> None:
    cli.main(["sandbox", "acme/widgets/42", flag])

    arguments = podman_calls[0]["arguments"]
    repository = issue_folder / "repo"
    assert f"{repository}:{repository}:rw" in arguments
    assert f"{repository}:{repository}:O" not in arguments


def test_install_has_the_network_and_cache_of_an_install(
    podman_calls: list[dict[str, Any]], issue_folder: Path
) -> None:
    # An option may come before the issue as well as after it.
    cli.main(["sandbox", "--install", "acme/widgets/42", "--", "uv", "sync"])

    arguments = podman_calls[0]["arguments"]
    cache = issue_folder.parent / ".uv-cache"
    assert arguments[-3:] == [SANDBOX_IMAGE, "uv", "sync"]
    assert "--network=none" not in arguments
    assert podman._INSTALL_NETWORK in arguments
    assert f"{cache}:{cache}:rw" in arguments
    assert f"UV_CACHE_DIR={cache}" in arguments
    assert cache.is_dir()


def test_an_install_with_a_proxy_reaches_only_that_proxy(
    podman_calls: list[dict[str, Any]],
) -> None:
    proxy = "http://127.0.0.1:3128"
    configure(f'[sandbox]\ninstall_proxy = "{proxy}"\n')

    cli.main(["sandbox", "acme/widgets/42", "--install", "--", "uv", "sync"])

    (call,) = [call for call in podman_calls if call["arguments"][0] == "podman"]
    arguments = call["arguments"]
    assert (
        "--network=pasta:--no-map-gw,--map-guest-addr,none,"
        "--tcp-ports,127.0.0.1:3128,--udp-ports,none"
    ) in arguments
    assert podman._INSTALL_NETWORK not in arguments
    variables = podman_variables(arguments)
    assert variables["HTTP_PROXY"] == proxy
    assert variables["HTTPS_PROXY"] == proxy
    assert variables["ALL_PROXY"] == proxy
    assert variables["NO_PROXY"] == ""
    assert [call["arguments"][0] for call in podman_calls[:2]] == ["pasta", "pasta"]


def test_a_proxy_session_gets_neither_the_network_nor_the_proxy_variables(
    podman_calls: list[dict[str, Any]],
) -> None:
    configure('[sandbox]\ninstall_proxy = "http://127.0.0.1:3128"\n')

    cli.main(["sandbox", "acme/widgets/42"])

    (call,) = [call for call in podman_calls if call["arguments"][0] == "podman"]
    arguments = call["arguments"]
    assert "--network=none" in arguments
    assert not [
        name
        for name in podman_variables(arguments)
        if name.endswith(("_PROXY", "NO_PROXY"))
    ]


def test_an_install_without_a_proxy_never_asks_pasta(
    podman_calls: list[dict[str, Any]],
) -> None:
    cli.main(["sandbox", "acme/widgets/42", "--install", "--", "uv", "sync"])

    assert not [call for call in podman_calls if call["arguments"][0] == "pasta"]


def test_an_install_stops_instead_of_running_when_pasta_is_missing(
    podman_calls: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[sandbox]\ninstall_proxy = "http://127.0.0.1:3128"\n')

    def missing(arguments: list[str], **kwargs: object) -> object:
        if arguments[0] == "pasta":
            raise FileNotFoundError(arguments[0])
        podman_calls.append({"arguments": arguments})
        return subprocess.CompletedProcess(arguments, 0, "", "")

    monkeypatch.setattr(subprocess, "run", missing)

    with pytest.raises(SystemExit) as stopped:
        cli.main(["sandbox", "acme/widgets/42", "--install", "--", "uv", "sync"])

    assert stopped.value.code == 2
    assert "install passt" in capsys.readouterr().err
    assert not [call for call in podman_calls if call["arguments"][0] == "podman"]


def test_an_install_stops_when_pasta_cannot_keep_it_to_the_proxy(
    podman_calls: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[sandbox]\ninstall_proxy = "http://127.0.0.1:3128"\n')

    def older(arguments: list[str], **kwargs: object) -> object:
        if arguments[0] == "pasta":
            printed = (
                "usage: pasa [OPTION]...\n  --no-map-gw\n"
                if "--help" in arguments
                else PASTA_VERSION
            )
            return subprocess.CompletedProcess(arguments, 0, printed, "")
        podman_calls.append({"arguments": arguments})
        return subprocess.CompletedProcess(arguments, 0, "", "")

    monkeypatch.setattr(subprocess, "run", older)

    with pytest.raises(SystemExit) as stopped:
        cli.main(["sandbox", "acme/widgets/42", "--install", "--", "uv", "sync"])

    assert stopped.value.code == 2
    error = " ".join(capsys.readouterr().err.split())
    assert "[sandbox] install_proxy" in error
    assert "--tcp-ports, --udp-ports" in error
    assert "Install a newer passt" in error
    assert not [call for call in podman_calls if call["arguments"][0] == "podman"]


@pytest.mark.parametrize(
    ("stdin", "stdout", "flag"),
    [(True, True, "-it"), (False, True, "-i"), (True, False, "-i")],
)
def test_input_always_reaches_the_container_and_a_terminal_only_on_a_terminal(
    stdin: bool,
    stdout: bool,
    flag: str,
    podman_calls: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("sys.stdin.isatty", lambda: stdin, raising=False)
    monkeypatch.setattr("sys.stdout.isatty", lambda: stdout, raising=False)

    cli.main(["sandbox", "acme/widgets/42"])

    assert podman_calls[0]["arguments"][:3] == ["podman", "run", flag]


def test_the_issue_is_held_only_while_the_container_runs(
    podman_calls: list[dict[str, Any]], issue_folder: Path
) -> None:
    cli.main(["sandbox", "acme/widgets/42"])

    assert podman_calls[0]["locked"]
    assert not StoredPlan(issue_folder).held()


def test_the_lock_is_released_when_podman_is_missing(
    issue_folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def missing(arguments: list[str], **kwargs: object) -> object:
        raise FileNotFoundError(arguments[0])

    monkeypatch.setattr(subprocess, "run", missing)

    with pytest.raises(SystemExit) as stopped:
        cli.main(["sandbox", "acme/widgets/42"])

    assert stopped.value.code == 2
    assert "podman is required" in capsys.readouterr().err
    assert not StoredPlan(issue_folder).held()


def test_an_issue_wonka_works_on_is_refused(
    podman_calls: list[dict[str, Any]],
    issue_folder: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with StoredPlan(issue_folder).hold(), pytest.raises(SystemExit) as stopped:
        cli.main(["sandbox", "acme/widgets/42"])

    assert stopped.value.code == 2
    assert "is working on this issue" in capsys.readouterr().err
    assert podman_calls == []


@pytest.mark.parametrize("code", [0, 3])
def test_the_commands_exit_code_is_returned(
    code: int, issue_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda arguments, **kwargs: subprocess.CompletedProcess(arguments, code),
    )

    assert cli.main(["sandbox", "acme/widgets/42", "--", "false"]) == code


def test_podmans_own_failure_names_the_image(
    issue_folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda arguments, **kwargs: subprocess.CompletedProcess(arguments, 125),
    )

    with pytest.raises(SystemExit) as stopped:
        cli.main(["sandbox", "acme/widgets/42"])

    assert stopped.value.code == 2
    assert SANDBOX_IMAGE in capsys.readouterr().err


def test_a_container_stopped_at_its_limit_says_so(
    issue_folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    moments = iter([0.0, 3600.0])
    monkeypatch.setattr(podman.time, "monotonic", lambda: next(moments))
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda arguments, **kwargs: subprocess.CompletedProcess(arguments, 137),
    )

    with pytest.raises(SystemExit) as stopped:
        cli.main(["sandbox", "acme/widgets/42"])

    assert stopped.value.code == 2
    assert "stopped after 3600 seconds" in capsys.readouterr().err


def test_an_issue_without_a_clone_stops_and_says_so(
    capsys: pytest.CaptureFixture[str],
) -> None:
    sandbox()

    with pytest.raises(SystemExit) as stopped:
        cli.main(["sandbox", "acme/widgets/42"])

    assert stopped.value.code == 2
    assert "no clone of this issue" in capsys.readouterr().err


def test_without_an_image_python_opens_in_astrals_uv_image(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone = tmp_path / "workspace" / "acme" / "widgets" / "42" / "repo"
    clone.mkdir(parents=True)
    (clone / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    calls: list[list[str]] = []

    def run(arguments: list[str], **kwargs: object) -> object:
        calls.append(arguments)
        return subprocess.CompletedProcess(arguments, 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)

    assert cli.main(["sandbox", "acme/widgets/42"]) == 0

    (arguments,) = calls
    assert arguments[:2] == ["podman", "run"]
    assert arguments[-2:] == [PYTHON_IMAGE, "bash"]


def test_a_sandbox_needs_no_provider_key(
    podman_calls: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY")
    monkeypatch.setattr(cli, "load_dotenv", lambda *args: None)

    assert cli.main(["sandbox", "acme/widgets/42"]) == 0


def test_a_node_issue_opens_in_the_node_image_with_its_npm_cache(
    podman_calls: list[dict[str, Any]], issue_folder: Path
) -> None:
    clone = issue_folder / "repo"
    (clone / "uv.lock").unlink()
    (clone / "package.json").write_text('{"scripts": {"test": "jest"}}')
    (clone / "package-lock.json").write_text("{}")

    cli.main(["sandbox", "acme/widgets/42", "--install", "--", "npm", "ci"])

    # The faked git says node_modules is ignored; the container comes after it.
    (arguments,) = [
        call["arguments"] for call in podman_calls if call["arguments"][0] == "podman"
    ]
    cache = issue_folder.parent / ".npm-cache"
    assert arguments[-3:] == [NODE_IMAGE, "npm", "ci"]
    assert f"npm_config_cache={cache}" in arguments
    assert SANDBOX_IMAGE not in arguments


def test_folder_opens_the_container_of_that_folders_toolchain(
    podman_calls: list[dict[str, Any]], issue_folder: Path
) -> None:
    web = issue_folder / "repo" / "web"
    web.mkdir()
    (web / "package.json").write_text('{"scripts": {"test": "jest"}}')
    (web / "package-lock.json").write_text("{}")

    cli.main(["sandbox", "acme/widgets/42", "--folder", "web"])

    (call,) = [call for call in podman_calls if call["arguments"][0] == "podman"]
    arguments = call["arguments"]
    assert arguments[arguments.index("--workdir") + 1] == str(web)
    assert arguments[-2:] == [NODE_IMAGE, "bash"]


def test_a_folder_without_a_toolchain_is_refused(
    podman_calls: list[dict[str, Any]], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        cli.main(["sandbox", "acme/widgets/42", "--folder", "docs"])

    assert "No toolchain runs in `docs`" in capsys.readouterr().err
    assert not [call for call in podman_calls if call["arguments"][0] == "podman"]


def test_a_session_runs_under_the_configured_runtime(
    podman_calls: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.stdin.isatty", lambda: False, raising=False)
    configure('[sandbox]\nruntime = "runsc"\n')

    cli.main(["sandbox", "acme/widgets/42"])

    arguments = podman_calls[0]["arguments"]
    assert arguments[:4] == ["podman", "--runtime=runsc", "run", "-i"]
    assert "--cap-drop=all" in arguments
