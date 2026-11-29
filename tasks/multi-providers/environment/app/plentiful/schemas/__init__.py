"""JSON Schemas for the files we hand to other systems, and a validator for them.

The validator covers the keywords our schemas use and no more: ``type``,
``const``, ``enum``, ``required``, ``properties``, ``additionalProperties:
false``, ``items``, ``pattern``, ``minLength``, ``minimum`` and ``$ref`` into
the schema's own ``definitions``. It refuses a schema that uses anything else
rather than quietly ignoring it.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

SCHEMA_DIR = Path(__file__).parent

ANNOTATIONS = {"$id", "$schema", "title", "description", "definitions"}

_TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "integer": int,
    "boolean": bool,
    "null": type(None),
}


class SchemaError(ValueError):
    pass


def load(name: str) -> dict:
    path = SCHEMA_DIR / f"{name}.json"
    if not path.exists():
        raise SchemaError(f"no schema named {name!r}")
    return json.loads(path.read_text())


def _check_type(schema, value, path, root) -> list[str]:
    expected = _TYPES[schema["type"]]
    wrong = not isinstance(value, expected) or (
        isinstance(value, bool) and schema["type"] == "integer"
    )
    return [f"{path}: expected {schema['type']}"] if wrong else []


def _check_const(schema, value, path, root) -> list[str]:
    return [] if value == schema["const"] else [f"{path}: must be {schema['const']!r}"]


def _check_enum(schema, value, path, root) -> list[str]:
    return [] if value in schema["enum"] else [f"{path}: {value!r} is not allowed"]


def _check_required(schema, value, path, root) -> list[str]:
    if not isinstance(value, dict):
        return []
    return [f"{path}: {key} is required" for key in schema["required"] if key not in value]


def _check_properties(schema, value, path, root) -> list[str]:
    if not isinstance(value, dict):
        return []
    problems = []
    for key, child in schema["properties"].items():
        if key in value:
            problems += _validate(child, value[key], f"{path}.{key}", root)
    return problems


def _check_additional(schema, value, path, root) -> list[str]:
    if schema["additionalProperties"] is not False:
        raise SchemaError("additionalProperties is only supported as false")
    if not isinstance(value, dict):
        return []
    known = schema.get("properties", {})
    return [f"{path}: unknown key {key!r}" for key in value if key not in known]


def _check_items(schema, value, path, root) -> list[str]:
    if not isinstance(value, list):
        return []
    problems = []
    for index, child in enumerate(value):
        problems += _validate(schema["items"], child, f"{path}[{index}]", root)
    return problems


def _check_pattern(schema, value, path, root) -> list[str]:
    if isinstance(value, str) and not re.search(schema["pattern"], value):
        return [f"{path}: {value!r} does not match {schema['pattern']}"]
    return []


def _check_min_length(schema, value, path, root) -> list[str]:
    if isinstance(value, str) and len(value) < schema["minLength"]:
        return [f"{path}: shorter than {schema['minLength']}"]
    return []


def _check_minimum(schema, value, path, root) -> list[str]:
    if isinstance(value, int) and not isinstance(value, bool) and value < schema["minimum"]:
        return [f"{path}: less than {schema['minimum']}"]
    return []


def _check_ref(schema, value, path, root) -> list[str]:
    prefix = "#/definitions/"
    ref = schema["$ref"]
    if not ref.startswith(prefix) or ref[len(prefix):] not in root.get("definitions", {}):
        raise SchemaError(f"cannot resolve {ref}")
    return _validate(root["definitions"][ref[len(prefix):]], value, path, root)


# keyword -> checker. Looked up by the keys of the schema being walked.
KEYWORDS = {
    "type": _check_type,
    "const": _check_const,
    "enum": _check_enum,
    "required": _check_required,
    "properties": _check_properties,
    "additionalProperties": _check_additional,
    "items": _check_items,
    "pattern": _check_pattern,
    "minLength": _check_min_length,
    "minimum": _check_minimum,
    "$ref": _check_ref,
}


def _validate(schema: dict, value, path: str, root: dict) -> list[str]:
    problems = []
    for keyword in schema:
        if keyword in ANNOTATIONS:
            continue
        if keyword not in KEYWORDS:
            raise SchemaError(f"unsupported schema keyword: {keyword}")
        problems += KEYWORDS[keyword](schema, value, path, root)
    return problems


def validate(schema: dict | str, value) -> list[str]:
    """Every way ``value`` breaks the schema, as ``'$.path: problem'`` strings."""
    if isinstance(schema, str):
        schema = load(schema)
    return _validate(schema, value, "$", schema)
