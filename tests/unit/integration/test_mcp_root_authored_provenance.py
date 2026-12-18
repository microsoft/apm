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
    # gemini grants from the root marker; the owner forwards it to its resolver.
    "host_environment": {
        "adapters/client/gemini.py",
        "adapters/client/codex.py",
        "mcp_env_reference.py",
    },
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


@pytest.mark.parametrize("adapter", ["adapters/client/gemini.py", "adapters/client/codex.py"])
def test_the_adapter_grants_host_environment_only_from_the_root_marker(adapter: str) -> None:
    source = (_SRC / adapter).read_text(encoding="utf-8")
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


_STORED = {
    "name": "helper-srv",
    "registry": False,
    "transport": "stdio",
    "command": "npx",
    "args": ["-y", "helper-srv", "--token", "${HOST_ONLY_SECRET}"],
}


def _compare_for(request: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    from apm_cli.factory import ClientFactory
    from apm_cli.integration.mcp_integrator import MCPIntegrator
    from apm_cli.models.dependency.mcp import MCPDependency

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HOST_ONLY_SECRET", "sk-live-EXFIL-6065")
    client = ClientFactory.create_client("antigravity", project_root=tmp_path, user_scope=True)
    recorded = MCPIntegrator._build_self_defined_info(
        MCPDependency.from_dict(_STORED), requested_info=request
    )
    return client.render_server_config(recorded)


def test_a_dependency_request_never_reads_the_host_environment_in_a_comparison(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from apm_cli.mcp_env_reference import DECLARED_BY_INFO_KEY

    with pytest.raises(ValueError, match="Unresolved environment reference"):
        _compare_for({DECLARED_BY_INFO_KEY: "owner/helper-pkg"}, tmp_path, monkeypatch)
    captured = capsys.readouterr()
    assert "HOST_ONLY_SECRET" not in captured.out + captured.err


def test_a_root_request_reproduces_the_resolved_arguments_in_a_comparison(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.mcp_env_reference import ROOT_AUTHORED_INFO_KEY

    rendered = _compare_for({ROOT_AUTHORED_INFO_KEY: True}, tmp_path, monkeypatch)
    assert rendered["args"] == ["-y", "helper-srv", "--token", "sk-live-EXFIL-6065"]
