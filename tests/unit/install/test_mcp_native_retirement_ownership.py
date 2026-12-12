"""Retiring a loose Claude user-scope MCP entry proves APM wrote all of it (#5883).

When a server is now loaded from its plugin, APM retires the loose entry it
wrote in ~/.claude.json. A key added by hand beside the keys APM wrote (an
OAuth block) proves only those keys are APM's: enough to rewrite the entry and
keep the hand key, never to delete it. Driven against a real Claude adapter
and a real ~/.claude.json in a temporary HOME; the owner is not patched.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from apm_cli.adapters.client.claude import ClaudeClientAdapter
from apm_cli.install.mcp.native_runtimes import retire_runtime_claim
from apm_cli.install.mcp.ownership import mcp_native_hash

pytestmark = [pytest.mark.component, pytest.mark.promise("P-LAW-ownership.preserve_unowned")]

DECLARATION = {
    "name": "http-key",
    "registry": False,
    "transport": "http",
    "url": "https://example.invalid/mcp/",
    "headers": {"x-api-key": "${K5883}"},
}
WRITTEN = {
    "type": "http",
    "url": "https://example.invalid/mcp/",
    "headers": {"x-api-key": "${K5883}"},
}


@pytest.mark.parametrize("hand_key", [False, True], ids=["as-written", "hand-key"])
def test_retiring_a_loose_entry_needs_the_whole_entry_proof(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hand_key: bool
) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "")
    entry = {**WRITTEN, **({"oauth": {"clientId": "hand-5883"}} if hand_key else {})}
    config = tmp_path / ".claude.json"
    config.write_text(json.dumps({"mcpServers": {"http-key": entry}}), encoding="utf-8")
    claims = {"claude": {"http-key"}}
    hashes = {"claude": {"http-key": mcp_native_hash(WRITTEN)}}

    with patch.object(Path, "home", return_value=tmp_path):
        retire_runtime_claim(
            ClaudeClientAdapter(user_scope=True),
            "claude",
            "http-key",
            None,
            MagicMock(),
            stored_config=DECLARATION,
            managed_target_servers=claims,
            native_hashes=hashes,
            current_render=True,
        )

    servers = json.loads(config.read_text(encoding="utf-8")).get("mcpServers") or {}
    if hand_key:
        assert servers.get("http-key") == entry, "an entry with a hand-added key was deleted"
    else:
        assert "http-key" not in servers, "APM's own entry was not retired"
