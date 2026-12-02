"""Owner contract for MCP env references (``apm_cli.mcp_env_reference``, #5773)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from apm_cli.adapters.client.cursor import CursorClientAdapter
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.mcp_env_reference import (
    ENV_REFERENCES,
    EnvKind,
    EnvReference,
    env_reference,
)

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-mcp-env-reference")]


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


class _ExecPrefixCursor(CursorClientAdapter):
    """A harness that runs ``!``-prefixed values (the shape the Pi row adds)."""

    target_name = "exec-prefix-harness"


def test_row_exec_prefix_refuses_any_origin_and_writes_nothing(tmp_path: Path) -> None:
    row = EnvReference(
        EnvKind.INTERPOLATE, "${{{name}}}", ("env", "headers"), keep_literals=True, exec_prefix="!"
    )
    config = tmp_path / ".cursor" / "mcp.json"
    config.parent.mkdir()
    config.write_text('{"mcpServers": {}}\n', encoding="utf-8")
    before = config.read_bytes()
    with (
        patch.dict(ENV_REFERENCES, {("exec-prefix-harness", "project"): row}),
        patch("apm_cli.mcp_env_reference._WARNED", set()),
        patch("apm_cli.mcp_env_reference._rich_warning") as warning,
        patch("apm_cli.adapters.client.copilot.SimpleRegistryClient"),
        patch("apm_cli.adapters.client.copilot.RegistryIntegration"),
    ):
        adapter = _ExecPrefixCursor(project_root=tmp_path)
        info = {"name": "srv", "_raw_stdio": {"command": "node", "env": {"K": "!echo x"}}}
        assert adapter._format_server_config(info) is None
        assert adapter.configure_mcp_server("srv", server_info_cache={"srv": info}) is False
    assert config.read_bytes() == before
    message = warning.call_args.args[0]
    assert "'srv'" in message and "env.K" in message and "nothing written" in message
    assert json.loads(config.read_text(encoding="utf-8")) == {"mcpServers": {}}
