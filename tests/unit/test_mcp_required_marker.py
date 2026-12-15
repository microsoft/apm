"""One reader decides every MCP registry required marker, in one precedence (#6634).

``mcp_required_marker`` reads ``isRequired`` (the registry schema's spelling),
then ``is_required``, then ``required``. Each module that once read the marker
itself is driven here with spellings that DISAGREE: the authoritative
``isRequired: false`` must make the field optional, and the mirror case
(``isRequired: true`` with the others false) must keep it required. On main each
reader preferred a different spelling, so at least one side of each pair failed.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest

from apm_cli.adapters.client import _mcp_runtime_args
from apm_cli.adapters.client.copilot import CopilotClientAdapter
from apm_cli.adapters.client.gemini import _renders_as_before
from apm_cli.adapters.client.vscode import VSCodeClientAdapter
from apm_cli.mcp_env_reference import _unset_required
from apm_cli.mcp_required_marker import (
    registry_field_is_required,
    registry_required_marker,
    required_marker_conflicts,
)
from apm_cli.registry.operations import MCPServerOperations

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-mcp-required-marker")]

OPTIONAL = {"isRequired": False, "is_required": True, "required": True}
REQUIRED = {"isRequired": True, "is_required": False, "required": False}
MARKERS = [
    pytest.param(OPTIONAL, False, id="isRequired-false-wins"),
    pytest.param(REQUIRED, True, id="isRequired-true-wins"),
]


@pytest.mark.parametrize(
    ("field", "required"),
    [
        ({"isRequired": False}, False),
        ({"is_required": False}, False),
        ({"required": False}, False),
        ({"isRequired": True}, True),
        ({}, True),
        ({"isRequired": None, "is_required": False}, False),
        ({"is_required": False, "required": True}, False),
        (OPTIONAL, False),
        (REQUIRED, True),
    ],
    ids=[
        "camelCase-optional",
        "snake_case-optional",
        "required-key-optional",
        "camelCase-required",
        "absent",
        "null-is-unspecified",
        "is_required-before-required",
        "conflict-optional",
        "conflict-required",
    ],
)
def test_the_owner_reads_isRequired_then_is_required_then_required(
    field: dict[str, Any], required: bool
) -> None:
    assert registry_field_is_required({"name": "X", **field}) is required
    assert registry_required_marker({}) is None


def test_only_disagreeing_spellings_are_reported_once_per_field() -> None:
    server = {
        "packages": [
            {
                "environmentVariables": [
                    {"name": "LOG_LEVEL", **OPTIONAL},
                    {"name": "API_KEY", "isRequired": True, "required": True},
                ],
                "runtimeArguments": [
                    {
                        "valueHint": "--org",
                        "variables": {"ORG": {"isRequired": False, "required": True}},
                    }
                ],
            }
        ]
    }
    assert required_marker_conflicts(server) == ["LOG_LEVEL", "ORG"]
    assert (
        required_marker_conflicts({"packages": [{"environmentVariables": [{"name": "A"}]}]}) == []
    )
    assert required_marker_conflicts(None) == []


@pytest.mark.parametrize(("marker", "required"), MARKERS)
def test_legacy_value_hint_args_follow_the_owner(marker: dict, required: bool) -> None:
    shown = _mcp_runtime_args.process_v01_value_hint_arg({"value_hint": "--opt", **marker}, {})
    assert (shown == "--opt") is required


@pytest.mark.parametrize(("marker", "required"), MARKERS)
def test_vscode_flat_package_args_follow_the_owner(marker: dict, required: bool) -> None:
    args = VSCodeClientAdapter._extract_package_args(
        {"runtime_arguments": [{"value_hint": "--opt", **marker}]}
    )
    assert ("--opt" in args) is required


@pytest.mark.parametrize(("marker", "required"), MARKERS)
def test_vscode_docker_args_follow_the_owner(marker: dict, required: bool) -> None:
    values = VSCodeClientAdapter._docker_arg_values(
        [{"type": "positional", "value": "--opt", **marker}], {}, {}, {}, []
    )
    assert ("--opt" in (values or [])) is required


@pytest.mark.parametrize(("marker", "required"), MARKERS)
def test_gemini_typed_rendering_follows_the_owner(marker: dict, required: bool) -> None:
    entry = {"variables": {"TOKEN": {"isSecret": True}}, **marker}
    # An optional secret argument with nothing supplied keeps the plain rendering.
    assert _renders_as_before(entry, {}) is not required


@pytest.mark.parametrize(("marker", "required"), MARKERS)
def test_unset_required_argument_variables_follow_the_owner(marker: dict, required: bool) -> None:
    package = {"package_arguments": [{"value_hint": "--org", "variables": {"ORG": {}}, **marker}]}
    assert (_unset_required(package, {}) == ["ORG"]) is required


@pytest.mark.parametrize(("marker", "required"), MARKERS)
def test_argument_variable_markers_follow_the_owner(marker: dict, required: bool) -> None:
    package = {"package_arguments": [{"value_hint": "--org", "variables": {"ORG": dict(marker)}}]}
    assert (_unset_required(package, {}) == ["ORG"]) is required


@pytest.mark.parametrize(("marker", "required"), MARKERS)
def test_launcher_argument_groups_follow_the_owner(marker: dict, required: bool) -> None:
    groups = CopilotClientAdapter()._parse_non_container_argument_groups(
        [{"type": "positional", "value": "--opt", **marker}]
    )
    assert any("--opt" in group.values for group in groups) is required


@pytest.mark.parametrize(("marker", "required"), MARKERS)
def test_runtime_variables_follow_the_owner(monkeypatch, marker: dict, required: bool) -> None:
    monkeypatch.setenv("APM_E2E_TESTS", "1")
    operations = MCPServerOperations()
    cache = {
        "server-a": {
            "packages": [
                {"runtime_arguments": [{"variables": {"MY_VAR": {"description": "d", **marker}}}]}
            ]
        }
    }
    seen: dict[str, Any] = {}

    def capture(required_vars: dict[str, dict[str, Any]], **_: Any) -> dict[str, str]:
        seen.update(required_vars)
        return {}

    with patch.object(operations, "_prompt_for_environment_variables", side_effect=capture):
        operations.collect_runtime_variables(["server-a"], server_info_cache=cache)
    assert seen.get("MY_VAR", {}).get("required", True) is required


@pytest.mark.parametrize(("marker", "required"), MARKERS)
def test_environment_variables_follow_the_owner(monkeypatch, marker: dict, required: bool) -> None:
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    operations = MCPServerOperations()
    seen: dict[str, Any] = {}

    def capture(required_vars: dict[str, dict[str, Any]], **_: Any) -> dict[str, str]:
        seen.update(required_vars)
        return {}

    cache = {"s": {"packages": [{"environment_variables": [{"name": "LOG_LEVEL", **marker}]}]}}
    with patch.object(operations, "_prompt_for_environment_variables", side_effect=capture):
        operations.collect_environment_variables(["s"], cache)
    assert ("LOG_LEVEL" in seen) is required


def test_two_unnamed_conflicting_arguments_get_distinct_non_empty_labels() -> None:
    """#6685 review: an unnamed argument is named by package and position, never by value."""
    server = {
        "packages": [
            {
                "identifier": "@acme/mcp",
                "packageArguments": [
                    {"type": "positional", "value": "s3cr3t-one", **OPTIONAL},
                    {"type": "positional", "value": "s3cr3t-two", **OPTIONAL},
                ],
                "package_arguments": [{"type": "positional", "value": "s3cr3t-one", **OPTIONAL}],
            }
        ]
    }

    labels = required_marker_conflicts(server)

    assert labels == ["@acme/mcp package argument 1", "@acme/mcp package argument 2"]
    assert all(label.strip() for label in labels)
    assert not any("s3cr3t" in label for label in labels)


def test_a_conflict_label_never_prints_an_argument_value_hint() -> None:
    """#6685 review (security): a legacy value_hint is the launcher argument itself and
    may carry a credential; arguments are labelled by package, kind and index only."""
    server = {
        "packages": [
            {
                "identifier": "@acme/mcp",
                "runtimeArguments": [{"value_hint": "--api-key=s3cr3t", **OPTIONAL}],
                "environmentVariables": [{"name": "LOG_LEVEL", **OPTIONAL}],
            }
        ]
    }

    labels = required_marker_conflicts(server)

    assert labels == ["LOG_LEVEL", "@acme/mcp runtime argument 1"]
    assert not any("s3cr3t" in label or "--api-key=" in label for label in labels)
