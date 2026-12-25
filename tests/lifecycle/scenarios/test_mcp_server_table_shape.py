"""An MCP config whose server table is not an object proves no entry APM wrote (#5653).

PROMISE: P-LAW-ownership.preserve_unowned -- APM removes an MCP entry only
when the entry it reads is exactly the one it wrote; a server table that is a
list (``[[name, entry]]``) is not an object, so nothing in it is APM's to remove
(source: src/apm_cli/core/conflict_detector.py MCPConflictDetector.server_table).
PROMISE: P-LAW-outcome.status_matches_state -- uninstall refuses the table by
name once with its remedy and exits 1, the shipped class-1 contract for an MCP
config APM cannot read (v0.39.2 7c7f7993 adapters/client/base.py:644-654;
the MCP cleanup refusal at integration/mcp_integrator.py:436).
PROMISE: P-LAW-transaction.failed_command_preserves_state -- the refusal comes
from the uninstall preflight (#5593, R94b): the config bytes, the MCP write
evidence, apm.yml and the lockfile are all unchanged; following the printed
remedy (fix the config, rerun) removes the server.

Observed at a55a638d and at this head (fail-before run 46561285877): the
cleanup refuses the list, so no coerced entry is removed through it; the
detector's object-table rule (MCPConflictDetector.server_table) keeps the
receipt proof on the same rule.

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
    pytest.mark.promise(
        "P-LAW-ownership.preserve_unowned",
        "P-LAW-outcome.status_matches_state",
        "P-LAW-transaction.failed_command_preserves_state",
    ),
]

_REFUSAL = "its 'mcpServers' table is not an object."
_REMEDY = "Fix the named MCP config so APM can read its servers, then run 'apm uninstall -g"
_STOPPED = "Uninstall refused before any change."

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


def test_uninstall_refuses_a_list_server_table_by_name(lifecycle_world) -> None:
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
    data["mcpServers"] = [[_SERVER, data["mcpServers"][_SERVER]]]
    config.write_text(json.dumps(data, indent=2) + "\n", "utf-8")
    owned = (config, evidence)
    declared = (world.apm_home / "apm.yml", world.apm_home / "apm.lock.yaml")
    before = {path: path.read_bytes() for path in (*owned, *declared)}

    result = driver.run(world, ["uninstall", spec], scope="user")

    output = _out(result)
    assert result.returncode == 1, output
    assert output.count(_REFUSAL) == 1, output
    assert output.count(config.name) == 1, output
    assert output.count(_REMEDY) == 1, output
    assert output.count(_STOPPED) == 1, output
    assert {path: path.read_bytes() for path in owned} == {path: before[path] for path in owned}
    after = {path: path.read_bytes() if path.exists() else None for path in declared}
    assert after == {path: before[path] for path in declared}, (
        "state changed after a refused uninstall"
    )

    # The printed remedy: fix the config, rerun the same uninstall.
    data["mcpServers"] = {_SERVER: data["mcpServers"][0][1]}
    config.write_text(json.dumps(data, indent=2) + "\n", "utf-8")
    retried = driver.run(world, ["uninstall", spec], scope="user")
    assert retried.returncode == 0, _out(retried)
    assert _SERVER not in json.loads(config.read_text("utf-8")).get("mcpServers", {})


def test_a_list_table_claude_config_is_named_on_install_and_uninstall(lifecycle_world) -> None:
    """Project .mcp.json (Claude, and project Copilot through it) with a list table:
    install refuses the write by name (shipped class 1) and uninstall refuses in its
    preflight; neither prints a traceback, and the user's bytes never change."""
    world = lifecycle_world
    use_policy(world, "allow")
    (world.project / ".claude").mkdir(exist_ok=True)
    # Claude is a team harness: an explicit list writes MCP config only for those (#7278).
    team = driver.run(world, ["targets", "add", "claude"])
    assert team.returncode == 0, _out(team)
    config = world.project / ".mcp.json"
    config.write_text(
        json.dumps({"mcpServers": [["mine", {"command": "user-tool"}]]}, indent=2) + "\n",
        "utf-8",
    )
    before = config.read_bytes()
    package = LocalPackageFactory(world.root / "owned").create(
        "o-mcp", version="1.0.0", mcp_dependencies=[_DECLARATION]
    )
    spec = str(package.root)

    installed = driver.run(world, ["install", spec, "--target", "claude"])
    approved = driver.run(world, ["approve", spec])
    deployed = driver.run(world, ["install", "--target", "claude"])
    removed = driver.run(world, ["uninstall", spec])

    for step in (installed, approved, deployed, removed):
        assert "Traceback" not in _out(step), _out(step)
        assert "AttributeError" not in _out(step), _out(step)
    assert deployed.returncode == 1, _out(deployed)
    assert ".mcp.json" in _out(deployed), _out(deployed)
    assert config.read_bytes() == before, "a list-table config was rewritten"
    if removed.returncode != 0:
        assert _out(removed).count(".mcp.json") >= 1, _out(removed)
        assert _out(removed).count(_STOPPED) == 1, _out(removed)


def test_a_list_table_holding_a_survivors_server_does_not_block_uninstall(lifecycle_world) -> None:
    """The readability leg follows the single plan's stale set (#5602 stale_mcp_plan):
    a server a surviving package still declares is not stale, so its unreadable
    config is not this uninstall's to judge -- uninstall succeeds, the bytes stay."""
    world = lifecycle_world
    use_policy(world, "allow")
    factory = LocalPackageFactory(world.root / "owned")
    first = factory.create("o-mcp", version="1.0.0", mcp_dependencies=[_DECLARATION])
    second = factory.create("o-mcp-twin", version="1.0.0", mcp_dependencies=[_DECLARATION])
    for args in (
        ["install", str(first.root), "--target", "copilot"],
        ["install", str(second.root), "--target", "copilot"],
        ["approve", str(first.root)],
        ["approve", str(second.root)],
        ["install", "--target", "copilot"],
    ):
        step = driver.run(world, args, scope="user")
        assert step.returncode == 0, _out(step)
    (evidence,) = world.apm_home.glob("deployment-receipts/mcp/*.json")
    (config,) = {Path(w["config"]) for w in json.loads(evidence.read_text("utf-8"))["writes"]}
    data = json.loads(config.read_text("utf-8"))
    data["mcpServers"] = [[_SERVER, data["mcpServers"][_SERVER]]]
    config.write_text(json.dumps(data, indent=2) + "\n", "utf-8")
    before = config.read_bytes()

    result = driver.run(world, ["uninstall", str(first.root)], scope="user")

    assert result.returncode == 0, _out(result)
    assert _REFUSAL not in _out(result), _out(result)
    assert _STOPPED not in _out(result), _out(result)
    assert config.read_bytes() == before
