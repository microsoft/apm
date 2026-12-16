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
# Each registry list under its canonical kind; camelCase and snake_case are one list.
_FIELD_LISTS = (
    ("environment variable", ("environmentVariables", "environment_variables")),
    ("runtime argument", ("runtimeArguments", "runtime_arguments")),
    ("package argument", ("packageArguments", "package_arguments", "arguments")),
)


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


def _named_fields(package: Mapping[str, Any], position: int) -> Iterable[tuple[str, Mapping]]:
    """Each field of *package* with a display label.

    An environment variable or argument variable shows its name. An argument shows
    only its package, kind and index: a ``value_hint`` or value is the launcher
    argument itself and may carry a credential, so a label never prints one.
    """
    owner = str(package.get("identifier") or package.get("name") or f"package {position}")
    for kind, keys in _FIELD_LISTS:
        for key in keys:
            for index, entry in enumerate(package.get(key) or (), start=1):
                if not isinstance(entry, Mapping):
                    continue
                named = entry.get("name") if kind == "environment variable" else None
                yield str(named or f"{owner} {kind} {index}"), entry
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
    for position, package in enumerate(server_info.get("packages") or (), start=1):
        if not isinstance(package, Mapping):
            continue
        for name, field in _named_fields(package, position):
            if _disagrees(field) and name not in names:
                names.append(name)
    return names
