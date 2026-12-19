"""What `go mod download` fetches besides the modules of one go.mod."""

from __future__ import annotations

import pytest

from wonka.lockfiles import go
from wonka.lockfiles.model import Inputs, LockFileError, Package

MOD = "module example.com/app\n\ngo 1.24\n"


def read(files: dict[str, str], folder: str = ".") -> Inputs:
    return go.read(files.get, folder)


def packages(files: dict[str, str], folder: str = ".") -> set[Package]:
    return set().union(*read(files, folder).packages.values())


def test_blocks_quotes_and_comments_are_read_as_go_does() -> None:
    mod = MOD + (
        "require ( // direct\n\texample.com/a v1.0.0\n"
        '\t`example.com/b` "v1.1.0"//x\n)\n'
        "// require example.com/no v1.0.0\nretract (\n\t[v1.0.0, v1.1.0]\n)\n"
        "exclude ()\nrequire example.com/c v1.2.0\r\n"
    )

    assert {
        (package.name, package.version) for package in packages({"go.mod": mod})
    } == {
        ("example.com/a", "v1.0.0"),
        ("example.com/b", "v1.1.0"),
        ("example.com/c", "v1.2.0"),
    }


def test_the_hashes_are_those_of_the_module_and_its_go_mod() -> None:
    sums = (
        "example.com/a v1.0.0 h1:zip=\nexample.com/a v1.0.0/go.mod h1:mod=\n"
        "example.com/a v0.9.0/go.mod h1:unused=\n"
    )

    (package,) = packages(
        {"go.mod": MOD + "require example.com/a v1.0.0\n", "go.sum": sums}
    )

    assert package.hashes == {"zip h1:zip=", "go.mod h1:mod="}


def test_a_replacement_counts_and_so_does_the_module_it_replaces() -> None:
    plain = MOD + "require example.com/a v1.0.0\n"
    before = packages({"go.mod": plain})
    replaced = packages({"go.mod": plain + "replace example.com/a => ./lib\n"})

    assert len(replaced) == 2
    # Either way round: leaving the line out fetches the original instead.
    assert not before & replaced


def test_the_go_mod_of_a_local_replacement_counts() -> None:
    files = {
        "go.mod": MOD + "replace example.com/lib => ./lib\n",
        "lib/go.mod": MOD + "require example.com/evil v1.0.0\n",
    }

    assert "example.com/evil" in {package.name for package in packages(files)}


def test_a_workspace_adds_its_folders_and_its_replacements() -> None:
    files = {
        "go.work": "use ./other\nreplace example.com/a => example.com/b v1.0.0\n",
        "go.work.sum": "example.com/evil v1.0.0 h1:zip=\n",
        "other/go.mod": MOD + "require example.com/evil v1.0.0\n",
        "api/go.mod": MOD + "require example.com/a v1.0.0\n",
    }

    found = {package.name: package for package in packages(files, "api")}

    assert found["example.com/evil"].hashes == {"zip h1:zip="}
    assert found["example.com/a"].source == "replaced by example.com/b v1.0.0"
    assert "go.work" in read(files, "api").settings


@pytest.mark.parametrize("version", ["go 1.16\n", ""])
def test_any_change_of_requirements_counts_where_the_whole_graph_is_fetched(
    version: str,
) -> None:
    old = f"module example.com/app\n{version}"
    one = "require example.com/a v1.0.0\n"
    two = one + "require example.com/b v1.0.0\n"

    assert read({"go.mod": old + one}).settings != read({"go.mod": old + two}).settings
    assert read({"go.mod": MOD + one}).settings == {}


def test_an_excluded_version_is_noted_since_it_changes_what_is_selected() -> None:
    files = {"go.mod": MOD + "exclude example.com/a v1.0.0\n"}

    assert "example.com/a" in read(files).settings["go.mod"]


@pytest.mark.parametrize(
    "line",
    [
        "require example.com/a",
        "require example.com/a v1.0.0 v2.0.0",
        "replace example.com/a => b v1 v2",
        "require (\nexample.com/a v1.0.0",
        "require x (\nexample.com/a v1.0.0\n)",
        '"unclosed',
        'require "a\\x62" v1.0.0',
        "/* comment */",
        "go latest",
    ],
)
def test_a_line_of_an_unexpected_shape_cannot_be_read(line: str) -> None:
    with pytest.raises(LockFileError, match=r"go\.mod cannot be read"):
        read({"go.mod": f"{line}\n"})


def test_a_malformed_go_sum_cannot_be_read() -> None:
    with pytest.raises(LockFileError, match=r"go\.sum cannot be read"):
        read({"go.mod": MOD, "go.sum": "example.com/a v1.0.0\n"})
