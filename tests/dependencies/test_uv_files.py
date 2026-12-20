"""What uv is told so that it builds nothing leaves no trace in the files."""

from __future__ import annotations

import pytest

from wonka.dependencies.uv_files import (
    PLACEHOLDER,
    Metadata,
    check_restored,
    fix_version,
    forget_metadata,
    locked_metadata,
    tell_metadata,
    untold_names,
)
from wonka.lockfiles.model import parse_toml

FIXED = f'version = "{PLACEHOLDER}"'
REGISTRY = 'source = { registry = "https://pypi.org/simple" }\n'
LOCK = f"""\
version = 1

[[package]]
name = "old"
version = "2"
{REGISTRY}sdist = {{ url = "https://files.example/old.tar.gz" }}
dependencies = [
    {{ name = "a" }},
    {{ name = "b", extra = ["x", "y"], marker = "sys_platform == 'win32'" }},
    {{ name = "c", version = "1" }},
    {{ name = "d" }},
]

[package.optional-dependencies]
more = [
    {{ name = "a", marker = "python_version < '3.13' or os_name == 'nt'" }},
]

[[package]]
name = "a"
version = "1.5"
{REGISTRY}wheels = [{{ url = "https://files.example/a.whl" }}]

[[package]]
name = "b"
version = "3"
{REGISTRY}wheels = [{{ url = "https://files.example/b.whl" }}]

[[package]]
name = "c"
version = "1"
{REGISTRY}wheels = [{{ url = "https://files.example/c.whl" }}]

[[package]]
name = "c"
version = "2"
{REGISTRY}wheels = [{{ url = "https://files.example/c2.whl" }}]

[[package]]
name = "d"
version = "1"
source = {{ git = "https://example.com/d" }}
"""


@pytest.mark.parametrize(
    ("dynamic", "fixed"),
    [
        ('dynamic = ["version"]', FIXED),
        ("  dynamic=['version',]", FIXED),
        ('dynamic = [\n  "readme", # a ] b\n  "version",\n]', None),
        ('dynamic = ["version", "dependencies"]', None),
    ],
)
def test_a_computed_version_is_replaced_and_put_back(
    dynamic: str, fixed: str | None
) -> None:
    text = f'# dynamic\n[project]\nname = "x"\n{dynamic} # why\n\n[tool.x]\na = 1\n'

    edit = fix_version("pyproject.toml", text)

    assert edit is not None
    changed = text.replace(edit.old, edit.new)
    project = parse_toml(changed)["project"]
    assert project["version"] == PLACEHOLDER
    assert "version" not in project.get("dynamic", [])
    assert (edit.new == fixed) is (fixed is not None)
    assert edit.undo(changed + "# more\n") == text + "# more\n"


@pytest.mark.parametrize(
    "text",
    [
        '[project]\nname = "x"\nversion = "1"\n',
        '[project]\nname = "x"\ndynamic = ["dependencies"]\n',
        'project = { name = "x", dynamic = ["version"] }\n',
        '[project]\nname = "x"\n[tool.x]\ndynamic = ["version"]\n',
        "[tool.x]\n",
    ],
)
def test_any_other_project_is_left_alone(text: str) -> None:
    assert fix_version("pyproject.toml", text) is None


def test_a_fixed_version_that_cannot_be_put_back_is_an_error() -> None:
    edit = fix_version("pyproject.toml", '[project]\ndynamic = ["version"]\n')
    assert edit is not None

    with pytest.raises(ValueError, match=r"changed a part of pyproject\.toml"):
        edit.undo("[project]\n")
    with pytest.raises(ValueError, match=r"uv\.lock still holds the version"):
        check_restored("uv.lock", f"x = 1\n{FIXED} # moved\n")


def test_a_locked_package_without_a_wheel_needs_the_locked_versions() -> None:
    assert locked_metadata(parse_toml(LOCK)) == [
        Metadata(
            "old",
            "2",
            (
                "a==1.5",
                "b[x,y]==3 ; (sys_platform == 'win32')",
                "c==1",
                "d",
                "a==1.5 ; (python_version < '3.13' or os_name == 'nt') "
                "and extra == 'more'",
            ),
            ("more",),
        )
    ]


def test_what_uv_is_told_covers_every_version_and_is_undone() -> None:
    known = [Metadata("old", "2", ('a ; extra == "é"',), ("more",), ">=3.8")]
    text = '[project]\nname = "x"\n'

    edit = tell_metadata(
        "pyproject.toml", text, "tool.uv.dependency-metadata", known, {"old"}
    )

    told = parse_toml(text + edit.new)["tool"]["uv"]["dependency-metadata"]
    assert told == [
        {
            "name": "old",
            "version": "2",
            "requires-dist": ['a ; extra == "é"'],
            "requires-python": ">=3.8",
            "provides-extra": ["more"],
        },
        {"name": "old", "requires-dist": []},
    ]
    assert edit.undo(text + edit.new) == text


def test_settings_that_cannot_be_extended_are_an_error() -> None:
    text = "[tool.uv]\ndependency-metadata = []\n"

    with pytest.raises(ValueError, match=r"pyproject\.toml sets dependency-metadata"):
        tell_metadata("pyproject.toml", text, "tool.uv.dependency-metadata", [], {"x"})


@pytest.mark.parametrize("own", ["", 'constraints = [{ name = "a" }]\n'])
def test_the_lock_file_forgets_only_what_wonka_told_uv(own: str) -> None:
    def entry(name: str) -> str:
        return (
            f'[[manifest.dependency-metadata]]\nname = "{name}"\n'
            'requires-dist = [\n    { name = "a" },\n]\n\n'
        )

    head, tail = "version = 1\n\n", '[[package]]\nname = "a"\n'
    header = f"[manifest]\n{own}\n"

    told = head + header + entry("old") + entry("old") + tail
    assert forget_metadata(told, {"old"}) == head + (header if own else "") + tail
    mixed = head + header + entry("mine") + entry("old") + tail
    assert forget_metadata(mixed, {"old"}) == head + header + entry("mine") + tail


def test_uv_is_told_nothing_of_packages_from_elsewhere() -> None:
    manifest = parse_toml("[tool.uv.sources]\nMy_Lib = { workspace = true }\n")

    names = untold_names(parse_toml(LOCK), [manifest], [{"name": "Mine"}])

    assert names == {"d", "my-lib", "mine"}
