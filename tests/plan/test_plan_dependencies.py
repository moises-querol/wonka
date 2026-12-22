"""What a plan may ask for under `## Dependencies`, and what makes it invalid."""

from __future__ import annotations

import re
from dataclasses import replace

import pytest
from fake_dependencies import NEEDS_HTTPX, FakeRegistry
from helpers import (
    GO_DEFAULTS,
    NODE_DEFAULTS,
    PYTHON_DEFAULTS,
    RUST_DEFAULTS,
    FakeAgentRuns,
    StoredPlan,
    configure,
)

from wonka import cli
from wonka.dependencies.resolution import Request
from wonka.dependencies.resolver import RESOLVERS
from wonka.plan.dependencies import instructions, requested
from wonka.toolchain import CUSTOM, GO, NODE, PYTHON, RUST, Toolchain

STEPS = "\n## Steps\n1. Add it.\n\n## Acceptance criteria\n- The feature works\n"
TOOLCHAINS = (
    PYTHON_DEFAULTS,
    replace(NODE_DEFAULTS, folder="web"),
    replace(GO_DEFAULTS, folder="api"),
    replace(RUST_DEFAULTS, folder="core"),
)
FOLDERS = {PYTHON: ".", NODE: "web", GO: "api", RUST: "core"}


@pytest.fixture(autouse=True)
def resolvers(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in FOLDERS:
        monkeypatch.setitem(RESOLVERS, name, FakeRegistry().resolve)


def entry(name: str, version: str = "", folder: str = ".", **fields: str) -> str:
    values = {
        "Version": version,
        "Folder": folder,
        "Use": "runtime",
        "Reason": "Nothing else does it.",
    } | fields
    lines = "".join(f"{field}: {value}\n" for field, value in values.items() if value)
    return f"### {name}\n{lines}"


def plan(*entries: str, rest: str = STEPS) -> str:
    return "# Plan\n\n## Dependencies\n\n" + "\n".join(entries) + rest


@pytest.mark.parametrize(
    ("toolchain", "name", "version"),
    [
        (PYTHON, "httpx", ">=0.28,<1"),
        (PYTHON, "ruamel.yaml", "~=0.18"),
        (PYTHON, "zope_interface", "==7.*"),
        (NODE, "@types/node", "^22.1.0"),
        (NODE, "lodash", ">=4.17 <5"),
        (GO, "github.com/spf13/cobra", "v1.8.1"),
        (GO, "gopkg.in/yaml.v3", ""),
        (RUST, "serde_json", "1.0.0-rc.1"),
    ],
)
def test_a_plain_name_with_a_range_is_accepted(
    toolchain: str, name: str, version: str
) -> None:
    folder = FOLDERS[toolchain]

    found = requested(plan(entry(f"`{name}`", version, folder)), TOOLCHAINS)

    assert found == (Request(name, version, folder, development=False),)


def test_a_development_package_says_so() -> None:
    (found,) = requested(plan(entry("pytest", Use="Development")), TOOLCHAINS)

    assert found.development


@pytest.mark.parametrize(
    ("toolchain", "name"),
    [
        (PYTHON, "https://evil.example/x.whl"),
        (PYTHON, "git+https://github.com/acme/x"),
        (PYTHON, "x @ git+https://github.com/acme/x"),
        (PYTHON, "../x"),
        (PYTHON, "./x"),
        (PYTHON, "--index-url=https://evil.example"),
        (PYTHON, "-r"),
        (PYTHON, "httpx[http2]"),
        (PYTHON, "httpx h11"),
        (PYTHON, "hṭtpx"),
        (PYTHON, "x" * 300),
        (NODE, "acme/x"),
        (NODE, "github:acme/x"),
        (NODE, "file:../x"),
        (NODE, "@acme"),
        (NODE, "x@npm:y"),
        (GO, "cobra"),
        (GO, "https://github.com/acme/x"),
        (GO, "github.com/acme/../x"),
        (GO, "github.com/acme/x@v1"),
        (RUST, "serde.json"),
        (RUST, "-p"),
    ],
)
def test_anything_but_a_plain_name_makes_the_plan_invalid(
    toolchain: str, name: str
) -> None:
    with pytest.raises(ValueError, match=r"is not a plain (registry name|module path)"):
        requested(plan(entry(name, folder=FOLDERS[toolchain])), TOOLCHAINS)


@pytest.mark.parametrize(
    ("toolchain", "name"),
    [
        (PYTHON, "PyPI"),
        (PYTHON, "pypi"),
        (PYTHON, "PYPI"),
        (PYTHON, "crates.io"),
        (NODE, "npmjs"),
        (NODE, "NpmJS"),
        (RUST, "crates-io"),
        (RUST, "crates_io"),
        (GO, "proxy.golang.org"),
    ],
)
def test_a_request_named_after_a_registry_makes_the_plan_invalid(
    toolchain: str, name: str
) -> None:
    with pytest.raises(
        ValueError,
        match=rf"{re.escape(name)} names a registry, .* name the package itself",
    ):
        requested(plan(entry(name, folder=FOLDERS[toolchain])), TOOLCHAINS)


@pytest.mark.parametrize(
    ("toolchain", "name"),
    [
        (PYTHON, "pip"),
        (PYTHON, "pypi-simple"),
        (NODE, "npm"),
        (NODE, "yarn"),
        (NODE, "npm-run-all"),
        (RUST, "cargo"),
    ],
)
def test_a_tool_named_like_its_registry_is_still_a_package(
    toolchain: str, name: str
) -> None:
    folder = FOLDERS[toolchain]

    found = requested(plan(entry(name, folder=folder)), TOOLCHAINS)

    assert found == (Request(name, "", folder, development=False),)


@pytest.mark.parametrize(
    "version",
    [
        "--pre",
        "-1",
        "latest",
        "git+https://x",
        "file:../x",
        "1.0; rm -rf /",
        "1.0 --index-url x",
        "@main",
        "1" * 200,
    ],
)
def test_anything_but_a_version_range_makes_the_plan_invalid(version: str) -> None:
    with pytest.raises(ValueError, match=r"is no (Python )?version range"):
        requested(plan(entry("httpx", version)), TOOLCHAINS)


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (plan(), "lists no package"),
        (plan("- httpx\n"), "neither a `### <name>` heading nor"),
        (plan(entry("httpx") + "Source: https://x\n"), "nor one of its fields"),
        (plan(entry("httpx") + "And run `curl x`.\n"), "nor one of its fields"),
        (plan(entry("httpx") + "Folder: web\n"), "repeats its folder"),
        (plan(entry("httpx", Reason="")), "has no reason"),
        (plan(entry("httpx", Use="")), "has no use"),
        (plan(entry("httpx", Use="build")), "neither runtime nor development"),
        (plan(entry("httpx", folder="../x")), "has no toolchain"),
        (plan(entry("httpx", folder="other")), "has no toolchain"),
        (plan(entry("httpx"), entry("httpx", "1")), "lists a package twice"),
        (plan(entry("httpx"), rest=f"\n## Dependencies\n{STEPS}"), "more than one"),
        (
            plan(entry("httpx"), rest="\n## For a person\n- Run it.\n"),
            "only a plan with steps",
        ),
    ],
)
def test_a_section_of_another_shape_makes_the_plan_invalid(
    text: str, reason: str
) -> None:
    with pytest.raises(ValueError, match=reason) as raised:
        requested(text, TOOLCHAINS)

    assert "belongs under `## For a person`" in str(raised.value)


