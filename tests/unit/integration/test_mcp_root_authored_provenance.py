"""Only the root manifest grants an MCP server host-environment reads (#6065).

Where a harness expands no reference, a launcher argument may read the host
environment only for a server the root manifest declares. The grant is positive
and fails closed: a collection path that never sets it (a dependency, a local
bundle, a plugin, a future path) reads only what its server declares. This
closed-world guard keeps the grant at its owners, so no other site can open it.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-mcp-env-reference")]

_SRC = Path(__file__).resolve().parents[3] / "src" / "apm_cli"

# keyword or key -> the only modules allowed to write it
_GRANT_SITES = {
    "root_authored": {"integration/mcp_config_view.py"},
    "ROOT_AUTHORED_INFO_KEY": {"integration/mcp_integrator.py"},
    "host_environment": {"adapters/client/gemini.py", "adapters/client/base.py"},
}


def _writers() -> dict[str, set[str]]:
    found: dict[str, set[str]] = {name: set() for name in _GRANT_SITES}
    for path in _SRC.rglob("*.py"):
        relative = path.relative_to(_SRC).as_posix()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                for keyword in node.keywords:
                    if keyword.arg in found:
                        found[keyword.arg].add(relative)
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    if (
                        isinstance(target, ast.Subscript)
                        and isinstance(target.slice, ast.Name)
                        and target.slice.id in found
                    ):
                        found[target.slice.id].add(relative)
    return found


def test_only_the_owners_grant_host_environment_reads() -> None:
    assert _writers() == _GRANT_SITES


def test_the_adapter_grants_host_environment_only_from_the_root_marker() -> None:
    source = (_SRC / "adapters/client/gemini.py").read_text(encoding="utf-8")
    calls = [
        keyword.value
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        for keyword in node.keywords
        if keyword.arg == "host_environment"
    ]
    assert [ast.unparse(value) for value in calls] == [
        "server_info.get(ROOT_AUTHORED_INFO_KEY) is True"
    ]
