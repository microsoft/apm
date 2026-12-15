"""Whether an MCP registry field is required: one reader for every spelling (#6634).

MCP registry metadata marks an environment variable, a package or runtime
argument, or an argument variable as required or optional under three
spellings: the registry schema's camelCase ``isRequired`` (authoritative), the
snake_case ``is_required``, and the legacy ``required``. The first one present
with a non-null value decides; an explicit null means unspecified. Every module
that decides a registry field's required marker asks this module.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

REQUIRED_SPELLINGS = ("isRequired", "is_required", "required")
_ARGUMENT_KEYS = (
    "runtimeArguments",
    "runtime_arguments",
    "packageArguments",
    "package_arguments",
    "arguments",
)
_ENV_KEYS = ("environmentVariables", "environment_variables")


def registry_required_marker(field: Mapping[str, Any]) -> Any:
    """The authoritative required marker of *field*, or ``None`` when unspecified."""
    for key in REQUIRED_SPELLINGS:
        value = field.get(key)
        if value is not None:
            return value
    return None


def registry_field_is_required(field: Mapping[str, Any]) -> bool:
    """True unless the authoritative marker of *field* is exactly ``False``."""
    return registry_required_marker(field) is not False


def _disagrees(field: Mapping[str, Any]) -> bool:
    present = [field[key] for key in REQUIRED_SPELLINGS if field.get(key) is not None]
    return len({value is not False for value in present}) > 1


def _named_fields(package: Mapping[str, Any]) -> Iterable[tuple[str, Mapping[str, Any]]]:
    for key in _ENV_KEYS:
        for entry in package.get(key) or ():
            if isinstance(entry, Mapping):
                yield str(entry.get("name", "")), entry
    for key in _ARGUMENT_KEYS:
        for entry in package.get(key) or ():
            if not isinstance(entry, Mapping):
                continue
            label = entry.get("name") or entry.get("value_hint") or entry.get("valueHint") or ""
            yield str(label), entry
            variables = entry.get("variables")
            if isinstance(variables, Mapping):
                for name, data in variables.items():
                    if isinstance(data, Mapping):
                        yield str(name), data


def required_marker_conflicts(server_info: Mapping[str, Any] | None) -> list[str]:
    """Names of a server's registry fields whose spellings disagree on required."""
    if not isinstance(server_info, Mapping):
        return []
    names: list[str] = []
    for package in server_info.get("packages") or ():
        if not isinstance(package, Mapping):
            continue
        for name, field in _named_fields(package):
            if _disagrees(field) and name not in names:
                names.append(name)
    return names
