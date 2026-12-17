"""An MCP-only install under ``enforcement: warn`` names each policy finding (#6587).

PROMISE: under ``warn``, every policy finding ``apm audit --ci`` reports for the
installed set is also shown by the install that introduced it. An install that
brings only MCP servers prints the ``[!]`` policy-warning summary, with one line per
finding naming the server and the rule, and exits 0; ``enforcement: block`` still
refuses the same install.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.integration._mcp_chain_kit import Chain, stdio_server

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.e2e,
    pytest.mark.promise("P-INV-I7"),
]

_TARGET = ("--target", "copilot")


def _policy(enforcement: str) -> str:
    return (
        f"name: acme\nversion: 1.0.0\nenforcement: {enforcement}\n"
        "mcp:\n  deny: ['evil-*']\n  self_defined: allow\n"
    )


def _chain(tmp_path: Path, binary: Path, enforcement: str, server: str) -> Chain:
    chain = Chain(tmp_path / "mcp-warn", binary, dirs=(".github",))
    chain.seed_org_policy(_policy(enforcement))
    chain.write_manifest([stdio_server(server, "srv")])
    return chain


def _policy_warnings(text: str) -> list[str]:
    return [line for line in text.splitlines() if "[!]" in line and "policy warning" in line]


def _findings(text: str, server: str) -> list[str]:
    return [line for line in text.splitlines() if f"[{server}]" in line]


def test_an_mcp_only_install_under_warn_names_the_denied_server_and_rule(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    chain = _chain(tmp_path, apm_binary_path, "warn", "evil-srv")

    result = chain.run("install", *_TARGET)

    text = result.stdout + result.stderr
    assert result.returncode == 0, text
    assert len(_policy_warnings(text)) == 1, text
    findings = _findings(text, "evil-srv")
    assert len(findings) == 1 and "denied" in findings[0] and "evil-*" in findings[0], text
    assert "evil-srv" in chain.servers("copilot"), text


def test_an_mcp_only_install_under_block_still_refuses_the_denied_server(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: ``enforcement: block`` is unchanged."""
    chain = _chain(tmp_path, apm_binary_path, "block", "evil-srv")

    result = chain.run("install", *_TARGET)

    text = result.stdout + result.stderr
    assert result.returncode == 1, text
    assert "evil-srv" in text, text
    assert "evil-srv" not in chain.servers("copilot"), text


def test_an_mcp_only_install_under_warn_is_quiet_for_an_allowed_server(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: a server no rule matches prints no policy warning."""
    chain = _chain(tmp_path, apm_binary_path, "warn", "good-srv")

    result = chain.run("install", *_TARGET)

    text = result.stdout + result.stderr
    assert result.returncode == 0, text
    assert _policy_warnings(text) == [] and _findings(text, "good-srv") == [], text
    assert "good-srv" in chain.servers("copilot"), text
