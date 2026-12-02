"""Owner contract for MCP env references (``apm_cli.mcp_env_reference``, #5773)."""

from __future__ import annotations

import pytest

from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.mcp_env_reference import (
    ENV_REFERENCES,
    EnvKind,
    EnvReference,
    env_reference,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-mcp-env-reference")]


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"kind": EnvKind.INTERPOLATE, "template": "${{{name}}}", "exec_prefix": "!"}, "fields"),
        (
            {"kind": EnvKind.INTERPOLATE, "template": "${{{name}}}", "literal_dollar": "$$"},
            "fields",
        ),
        ({"kind": EnvKind.INTERPOLATE}, "template"),
        ({"kind": EnvKind.FORWARD_BY_NAME, "template": "${{{name}}}"}, "template"),
    ],
)
def test_rows_fail_closed(kwargs: dict, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        EnvReference(**kwargs)


def test_every_mcp_target_has_an_explicit_row_per_scope() -> None:
    mcp_targets = {name for name, profile in KNOWN_TARGETS.items() if "mcp" in str(profile)}
    for target in mcp_targets & {t for t, _ in ENV_REFERENCES}:
        assert (target, "project") in ENV_REFERENCES and (target, "user") in ENV_REFERENCES
    assert env_reference("gemini", False).kind is EnvKind.INTERPOLATE
    assert env_reference("codex", True).kind is EnvKind.FORWARD_BY_NAME
    assert env_reference("windsurf", True).kind is EnvKind.RESOLVES_AT_INSTALL
    assert env_reference("claude", True).kind is EnvKind.RESOLVES_AT_INSTALL
    assert env_reference("unknown-harness", False).kind is EnvKind.RESOLVES_AT_INSTALL
