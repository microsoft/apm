"""A 1.0.0 loose install of a packed Claude plugin converges to the whole native plugin (#6823).

1.0.0 installed ``apm install <bundle>`` loose: the skill and hook as files, and the
plugin's ``${CLAUDE_PLUGIN_ROOT}`` MCP server written into the project's ``.mcp.json``
(or ``~/.claude.json``) with the variable unresolved, so it never started. Re-running
the same command on the candidate removes that entry by the receipt 1.0.0 wrote,
registers the plugin whole, and a second run changes nothing (QL oracle c).
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tests.integration.test_claude_plugin_bundle_native_lifecycle import (
    _PLUGIN,
    _SERVER,
    _VARIABLE,
    _evidence,
    _registered,
    _Scope,
    _World,
)
from tests.lifecycle import law_c
from tests.lifecycle.upgrade.lane import candidate_engine, producer_engine

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.upgrade_cell,
    pytest.mark.promise("P-LAW-upgrade.previous_release_state_accepted"),
]

PREVIOUS = "1.0.0"


class _Roots:
    """The roots Law C watches for one scope: project (or HOME), HOME and APM_HOME."""

    def __init__(self, scope: _Scope) -> None:
        self.project = scope.cwd
        self.home = scope.world.home
        self.apm_home = Path(scope.world.env["APM_HOME"])
        self.env = scope.world.env


def _run(scope: _Scope, command: tuple[str, ...], bundle: Path) -> subprocess.CompletedProcess:
    argv = [*command, "install", *scope.flags, "--no-policy", "--target", "claude", str(bundle)]
    return subprocess.run(
        argv,
        cwd=scope.cwd,
        env=scope.world.env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
        check=False,
    )


def _loose_servers(scope: _Scope) -> dict:
    path = scope.world.home / ".claude.json" if scope.user else scope.root / ".mcp.json"
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8")).get("mcpServers") or {}


@pytest.mark.parametrize("scope_name", ["project", "user"])
def test_a_previous_loose_install_converges_to_the_whole_native_plugin(
    tmp_path: Path, scope_name: str
) -> None:
    (candidate,) = candidate_engine().command
    scope = _Scope(_World(tmp_path / "world", Path(candidate)), scope_name)
    bundle, _key = scope.world.pack()
    previous = _run(scope, producer_engine(PREVIOUS).command, bundle)
    assert previous.returncode == 0, _evidence(previous)
    loose = _loose_servers(scope)
    assert loose[_SERVER]["args"] == [f"{_VARIABLE}/skills/s/server.js"], loose

    upgraded = _run(scope, candidate_engine().command, bundle)

    assert upgraded.returncode == 0, _evidence(upgraded)
    assert _SERVER not in _loose_servers(scope), _evidence(upgraded)
    plugin = _registered(scope.settings)
    assert plugin == (scope.root / ".agents" / "plugins" / _PLUGIN).resolve(), _evidence(upgraded)
    servers = json.loads((plugin / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    assert servers[_SERVER]["args"] == [f"{_VARIABLE}/skills/s/server.js"]
    roots = law_c.world_roots(_Roots(scope))
    before = law_c.capture(roots)
    again = _run(scope, candidate_engine().command, bundle)
    assert again.returncode == 0, _evidence(again)
    assert law_c.capture(roots) == before, _evidence(again)
