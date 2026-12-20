"""Go chooses the modules, running none, and its public services vouch for them."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from subprocess import CompletedProcess
from typing import Any

import pytest
from fake_go import COMMITTED, FakeGo, FakeGoServices, Module
from helpers import configure

from wonka import environment
from wonka.config import DependencySettings
from wonka.dependencies import goproxy
from wonka.dependencies.checks import Resolved, check_packages
from wonka.dependencies.golang import specifier
from wonka.dependencies.resolution import Request
from wonka.dependencies.resolver import Outcome, resolve
from wonka.toolchain import GO_DEFAULTS

OLD = Module("example.com/old", "v1.0.0")
COBRA = Module("example.com/cobra", "v1.8.1")
PFLAG = Module("example.com/pflag", "v1.0.5")
DEEP = Module("example.com/deep", "v0.3.0")
MOD = "module example.com/app\n\ngo 1.22.0\n\nrequire example.com/old v1.0.0\n"
BASE = {"go.mod": MOD, "go.sum": OLD.sums}


@pytest.fixture
def go_runs(monkeypatch: pytest.MonkeyPatch) -> FakeGo:
    fake = FakeGo()
    monkeypatch.setattr(environment.sandbox, "install", fake)
    return fake


@pytest.fixture
def services(monkeypatch: pytest.MonkeyPatch) -> FakeGoServices:
    fake = FakeGoServices()
    for module in (COBRA, PFLAG, DEEP):
        fake.publish(module)
    monkeypatch.setattr(goproxy, "releases", fake.releases)
    monkeypatch.setattr(goproxy, "newest", fake.newest)
    return fake


def add(
    tmp_path: Path,
    *requests: Request,
    base: dict[str, str] = BASE,
    folder: str = ".",
) -> Outcome:
    wanted = requests or (ask(COBRA, folder=folder),)
    toolchain = replace(GO_DEFAULTS, folder=folder)
    return resolve(base.get, (toolchain,), wanted, tmp_path)


def ask(module: Module, version: str | None = None, folder: str = ".") -> Request:
    chosen = module.version if version is None else version
    return Request(module.name, chosen, folder, development=False)


def only(outcome: Outcome) -> Resolved:
    (facts,) = outcome.facts.values()
    return facts


def failed(resolved: Resolved) -> list[str]:
    settings = DependencySettings()
    (checked,) = check_packages(
        [resolved], settings, [], None, frozenset(), datetime.now(UTC)
    )
    return [failure.name for failure in checked.failures]


@pytest.mark.usefixtures("services")
def test_go_adds_the_modules_through_the_public_services_alone(
    tmp_path: Path, go_runs: FakeGo
) -> None:
    go_runs.gains = [PFLAG]

    outcome = add(tmp_path)

    assert go_runs.commands == [
        ["go", "get", "-d", "example.com/cobra@v1.8.1"],
        ["go", "mod", "download", "all"],
        [
            *("go", "list", "-mod=readonly", "-e", "-deps", "-f"),
            "{{with .Module}}{{.Path}} {{.Version}}{{end}}",
            "example.com/cobra/...",
        ],
    ]
    variables = go_runs.variables
    assert variables.pop("GOPATH")
    assert variables == {
        "GO111MODULE": "on",
        "GOENV": "off",
        "GOFLAGS": "-mod=mod",
        "GOPROXY": "https://proxy.golang.org",
        "GOSUMDB": "sum.golang.org",
        "GONOPROXY": "none",
        "GONOSUMDB": "none",
        "GOINSECURE": "none",
        "GOVCS": "*:off",
        "GOTOOLCHAIN": "local",
    }
    assert go_runs.seen == BASE
    # Only what nobody asked for stays marked.
    assert outcome.files == {
        "go.mod": f"{MOD}require example.com/cobra v1.8.1\n"
        "require example.com/pflag v1.0.5 // indirect\n",
        "go.sum": f"{OLD.sums}{COBRA.sums}{PFLAG.sums}",
    }
    assert [(item.package.name, failed(item)) for item in outcome.facts.values()] == [
        (COBRA.name, []),
        (PFLAG.name, []),
    ]
    assert not (tmp_path / "resolving").exists()


@pytest.mark.usefixtures("services")
def test_what_any_package_of_a_module_needs_is_added_too(
    tmp_path: Path, go_runs: FakeGo
) -> None:
    go_runs.needs = [DEEP]

    outcome = add(tmp_path)

    assert [command[1] for command in go_runs.commands] == ["get", "mod", "list"] * 2
    assert go_runs.commands[3] == ["go", "get", "-d", "example.com/deep@v0.3.0"]
    assert "example.com/deep v0.3.0 // indirect" in outcome.files["go.mod"]
    assert {package.name for package in outcome.facts} == {COBRA.name, DEEP.name}


@pytest.mark.usefixtures("services")
def test_output_of_go_list_that_lacks_a_part_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, go_runs: FakeGo
) -> None:
    go_runs.needs = [Module("[12 bytes of output", "were left out here.]")]

    with pytest.raises(ValueError, match="`go list` printed cannot be read"):
        add(tmp_path)


@pytest.mark.parametrize("line", ["go 1.23.0", "go 1.22.0\n\ntoolchain go1.23.4"])
@pytest.mark.usefixtures("services")
def test_a_module_that_needs_another_go_is_refused(
    tmp_path: Path, go_runs: FakeGo, line: str
) -> None:
    go_runs.edit = lambda text: text.replace("go 1.22.0", line)

    with pytest.raises(ValueError, match=r"need go1\.23\.\d, which go\.mod does not"):
        add(tmp_path)


def test_a_module_the_sandbox_go_is_too_old_for_is_refused(
    tmp_path: Path, go_runs: FakeGo
) -> None:
    go_runs.failure = (
        "go: example.com/cobra@v1.8.1 requires go >= 1.25.0 "
        "(running go 1.22.9; GOTOOLCHAIN=local)\n"
    )

    with pytest.raises(ValueError, match=r"cobra@v1\.8\.1`.* asks for Go 1\.25\.0, "):
        add(tmp_path)


def test_a_module_the_proxy_or_database_refuses_is_named(
    tmp_path: Path, go_runs: FakeGo
) -> None:
    go_runs.failure = (
        "go: example.com/pflag@v1.0.5: reading https://proxy.golang.org/example.com/"
        "pflag/@v/v1.0.5.info: 404 Not Found\n"
    )

    with pytest.raises(ValueError, match=r"Wonka takes only .*example\.com/pflag@v1"):
        add(tmp_path)


@pytest.mark.parametrize(
    "edit",
    [
        lambda text: f"{text}replace example.com/old => example.com/new v1.0.0\n",
        lambda text: f"{text}exclude example.com/old v1.1.0\n",
    ],
)
@pytest.mark.usefixtures("services")
def test_a_new_replace_or_exclude_line_is_refused(
    tmp_path: Path, go_runs: FakeGo, edit: Callable[[str], str]
) -> None:
    go_runs.edit = edit

    with pytest.raises(ValueError, match="changed the replace or exclude lines"):
        add(tmp_path)


@pytest.mark.usefixtures("services")
def test_a_module_the_base_replaces_fails_its_checks(
    tmp_path: Path, go_runs: FakeGo
) -> None:
    replaced = f"{MOD}replace example.com/cobra => ./fork\n"
    base = {
        "app/go.mod": replaced,
        "app/fork/go.mod": f"module {COBRA.name}\n\ngo 1.22\n",
    }

    outcome = add(tmp_path, base=base, folder="app")

    assert set(go_runs.seen) == {"app/go.mod", "app/fork/go.mod"}
    facts = next(iter(outcome.facts.values()))
    assert failed(facts) == ["bad_date", "other_source", "no_hash"]


def test_no_version_means_the_newest_old_enough(
    tmp_path: Path, go_runs: FakeGo, services: FakeGoServices
) -> None:
    services.publish(Module(COBRA.name, "v1.9.0"), datetime.now(UTC))

    outcome = add(tmp_path, ask(COBRA, ""))

    assert only(outcome).package.version == "v1.8.1"


def test_no_version_never_lowers_one_that_is_there(
    tmp_path: Path, go_runs: FakeGo, services: FakeGoServices
) -> None:
    base = {"go.mod": f"{MOD}require example.com/cobra v1.9.0 // indirect\n"}

    add(tmp_path, ask(COBRA, ""), base=base)

    assert go_runs.commands[0][-1] == "example.com/cobra@v1.9.0"


def test_no_version_of_an_unknown_module_is_an_error(
    tmp_path: Path, go_runs: FakeGo, services: FakeGoServices
) -> None:
    with pytest.raises(ValueError, match=r"No version of example\.com/none could be"):
        add(tmp_path, ask(Module("example.com/none", "")))

    assert go_runs.commands == []


@pytest.mark.usefixtures("services")
def test_a_package_inside_a_module_is_refused(tmp_path: Path, go_runs: FakeGo) -> None:
    go_runs.edit = lambda text: text.replace("cobra ", "whole ")
    go_runs.needs = [Module("example.com/whole", "v1.8.1")]

    with pytest.raises(ValueError, match=r"example\.com/cobra is no module's own path"):
        add(tmp_path)


@pytest.mark.usefixtures("services")
def test_another_version_than_the_plans_is_refused(
    tmp_path: Path, go_runs: FakeGo
) -> None:
    go_runs.edit = lambda text: text.replace("cobra v1.8.1", "cobra v1.9.0")

    with pytest.raises(ValueError, match=r"Go chose v1\.9\.0 of example\.com/cobra"):
        add(tmp_path)


def test_hashes_that_differ_from_the_checksum_database_fail(
    tmp_path: Path, go_runs: FakeGo, services: FakeGoServices
) -> None:
    path = "sum.golang.org/lookup/example.com/cobra@v1.8.1"
    services.answers[path] = f"5\n{COBRA.sums.replace('zip=', 'other=')}"

    facts = only(add(tmp_path))

    assert facts.hash_verified is False
    assert failed(facts) == ["no_hash"]


def test_a_module_without_the_hash_of_its_files_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    go_runs: FakeGo,
    services: FakeGoServices,
) -> None:
    sums = OLD.sums.splitlines(keepends=True)[1]
    base = {"go.mod": MOD.replace("v1.0.0", "v0.9.0"), "go.sum": OLD.sums}
    services.publish(OLD)

    def without(*arguments: Any) -> CompletedProcess[str]:
        result = go_runs(*arguments)
        lock = tmp_path / "resolving/go.sum"
        if lock.exists():
            lock.write_text(lock.read_text("utf-8").replace(OLD.sums, sums), "utf-8")
        return result

    monkeypatch.setattr(environment.sandbox, "install", without)
    facts = only(add(tmp_path, ask(OLD), base=base))

    assert failed(facts) == ["no_hash"]


def test_services_that_do_not_answer_leave_the_facts_unknown(
    tmp_path: Path, go_runs: FakeGo, services: FakeGoServices
) -> None:
    services.answers["sum.golang.org/lookup/example.com/cobra@v1.8.1"] = 403

    facts = only(add(tmp_path))

    assert facts.hash_verified is None
    assert failed(facts) == ["bad_date", "no_hash"]


def test_a_module_logged_lately_is_too_new_whatever_its_commit_says(
    tmp_path: Path, go_runs: FakeGo, services: FakeGoServices
) -> None:
    lately = datetime.now(UTC) - timedelta(days=2)
    services.publish(COBRA, COMMITTED, services.number(lately))

    assert failed(only(add(tmp_path))) == ["too_new"]


def test_a_retracted_version_fails(
    tmp_path: Path, go_runs: FakeGo, services: FakeGoServices
) -> None:
    services.publish(Module(COBRA.name, "v1.8.2"), mod="\nretract v1.8.1\n")

    assert failed(only(add(tmp_path))) == ["withdrawn"]


def test_the_operators_age_decides(
    tmp_path: Path, go_runs: FakeGo, services: FakeGoServices
) -> None:
    configure("[dependencies]\nmin_age_days = 0\n")
    services.publish(Module(COBRA.name, "v1.9.0"), datetime.now(UTC))

    assert only(add(tmp_path, ask(COBRA, ""))).package.version == "v1.9.0"
    assert not any("index.golang.org" in path for path in services.paths)


@pytest.mark.parametrize(
    ("files", "reason"),
    [
        ({"go.work": "go 1.22\nuse ./app\n"}, "to the workspace of go.work"),
        ({"app/vendor/modules.txt": ""}, "copies that app/vendor/modules.txt lists"),
        ({"app/go.mod": "module x\n\ngo 1.16\n"}, "needs a `go` line of 1.17 or"),
        ({"app/go.mod": "module x\n"}, "needs a `go` line of 1.17 or"),
        ({"app/go.mod": f"{MOD}replace a.b/c => ../../x\n"}, "outside the repository"),
        ({"app/go.mod": "require (\n"}, "app/go.mod cannot be read"),
    ],
)
def test_a_project_wonka_does_not_change_is_refused_before_go_runs(
    tmp_path: Path, go_runs: FakeGo, files: dict[str, str], reason: str
) -> None:
    with pytest.raises(ValueError, match=reason):
        add(tmp_path, base={"app/go.mod": MOD, **files}, folder="app")

    assert go_runs.commands == []


@pytest.mark.parametrize(
    ("name", "version", "fits"),
    [
        ("example.com/x/v2", "v2.1.0", True),
        ("example.com/x", "v2.1.0+incompatible", True),
        ("gopkg.in/yaml.v3", "v3.0.1", True),
        ("gopkg.in/x.v1", "v0.2.0", True),
        ("example.com/x", "v0.0.0-20200101100000-abcdefabcdef", True),
        ("example.com/x", "v2.1.0", False),
        ("example.com/x/v2", "v1.0.0", False),
        ("example.com/x/v2", "v3.0.0", False),
        ("gopkg.in/yaml.v3", "v2.0.0", False),
    ],
)
def test_the_path_must_fit_the_major_version(
    tmp_path: Path,
    go_runs: FakeGo,
    services: FakeGoServices,
    name: str,
    version: str,
    fits: bool,
) -> None:
    module = Module(name, version)
    services.publish(module)

    if fits:
        assert failed(only(add(tmp_path, ask(module)))) == []
    else:
        with pytest.raises(ValueError, match="does not fit"):
            add(tmp_path, ask(module))
        assert go_runs.commands == []


@pytest.mark.parametrize(
    "version",
    [
        "latest",
        "upgrade",
        "none",
        "main",
        "abcdef123456",
        "v1",
        "v1.2",
        "1.2.3",
        "v01.2.3",
        ">=v1.2.3",
        "^v1.2.3",
        "v1.2.3 v1.2.4",
        "v1.2.3+meta",
        "v1.2.3@x",
    ],
)
def test_anything_but_an_exact_version_is_refused(version: str) -> None:
    with pytest.raises(ValueError, match="is no exact Go module version"):
        specifier(version)
