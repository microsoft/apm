"""An MCP-only install under ``enforcement: warn`` names each policy finding (#6587).

PROMISE: under ``warn``, every policy finding ``apm audit --ci`` reports for the
installed set is also shown by the install that introduced it. An install that
brings only MCP servers prints the ``[!]`` policy-warning summary, with one line per
finding naming the server and the rule, and exits 0; ``enforcement: block`` still
refuses the same install.

#6587 Done-when: the install's warning set equals the set ``apm audit --ci`` reports
for the same project, compared by value as (server, rule) pairs.
"""

from __future__ import annotations

import re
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


_INSTALL_FINDING = re.compile(r"^\s*\+- \[(?P<server>[^\]]+)\] (?P<rule>.+?)\s*$")
_AUDIT_FINDING = re.compile(r"^\s*- (?P<server>[^:]+): (?P<rule>.+?)\s*$")
_REFUSAL = re.compile(r"^\[x\] Policy violation: (?P<server>\S+) -- (?P<rule>.+?)\s*$")


def _install_warning_set(text: str) -> list[tuple[str, str]]:
    """The (server, rule) pairs under the install's ``[!] N policy warnings`` summary."""
    lines = text.splitlines()
    heads = [
        i for i, line in enumerate(lines) if re.fullmatch(r"\s*\[!\] \d+ policy warnings?", line)
    ]
    assert len(heads) == 1, text
    pairs = []
    for line in lines[heads[0] + 1 :]:
        match = _INSTALL_FINDING.match(line)
        if match is None:
            break
        pairs.append((match["server"], match["rule"]))
    return pairs


def _audit_mcp_finding_set(text: str) -> list[tuple[str, str]]:
    """The (server, rule) pairs of every ``mcp-*`` check's details in ``audit --ci``."""
    pairs, inside = [], False
    for line in text.splitlines():
        section = re.fullmatch(r"\s*(?P<check>[a-z0-9-]+) details:", line)
        if section:
            inside = section["check"].startswith("mcp-")
            continue
        match = _AUDIT_FINDING.match(line) if inside else None
        if match is not None:
            pairs.append((match["server"], match["rule"]))
        elif inside and line.strip():
            inside = False
    return pairs


def _mixed_chain(tmp_path: Path, binary: Path, enforcement: str) -> Chain:
    chain = Chain(tmp_path / "mcp-parity", binary, dirs=(".github",))
    chain.seed_org_policy(_policy(enforcement))
    chain.write_manifest(
        [stdio_server(name, "srv") for name in ("evil-srv", "evil-two", "good-srv")]
    )
    return chain


_DENIED = {("evil-srv", "denied by pattern: evil-*"), ("evil-two", "denied by pattern: evil-*")}


def test_an_mcp_only_install_under_warn_shows_the_audit_ci_warning_set(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6587: install (exit 0) and audit --ci (exit 0 under warn) name the same findings."""
    chain = _mixed_chain(tmp_path, apm_binary_path, "warn")

    installed = chain.run("install", *_TARGET)
    audited = chain.run("audit", "--ci")

    install_text = installed.stdout + installed.stderr
    audit_text = audited.stdout + audited.stderr
    assert installed.returncode == 0, install_text
    assert audited.returncode == 0, audit_text
    install_set = _install_warning_set(install_text)
    audit_set = _audit_mcp_finding_set(audit_text)
    assert len(install_set) == len(set(install_set)), install_text
    assert len(audit_set) == len(set(audit_set)), audit_text
    assert set(install_set) == set(audit_set) == _DENIED, (install_text, audit_text)
    assert f"[!] {len(_DENIED)} policy warnings" in install_text, install_text
    assert "reports violations under 'enforcement: warn'" in audit_text, audit_text
    assert {"evil-srv", "evil-two", "good-srv"} <= set(chain.servers("copilot")), install_text


def test_an_mcp_only_install_under_block_refuses_the_same_findings_by_value(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Negative control: under block the install refuses (exit 1) naming each finding;
    no warning set is printed and no lockfile is written, so no audit comparison applies."""
    chain = _mixed_chain(tmp_path, apm_binary_path, "block")

    refused = chain.run("install", *_TARGET)

    text = refused.stdout + refused.stderr
    assert refused.returncode == 1, text
    refusals = [
        (m["server"], m["rule"]) for m in map(_REFUSAL.match, text.splitlines()) if m is not None
    ]
    assert sorted(refusals) == sorted(_DENIED), text
    assert "policy warning" not in text, text
    assert "MCP configs were NOT written" in text, text
    assert chain.servers("copilot") == {}, text
    assert not (chain.project / "apm.lock.yaml").exists(), text
