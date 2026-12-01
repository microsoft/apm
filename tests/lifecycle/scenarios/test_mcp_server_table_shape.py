"""An MCP config whose server table is not an object proves no entry APM wrote (#5653).

PROMISE: P-LAW-ownership.preserve_unowned -- APM removes an MCP entry only
when the entry it reads is exactly the one it wrote; a server table that is a
list (``[[name, entry]]``) is not an object, so nothing in it is APM's to remove
(source: src/apm_cli/core/conflict_detector.py MCPConflictDetector.server_table).
PROMISE: P-LAW-outcome.status_matches_state -- the kept entry is named once,
and the command's exit is pinned.

Before the fix the conflict detector coerced the list back into a mapping, so
the cleanup proof matched the recorded fingerprint and uninstall rewrote the
user's config.

CELL: OP=uninstall SRC=local-path PRIM=mcp SCOPE=user TGT=copilot
      DEPLOYED=mcp-entry-recorded CONFIG=server-table-is-a-list
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.lifecycle import driver
from tests.lifecycle.world import use_policy
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-ownership.preserve_unowned", "P-LAW-outcome.status_matches_state"),
]

_SERVER = "o-mcp-mcp"
_DECLARATION = {
    "name": _SERVER,
    "registry": False,
    "transport": "stdio",
    "command": "apm-lifecycle-inert-server",
    "args": ["--stdio"],
}


def _out(result) -> str:
    return f"{result.stdout}\n{result.stderr}"


def test_uninstall_keeps_an_entry_in_a_list_server_table(lifecycle_world) -> None:
    world = lifecycle_world
    use_policy(world, "allow")
    package = LocalPackageFactory(world.root / "owned").create(
        "o-mcp", version="1.0.0", mcp_dependencies=[_DECLARATION]
    )
    spec = str(package.root)
    for args in (
        ["install", spec, "--target", "copilot"],
        ["approve", spec],
        ["install", "--target", "copilot"],
    ):
        step = driver.run(world, args, scope="user")
        assert step.returncode == 0, _out(step)
    (evidence,) = world.apm_home.glob("deployment-receipts/mcp/*.json")
    (config,) = {Path(w["config"]) for w in json.loads(evidence.read_text("utf-8"))["writes"]}
    data = json.loads(config.read_text("utf-8"))
    entry = data["mcpServers"][_SERVER]
    data["mcpServers"] = [[_SERVER, entry]]
    config.write_text(json.dumps(data, indent=2) + "\n", "utf-8")
    before = config.read_bytes()

    result = driver.run(world, ["uninstall", spec], scope="user")

    output = _out(result)
    assert result.returncode == 0, output
    assert config.read_bytes() == before, "uninstall rewrote a config it cannot prove"
    assert output.count(f"Kept MCP server '{_SERVER}'") == 1, output
    assert output.count(config.name) >= 1, output
