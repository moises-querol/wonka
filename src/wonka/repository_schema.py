"""The JSON Schema of a repository's `.wonka.yaml`, version 1.

It is written from the definitions the validator in `wonka.repository_config`
uses, and published with the documentation site under `URL`, so an editor
can check the file. `python -m wonka.repository_schema` prints it; the copy
under `docs/` is kept equal to it by a test.
"""

from __future__ import annotations

import json
from collections.abc import Mapping

from wonka.config import ROLES
from wonka.config_file import shipped_toolchains
from wonka.repository_config import IMAGE, KEYS, ROLE, VERSION, Key

URL = f"https://moises-querol.github.io/wonka/schema/wonka.v{VERSION}.json"
# Where the documentation site publishes the schema, under `docs/`.
PUBLISHED = f"schema/wonka.v{VERSION}.json"
JsonSchema = dict[str, object]


def json_schema() -> JsonSchema:
    """Return the schema of version 1 of the file."""
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": URL,
        "title": "Wonka repository settings",
        "description": (
            "How Wonka works on this repository, read from .wonka.yaml at the "
            "root of its default branch. Keys the operator alone sets are not "
            "allowed."
        ),
        "type": "object",
        "required": ["version"],
        "additionalProperties": False,
        "properties": {
            "version": {"const": VERSION, "description": "The file's format."},
            **{name: _section(keys) for name, keys in KEYS.items()},
            "roles": _object(
                {role: _key(ROLE) for role in ROLES},
                "The profile each role runs, among the operator's profiles.",
            ),
            "toolchains": _object(
                {
                    name: _object({"image": _key(IMAGE)}, f"The {name} toolchain.")
                    for name in shipped_toolchains()
                },
                "The image each toolchain runs in.",
            ),
        },
    }


def text() -> str:
    """Return the schema as the published file holds it."""
    return json.dumps(json_schema(), indent=2) + "\n"


def _section(keys: Mapping[str, Key]) -> JsonSchema:
    return _object({name: _key(key) for name, key in keys.items()})


def _object(properties: JsonSchema, description: str | None = None) -> JsonSchema:
    schema: JsonSchema = {
        "type": "object",
        "additionalProperties": False,
        "properties": properties,
    }
    if description:
        schema["description"] = description
    return schema


def _key(key: Key) -> JsonSchema:
    schema: JsonSchema = {"description": key.description}
    if key.kind == "boolean":
        schema["type"] = "boolean"
    elif key.kind == "choice":
        schema["enum"] = list(key.choices)
    elif key.kind == "string":
        schema["type"] = "string"
        schema["minLength"] = 1
        if key.pattern:
            schema["pattern"] = f"^(?:{key.pattern})$"
    else:
        schema["type"] = "array"
        schema["items"] = {"type": "string", "minLength": 1}
    return schema


if __name__ == "__main__":
    print(text(), end="")
