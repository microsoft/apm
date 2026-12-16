"""Installed-CLI contract for org policy `mcp.require_pinned_version` (#5542).

Scope record: https://github.com/microsoft/apm/issues/5542#issuecomment-7714389090

When the policy sets `mcp.require_pinned_version: true`, every registry MCP
server declared in the root `apm.yml` must declare an exact `version`.
A missing or empty value, `latest`, a range or a wildcard is a violation of
the `mcp-pinned-version` check, routed through `policy.enforcement`:
`block` fails `apm install`, `apm update` and `apm audit --ci`; `warn`
lets install and update proceed and reports the check as a warning in
`apm audit --ci`. Exact pins, pre-release versions included, pass. The
default (`false`) changes nothing, self-defined servers are not judged, and
a child policy cannot switch the key off when a parent sets it.

The installed CLI runs against a loopback MCP Registry v0.1 endpoint and a
local policy file passed with `--policy`; no network is used.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
from collections.abc import Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.e2e,
    pytest.mark.promise(
        "P-LAW-outcome.status_matches_state",
        "P-OWN-policy-violation-subjects",
    ),
]

CHECK = "mcp-pinned-version"
SERVER = "io.example/pinned-server"

EXACT_PINS = ["1.2.0", "v1.2.0", "1.2.0-rc.1"]
UNPINNED: dict[str, Any] = {
    "missing": None,
    "empty": "",
    "latest": "latest",
    "caret": "^1.2.0",
    "tilde": "~1.2.0",
    "x-range": "1.x",
    "wildcard": "*",
    "gte": ">=1.0.0",
    "or": "1.0.0 || 2.0.0",
}
COMMANDS = ["install", "update", "audit"]


class _AnyServerRegistry(ThreadingHTTPServer):
    """Loopback MCP Registry v0.1 that serves every requested server name."""

    daemon_threads = True


class _Handler(BaseHTTPRequestHandler):
    server: _AnyServerRegistry

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        if path == "/v0.1/servers":
            name = parse_qs(parsed.query).get("search", [""])[0]
            self._json(200, {"servers": [{"server": {"name": name, "description": name}}]})
            return
        prefix = "/v0.1/servers/"
        if path.startswith(prefix) and "/versions/" in path:
            name, version = path[len(prefix) :].split("/versions/", 1)
            document = {
                "name": name,
                "description": name,
                "version": "1.2.0" if version == "latest" else version,
                "packages": [
                    {
                        "registryType": "npm",
                        "identifier": "example-mcp",
                        "version": "1.2.0",
                        "transport": {"type": "stdio"},
                    }
                ],
            }
            self._json(200, {"server": document})
            return
        self._json(404, {"error": "not found"})

    def _json(self, status: int, payload: Mapping[str, Any]) -> None:
        body = json.dumps(payload, sort_keys=True).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: object) -> None:
        """Keep the test output quiet."""


@pytest.fixture(scope="module")
def registry_url():
    server = _AnyServerRegistry(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)


def _registry_entry(version: Any, *, missing: bool = False) -> Any:
    if missing:
        return SERVER
    return {"name": SERVER, "version": version}


class _Project:
    """One consumer project driven by the installed CLI."""

    def __init__(self, root: Path, binary: Path, registry: str) -> None:
        self.isolated = IsolatedApmEnvironment.create(root / "scenario", base_env=dict(os.environ))
        self.root = self.isolated.work_root / "consumer"
        self.root.mkdir(parents=True)
        self.env = self.isolated.subprocess_env()
        self.env["APM_NON_INTERACTIVE"] = "1"
        self.env["MCP_REGISTRY_URL"] = registry
        self.env["MCP_REGISTRY_ALLOW_HTTP"] = "1"
        port = registry.rsplit(":", 1)[1]
        ports = [p for p in self.env.get("APM_TEST_LOOPBACK_PORTS", "").split(",") if p]
        self.env["APM_TEST_LOOPBACK_PORTS"] = ",".join([*ports, port])
        self.runner = ApmLifecycleRunner((str(binary),), timeout_seconds=120)
        subprocess.run(
            ("git", "init", "--initial-branch=main"),
            cwd=self.root,
            env=self.env,
            capture_output=True,
            check=True,
            timeout=30,
        )

    def write_manifest(self, mcp: list[Any]) -> None:
        dump_yaml(
            {
                "name": "consumer",
                "version": "1.0.0",
                "targets": ["copilot"],
                "dependencies": {"mcp": mcp},
            },
            self.root / "apm.yml",
        )

    def write_policy(self, name: str, policy: Mapping[str, Any]) -> str:
        dump_yaml(dict(policy), self.root / name)
        return name

    def run(self, *args: str, scenario: str) -> CommandResult:
        return self.runner.run(args, cwd=self.root, env=self.env, scenario_id=scenario)

    def command(self, name: str, policy: str, scenario: str) -> CommandResult:
        if name == "audit":
            return self.run(
                "audit",
                "--ci",
                "--no-drift",
                "--no-fail-fast",
                "--format",
                "json",
                "--policy",
                policy,
                scenario=scenario,
            )
        return self.run(name, "--policy", policy, scenario=scenario)

    def install_without_policy(self, scenario: str) -> None:
        """Install once so ``apm audit --ci`` has a lockfile to judge."""
        result = self.run("install", "--no-policy", scenario=scenario)
        assert result.returncode == 0, _output(result)

    def audit_check(self, policy: str, scenario: str) -> tuple[CommandResult, dict[str, Any]]:
        result = self.command("audit", policy, scenario)
        payload = json.loads(result.stdout)
        return result, {c["name"]: c for c in payload["checks"]}[CHECK]


def _output(result: CommandResult) -> str:
    return " ".join((result.stdout + result.stderr).split())


def _policy(enforcement: str, *, required: bool | None = True) -> dict[str, Any]:
    policy: dict[str, Any] = {"name": "pin-policy", "enforcement": enforcement}
    if required is not None:
        policy["mcp"] = {"require_pinned_version": required}
    return policy


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("case", sorted(UNPINNED))
def test_unpinned_registry_server_fails_under_block(
    tmp_path: Path, apm_binary_path: Path, registry_url: str, command: str, case: str
) -> None:
    project = _Project(tmp_path, apm_binary_path, registry_url)
    version = UNPINNED[case]
    project.write_manifest([_registry_entry(version, missing=case == "missing")])
    policy = project.write_policy("block.yml", _policy("block"))

    result = project.command(command, policy, f"pin-block-{command}-{case}")
    assert result.returncode != 0, _output(result)
    if command == "audit":
        check = {c["name"]: c for c in json.loads(result.stdout)["checks"]}[CHECK]
        assert check["passed"] is False
        assert any(detail.startswith(f"{SERVER}: ") for detail in check["details"])
    else:
        assert CHECK in _output(result)
        assert SERVER in _output(result)


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("case", sorted(UNPINNED))
def test_unpinned_registry_server_warns_under_warn(
    tmp_path: Path, apm_binary_path: Path, registry_url: str, command: str, case: str
) -> None:
    project = _Project(tmp_path, apm_binary_path, registry_url)
    version = UNPINNED[case]
    project.write_manifest([_registry_entry(version, missing=case == "missing")])
    policy = project.write_policy("warn.yml", _policy("warn"))

    if command != "audit":
        result = project.command(command, policy, f"pin-warn-{command}-{case}")
        assert result.returncode == 0, _output(result)
        assert "blocked by org policy" not in _output(result)
    if command == "audit":
        project.install_without_policy(f"pin-warn-setup-{case}")
    audit, check = project.audit_check(policy, f"pin-warn-audit-{command}-{case}")
    assert audit.returncode == 0, _output(audit)
    assert check["passed"] is True
    assert check.get("warned") is True
    assert any(detail.startswith(f"{SERVER}: ") for detail in check["details"])


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("version", EXACT_PINS)
def test_exact_pin_passes_under_block(
    tmp_path: Path, apm_binary_path: Path, registry_url: str, command: str, version: str
) -> None:
    project = _Project(tmp_path, apm_binary_path, registry_url)
    project.write_manifest([_registry_entry(version)])
    policy = project.write_policy("block.yml", _policy("block"))

    if command == "audit":
        project.install_without_policy(f"pin-exact-setup-{version}")
    result = project.command(command, policy, f"pin-exact-{command}-{version}")
    assert result.returncode == 0, _output(result)
    audit, check = project.audit_check(policy, f"pin-exact-audit-{command}-{version}")
    assert audit.returncode == 0, _output(audit)
    assert check["passed"] is True
    assert not check["details"]


@pytest.mark.parametrize("command", COMMANDS)
def test_default_policy_leaves_unpinned_server_alone(
    tmp_path: Path, apm_binary_path: Path, registry_url: str, command: str
) -> None:
    project = _Project(tmp_path, apm_binary_path, registry_url)
    project.write_manifest([SERVER, _registry_entry("^1.2.0")])
    policy = project.write_policy("default.yml", _policy("block", required=None))

    if command == "audit":
        project.install_without_policy("pin-default-setup")
    result = project.command(command, policy, f"pin-default-{command}")
    assert result.returncode == 0, _output(result)
    assert CHECK not in _output(result) or command == "audit"
    if command == "audit":
        check = {c["name"]: c for c in json.loads(result.stdout)["checks"]}[CHECK]
        assert check["passed"] is True
        assert not check["details"]


@pytest.mark.parametrize("command", COMMANDS)
def test_explicit_false_leaves_unpinned_server_alone(
    tmp_path: Path, apm_binary_path: Path, registry_url: str, command: str
) -> None:
    project = _Project(tmp_path, apm_binary_path, registry_url)
    project.write_manifest([SERVER])
    policy = project.write_policy("off.yml", _policy("block", required=False))

    if command == "audit":
        project.install_without_policy("pin-false-setup")
    result = project.command(command, policy, f"pin-false-{command}")
    assert result.returncode == 0, _output(result)


@pytest.mark.parametrize("command", COMMANDS)
def test_self_defined_server_is_not_judged(
    tmp_path: Path, apm_binary_path: Path, registry_url: str, command: str
) -> None:
    project = _Project(tmp_path, apm_binary_path, registry_url)
    project.write_manifest(
        [{"name": "local-srv", "registry": False, "transport": "stdio", "command": "node"}]
    )
    policy = project.write_policy("block.yml", _policy("block"))

    if command == "audit":
        project.install_without_policy("pin-self-defined-setup")
    result = project.command(command, policy, f"pin-self-defined-{command}")
    assert result.returncode == 0, _output(result)
    _, check = project.audit_check(policy, f"pin-self-defined-audit-{command}")
    assert check["passed"] is True
    assert not check["details"]


@pytest.mark.parametrize("command", ["install", "update", "audit"])
def test_child_policy_cannot_turn_off_parent(
    tmp_path: Path, apm_binary_path: Path, registry_url: str, command: str
) -> None:
    project = _Project(tmp_path, apm_binary_path, registry_url)
    project.write_manifest([SERVER])
    project.write_policy(
        "parent.yml",
        {"name": "parent", "enforcement": "block", "mcp": {"require_pinned_version": True}},
    )
    child = project.write_policy(
        "child.yml",
        {"name": "child", "extends": "parent.yml", "mcp": {"require_pinned_version": False}},
    )

    result = project.command(command, child, f"pin-child-{command}")
    assert result.returncode != 0, _output(result)
    _, check = project.audit_check(child, f"pin-child-audit-{command}")
    assert check["passed"] is False


def test_misspelled_mcp_key_warns_in_policy_status(
    tmp_path: Path, apm_binary_path: Path, registry_url: str
) -> None:
    """A misspelled key under ``mcp`` is reported, naming the key it most likely meant."""
    project = _Project(tmp_path, apm_binary_path, registry_url)
    project.write_manifest([_registry_entry("1.2.0")])
    policy = project.write_policy(
        "typo.yml",
        {"name": "pin-policy", "enforcement": "block", "mcp": {"require_pinned_versions": True}},
    )

    result = project.run(
        "policy",
        "status",
        "--check",
        "--policy-source",
        policy,
        "--json",
        scenario="pin-misspelled-mcp-key",
    )
    # `--check` exits non-zero for a policy with no effective rules; the
    # warning list in the JSON report is what this cell judges.
    warnings = json.loads(result.stdout)["warnings"]
    assert warnings == [
        "Unknown policy key: 'mcp.require_pinned_versions' "
        "(ignored; did you mean 'mcp.require_pinned_version'?)"
    ], _output(result)


def test_correct_mcp_key_gives_no_unknown_key_warning(
    tmp_path: Path, apm_binary_path: Path, registry_url: str
) -> None:
    project = _Project(tmp_path, apm_binary_path, registry_url)
    project.write_manifest([_registry_entry("1.2.0")])
    policy = project.write_policy("ok.yml", _policy("block"))

    result = project.run(
        "policy",
        "status",
        "--check",
        "--policy-source",
        policy,
        "--json",
        scenario="pin-correct-mcp-key",
    )
    assert json.loads(result.stdout)["warnings"] == [], _output(result)