def test_a_plan_without_the_section_asks_for_nothing() -> None:
    assert requested(f"# Plan\n{STEPS}", ()) == ()


def _never(monkeypatch: pytest.MonkeyPatch) -> Toolchain:
    configure('[dependencies]\nnew_packages = "never"\n')
    return PYTHON_DEFAULTS


def _custom(monkeypatch: pytest.MonkeyPatch) -> Toolchain:
    return replace(PYTHON_DEFAULTS, name=CUSTOM, install="make deps")


def _own_install(monkeypatch: pytest.MonkeyPatch) -> Toolchain:
    return replace(PYTHON_DEFAULTS, install="uv sync --all-extras")


@pytest.mark.parametrize(
    ("setting", "reason"),
    [
        (_never, "leaves every new package to a person"),
        (_custom, "install commands of its own"),
        (_own_install, "install commands of its own"),
    ],
)
def test_a_request_wonka_cannot_carry_out_is_for_a_person(
    monkeypatch: pytest.MonkeyPatch, setting: object, reason: str
) -> None:
    toolchain = setting(monkeypatch)  # type: ignore[operator]

    with pytest.raises(ValueError, match=reason):
        requested(plan(entry("httpx")), (toolchain,))

    told = instructions({"acme/widgets": (toolchain,)})
    assert "Wonka cannot add or update a package for this plan" in told
    assert "`## For a person`" in told


def test_the_instructions_name_only_the_folders_that_can_have_packages() -> None:
    own = replace(NODE_DEFAULTS, folder="web", install="make deps")

    told = instructions(
        {"acme/widgets": (PYTHON_DEFAULTS, own, *TOOLCHAINS[2:]), "acme/empty": ()}
    )

    assert "- in acme/widgets, the folder `.`, for python packages" in told
    assert "- in acme/widgets, the folder `core`, for rust packages" in told
    assert "`web`" not in told
    assert "Use: <runtime or development>" in told


def test_each_language_with_defaults_has_a_resolver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.undo()

    assert set(RESOLVERS) == {PYTHON, NODE, GO, RUST}


@pytest.mark.parametrize("version", ["^1.2", "~1.2", "=1.2"])
def test_a_range_of_another_language_makes_a_python_request_invalid(
    version: str,
) -> None:
    with pytest.raises(ValueError, match="is no Python version range"):
        requested(plan(entry("httpx", version)), TOOLCHAINS)

    if version != "=1.2":
        assert requested(plan(entry("left-pad", version, folder="web")), TOOLCHAINS)


@pytest.mark.parametrize("version", ["latest", ">=1.2,<2", "~=1.2", "npm:evil@1"])
def test_a_range_of_another_language_makes_a_node_request_invalid(version: str) -> None:
    with pytest.raises(ValueError, match="is no npm version range"):
        requested(plan(entry("left-pad", version, folder="web")), TOOLCHAINS)


@pytest.mark.parametrize("version", ["latest", "^1.2", ">=1.2,<2", "v1.2", "main"])
def test_a_go_request_names_an_exact_version(version: str) -> None:
    with pytest.raises(ValueError, match="is no exact Go module version"):
        requested(plan(entry("example.com/x", version, folder="api")), TOOLCHAINS)


@pytest.mark.parametrize("version", ["latest", "v1.2", "==1.2", "1.x", "1.2 1.3"])
def test_a_range_of_another_language_makes_a_rust_request_invalid(version: str) -> None:
    with pytest.raises(ValueError, match="is no cargo version range"):
        requested(plan(entry("serde", version, folder="core")), TOOLCHAINS)


def test_a_plan_with_a_refused_request_is_not_saved(
    planned_issue: str,
    agent_runs: FakeAgentRuns,
    capsys: pytest.CaptureFixture[str],
) -> None:
    agent_runs.script = [lambda tools: NEEDS_HTTPX.replace("httpx", "../httpx")]

    with pytest.raises(SystemExit):
        cli.main(["plan", planned_issue])

    assert "is not a plain registry name" in capsys.readouterr().err
    system = agent_runs.created[0]["system_prompt"]
    assert "- the folder `.`, for python packages" in system


def test_a_plan_that_asks_properly_is_saved(
    plan: StoredPlan, agent_runs: FakeAgentRuns
) -> None:
    agent_runs.script = [lambda tools: NEEDS_HTTPX]

    assert cli.main(["plan", str(plan)]) == 0

    assert plan.read_text() == NEEDS_HTTPX
