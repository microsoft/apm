"""Org policy mcp.registry.allow: registry MCP servers come only from allowed registries (#7668).

Promise (reference/policy-schema.md, reference/lockfile-spec.md): with
``mcp.registry.allow`` set, every registry MCP server must resolve against a
listed registry base URL, whichever layer chose it (here ``MCP_REGISTRY_URL``).
A violation is routed through ``enforcement`` at ``apm install`` and
``apm audit --ci``; ``[]`` denies every registry; a child policy can only
narrow the list; self-defined servers are not judged. Install records each
server's registry in ``apm.lock.yaml`` ``mcp_registries``; audit judges that
record and fails a server with none; ``apm install --frozen`` refuses a
server that now resolves against another registry, or that has no record while
the policy blocks, without writing the lock.

The installed CLI runs against local MCP Registry v0.1 endpoints and an org
policy served at its repository's remote meaning by a scripted HTTPS proxy;
no network is used.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
from pathlib import Path
from urllib.parse import urlparse

import pytest
import yaml

from apm_cli.utils.yaml_io import dump_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_mcp_registry import LocalMcpRegistry, LocalMcpRegistryFactory
from tests.utils.remote_policy_leaf import remote_policy_leaf

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.e2e,
    pytest.mark.promise("P-DOC-policy-mcp-registry-allow"),
]

_POLICY_SOURCE = "dev.azure.com/contoso/apm/apm-policy"
_POLICY_REMOTE = "https://dev.azure.com/contoso/project/_git/registry-policy"
_CHECK = "mcp-registry"
_SERVER = "io.example/registry-served"
_SECOND = "io.example/second-served"
_HOST = "registry-served.example.test"
_ENDPOINT = (_HOST, None)
_URL = re.compile(r"https?://[^\s\"'<>,\]}]+")
_PUBLIC = "https://api.mcp.github.com"


def _policy(enforcement: str = "block", **mcp: object) -> dict[str, object]:
    return {"name": "registry-policy", "version": "1", "enforcement": enforcement, "mcp": mcp}


def _allow(*urls: str) -> dict[str, object]:
    return {"allow": list(urls)}


def _server_document(name: str) -> dict[str, object]:
    return {
        "name": name,
        "description": name,
        "version": "1.0.0",
        "remotes": [{"type": "streamable-http", "url": f"https://{_HOST}/mcp"}],
    }


_REMOTE_SEEDS: list[contextlib.ExitStack] = []


@pytest.fixture(autouse=True)
def _remote_policy_lifetime():
    """Keep each project's remote policy served until its test ends."""
    with contextlib.ExitStack() as stack:
        _REMOTE_SEEDS.append(stack)
        yield
        _REMOTE_SEEDS.pop()


class _Project:
    """One governed consumer project driven by the installed CLI."""

    def __init__(self, root: Path, binary: Path, registry: LocalMcpRegistry) -> None:
        self.isolated = IsolatedApmEnvironment.create(root / "scenario", base_env=dict(os.environ))
        self.root = self.isolated.work_root / "consumer"
        self.root.mkdir(parents=True)
        self.env = self.isolated.subprocess_env()
        self.env["APM_NON_INTERACTIVE"] = "1"
        self.env["MCP_REGISTRY_ALLOW_HTTP"] = "1"
        self.use_registry(registry)
        self.runner = ApmLifecycleRunner((str(binary),), timeout_seconds=120)
        for argv in (
            ("git", "init", "--initial-branch=main"),
            ("git", "remote", "add", "origin", _POLICY_REMOTE),
        ):
            subprocess.run(
                argv, cwd=self.root, env=self.env, capture_output=True, check=True, timeout=30
            )
        (self.root / "org").mkdir()
        self.leaf = self.isolated.work_root / "remote-policy-leaf.yml"
        self.set_policy(_policy())
        self.env, self.proxy = _REMOTE_SEEDS[-1].enter_context(
            remote_policy_leaf(_POLICY_SOURCE, self.leaf, root / "remote-tls", self.env)
        )

    def use_registry(self, registry: LocalMcpRegistry) -> None:
        """Point ``MCP_REGISTRY_URL`` at *registry* and let the CLI reach its loopback port."""
        self.env["MCP_REGISTRY_URL"] = registry.url
        port = registry.url.rsplit(":", 1)[1]
        ports = [p for p in self.env.get("APM_TEST_LOOPBACK_PORTS", "").split(",") if p]
        self.env["APM_TEST_LOOPBACK_PORTS"] = ",".join(dict.fromkeys([*ports, port]))

    def set_policy(self, parent: dict[str, object], leaf_mcp: dict | None = None) -> None:
        """Write the org policy and the leaf that extends it (the leaf may set ``mcp``)."""
        dump_yaml(parent, self.root / "org" / "apm-policy.yml")
        body: dict[str, object] = {"name": "registry-leaf", "extends": "org/apm-policy.yml"}
        if leaf_mcp is not None:
            body["mcp"] = leaf_mcp
        dump_yaml(body, self.leaf)

    def write_manifest(self, mcp: list[object], targets: tuple[str, ...] = ("copilot",)) -> bytes:
        manifest = {"name": "consumer", "version": "1.0.0", "targets": list(targets)}
        manifest["dependencies"] = {"mcp": mcp}
        dump_yaml(manifest, self.root / "apm.yml")
        return (self.root / "apm.yml").read_bytes()

    def run(self, *args: str, scenario: str) -> CommandResult:
        return self.runner.run(args, cwd=self.root, env=self.env, scenario_id=scenario)

    def audit(self, scenario: str) -> tuple[CommandResult, dict[str, object]]:
        """``apm audit --ci`` against the policy; it also seeds the policy cache install reads."""
        result = self.run(
            "audit",
            "--ci",
            "--no-drift",
            "--no-fail-fast",
            "--format",
            "json",
            "--policy",
            _POLICY_SOURCE,
            "--no-cache",
            scenario=scenario,
        )
        checks = {c["name"]: c for c in json.loads(result.stdout)["checks"]}
        return result, checks.get(_CHECK, {})

    @property
    def lock_path(self) -> Path:
        return self.root / "apm.lock.yaml"

    def lock(self) -> dict[str, object]:
        return yaml.safe_load(self.lock_path.read_text(encoding="utf-8"))

    def mcp_config_endpoints(self) -> set[tuple[str | None, int | None]]:
        """(hostname, port) of every URL the runtime MCP configs hold."""
        return {
            (parsed.hostname, parsed.port)
            for base in (self.root, self.isolated.home)
            for path in base.rglob("*")
            if path.is_file()
            and path.name in ("mcp.json", ".mcp.json", "settings.json", "config.toml")
            and "apm_modules" not in path.parts
            for url in _URL.findall(path.read_text(encoding="utf-8"))
            for parsed in (urlparse(url),)
        }


@pytest.fixture
def registries(tmp_path: Path):
    factory = LocalMcpRegistryFactory(tmp_path / "registries")
    documents = (_server_document(_SERVER), _server_document(_SECOND))
    with factory.start(*documents) as first, factory.start(*documents) as second:
        yield first, second


def test_install_refuses_a_registry_the_policy_does_not_allow_and_records_an_allowed_one(
    tmp_path: Path, apm_binary_path: Path, registries
) -> None:
    served, _other = registries
    project = _Project(tmp_path, apm_binary_path, served)
    manifest = project.write_manifest([_SERVER])

    project.set_policy(_policy(registry=_allow(_PUBLIC)))
    audited, check = project.audit("registry-allow-audit-block")
    assert audited.returncode == 1, audited.stdout + audited.stderr
    assert check["passed"] is False
    assert len(check["details"]) == 1
    assert check["details"][0].startswith(f"{_SERVER}: registry '{served.url}'")
    assert "from MCP_REGISTRY_URL" in check["details"][0]

    refused = project.run("install", scenario="registry-allow-install-block")
    output = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode != 0, output
    assert _SERVER in output and "not in allowed" in output
    assert output.isascii()
    assert (project.root / "apm.yml").read_bytes() == manifest
    assert _ENDPOINT not in project.mcp_config_endpoints()
    assert not project.lock_path.exists()

    project.set_policy(_policy(registry=_allow(served.url + "/")))
    seeded, check = project.audit("registry-allow-audit-pass")
    assert check["passed"] is True, seeded.stdout
    admitted = project.run("install", scenario="registry-allow-install-pass")
    assert admitted.returncode == 0, admitted.stdout + admitted.stderr
    assert _ENDPOINT in project.mcp_config_endpoints()
    assert project.lock()["mcp_registries"] == {_SERVER: served.url}

    locked, check = project.audit("registry-allow-audit-locked")
    assert locked.returncode == 0, locked.stdout + locked.stderr
    assert check["passed"] is True


def test_warn_enforcement_reports_without_refusing(
    tmp_path: Path, apm_binary_path: Path, registries
) -> None:
    served, _other = registries
    project = _Project(tmp_path, apm_binary_path, served)
    project.write_manifest([_SERVER])
    project.set_policy(_policy("warn", registry=_allow(_PUBLIC)))
    warned, check = project.audit("registry-allow-audit-warn")
    assert check["passed"] is True, warned.stdout
    assert check["message"].endswith("(enforcement: warn)")
    installed = project.run("install", scenario="registry-allow-install-warn")
    assert installed.returncode == 0, installed.stdout + installed.stderr


def test_an_empty_list_denies_every_registry_and_spares_self_defined_servers(
    tmp_path: Path, apm_binary_path: Path, registries
) -> None:
    served, _other = registries
    project = _Project(tmp_path, apm_binary_path, served)
    local = {"name": "local-tool", "registry": False, "transport": "stdio", "command": "t"}
    project.write_manifest([_SERVER, local])
    project.set_policy(_policy(registry=_allow(), self_defined="allow"))
    audited, check = project.audit("registry-allow-empty")
    assert audited.returncode == 1, audited.stdout + audited.stderr
    assert [d.split(":")[0] for d in check["details"]] == [_SERVER]
    assert "no registry allowed" in check["details"][0]

    project.write_manifest([local])
    spared, check = project.audit("registry-allow-empty-self-defined")
    assert check["passed"] is True, spared.stdout


def test_a_child_policy_can_only_narrow_the_parent_list(
    tmp_path: Path, apm_binary_path: Path, registries
) -> None:
    served, other = registries
    project = _Project(tmp_path, apm_binary_path, served)
    project.write_manifest([_SERVER])
    # The leaf names the served registry, but the parent never allowed it.
    project.set_policy(
        _policy(registry=_allow(other.url)), leaf_mcp={"registry": _allow(served.url)}
    )
    audited, check = project.audit("registry-allow-narrow")
    assert audited.returncode == 1, audited.stdout + audited.stderr
    assert check["passed"] is False


def test_audit_fails_a_server_whose_registry_the_lock_does_not_record(
    tmp_path: Path, apm_binary_path: Path, registries
) -> None:
    served, _other = registries
    project = _Project(tmp_path, apm_binary_path, served)
    project.write_manifest([_SERVER])
    project.set_policy(_policy(registry=_allow(served.url)))
    project.audit("registry-evidence-seed")
    assert project.run("install", scenario="registry-evidence-install").returncode == 0

    lock = project.lock()
    lock.pop("mcp_registries")
    dump_yaml(lock, project.lock_path)
    audited, check = project.audit("registry-evidence-missing")
    assert audited.returncode == 1, audited.stdout + audited.stderr
    assert check["details"] == [
        f"{_SERVER}: no registry recorded in apm.lock.yaml; run 'apm install' to record "
        "the registry each MCP server comes from"
    ]

    # enforcement: warn reports the same gap without failing the audit.
    project.set_policy(_policy("warn", registry=_allow(served.url)))
    warned, check = project.audit("registry-evidence-missing-warn")
    assert check["passed"] is True, warned.stdout
    assert check["message"] == "1 MCP server(s) with no recorded registry (enforcement: warn)"
    project.set_policy(_policy(registry=_allow(served.url)))
    project.audit("registry-evidence-reseed")

    # The printed remedy clears the state it reported.
    remedied = project.run("install", scenario="registry-evidence-remedy")
    assert remedied.returncode == 0, remedied.stdout + remedied.stderr
    assert project.lock()["mcp_registries"] == {_SERVER: served.url}
    cleared, check = project.audit("registry-evidence-cleared")
    assert cleared.returncode == 0, cleared.stdout + cleared.stderr
    assert check["passed"] is True


def test_rows_an_older_apm_carried_over_are_not_evidence(
    tmp_path: Path, apm_binary_path: Path, registries
) -> None:
    served, _other = registries
    project = _Project(tmp_path, apm_binary_path, served)
    project.write_manifest([_SERVER])
    project.set_policy(_policy(registry=_allow(served.url)))
    project.audit("registry-older-writer-seed")
    assert project.run("install", scenario="registry-older-writer-install").returncode == 0

    lock = project.lock()
    lock["apm_version"] = "1.0.0"
    dump_yaml(lock, project.lock_path)
    audited, check = project.audit("registry-older-writer-audit")
    assert audited.returncode == 1, audited.stdout + audited.stderr
    assert "no registry recorded in apm.lock.yaml" in check["details"][0]

    remedied = project.run("install", scenario="registry-older-writer-remedy")
    assert remedied.returncode == 0, remedied.stdout + remedied.stderr
    cleared, check = project.audit("registry-older-writer-cleared")
    assert check["passed"] is True, cleared.stdout


def test_an_unchanged_project_refuses_a_switch_to_a_registry_the_policy_does_not_allow(
    tmp_path: Path, apm_binary_path: Path, registries
) -> None:
    served, other = registries
    project = _Project(tmp_path, apm_binary_path, served)
    project.write_manifest([_SERVER])
    project.set_policy(_policy(registry=_allow(served.url)))
    project.audit("registry-switch-seed")
    assert project.run("install", scenario="registry-switch-install").returncode == 0
    unchanged = project.run("install", scenario="registry-switch-noop")
    assert "No changes" in unchanged.stdout, unchanged.stdout + unchanged.stderr
    before = project.lock_path.read_bytes()

    project.use_registry(other)
    project.env["APM_INSTALL_FAST_PATH"] = "trace"
    refused = project.run("install", scenario="registry-switch-refused")
    output = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode != 0, output
    assert "No changes" not in output
    assert "install fast path: full run (policy checks)" in output
    assert f"registry '{other.url}' (from MCP_REGISTRY_URL) not in allowed" in output
    assert project.lock_path.read_bytes() == before


def test_a_server_another_run_installed_keeps_its_recorded_registry(
    tmp_path: Path, apm_binary_path: Path, registries
) -> None:
    served, other = registries
    project = _Project(tmp_path, apm_binary_path, served)
    first = {"name": _SERVER, "targets": ["copilot"]}
    project.write_manifest([first], targets=("copilot", "claude"))
    installed = project.run("install", scenario="registry-rows-install")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert project.lock()["mcp_registries"] == {_SERVER: served.url}

    second = {"name": _SECOND, "targets": ["claude"]}
    project.write_manifest([first, second], targets=("copilot", "claude"))
    project.use_registry(other)
    narrowed = project.run("install", "--target", "claude", scenario="registry-rows-narrowed")
    assert narrowed.returncode == 0, narrowed.stdout + narrowed.stderr
    assert project.lock()["mcp_registries"] == {_SECOND: other.url, _SERVER: served.url}


def test_a_partly_updated_server_fails_audit_until_every_target_is_updated(
    tmp_path: Path, apm_binary_path: Path, registries
) -> None:
    served, other = registries
    project = _Project(tmp_path, apm_binary_path, served)
    project.write_manifest([_SERVER], targets=("cursor", "claude"))
    installed = project.run("install", scenario="registry-partial-install")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert project.lock()["mcp_registries"] == {_SERVER: served.url}

    project.use_registry(other)
    narrowed = project.run("install", "--target", "claude", scenario="registry-partial-narrowed")
    assert narrowed.returncode == 0, narrowed.stdout + narrowed.stderr
    # Cursor still comes from one registry and Claude from the other: neither alone may pass.
    for name, registry in (("old", served), ("new", other)):
        project.set_policy(_policy(registry=_allow(registry.url)))
        audited, check = project.audit(f"registry-partial-audit-{name}")
        assert audited.returncode == 1, audited.stdout + audited.stderr
        assert "no registry recorded in apm.lock.yaml" in check["details"][0]

    before = project.lock_path.read_bytes()
    frozen = project.run("install", "--frozen", scenario="registry-partial-frozen")
    output = " ".join((frozen.stdout + frozen.stderr).split())
    assert frozen.returncode != 0, output
    assert f"'{_SERVER}' has no registry recorded in apm.lock.yaml" in output
    assert project.lock_path.read_bytes() == before

    full = project.run("install", scenario="registry-partial-full")
    assert full.returncode == 0, full.stdout + full.stderr
    assert project.lock()["mcp_registries"] == {_SERVER: other.url}
    cleared, check = project.audit("registry-partial-cleared")
    assert check["passed"] is True, cleared.stdout
    replayed = project.run("install", "--frozen", scenario="registry-partial-replayed")
    assert replayed.returncode == 0, replayed.stdout + replayed.stderr


def test_audit_ignores_a_broken_saved_registry_when_the_lock_records_one(
    tmp_path: Path, apm_binary_path: Path, registries
) -> None:
    served, _other = registries
    project = _Project(tmp_path, apm_binary_path, served)
    project.write_manifest([_SERVER])
    project.set_policy(_policy(registry=_allow(served.url)))
    project.audit("registry-broken-setting-seed")
    assert project.run("install", scenario="registry-broken-setting-install").returncode == 0

    del project.env["MCP_REGISTRY_URL"]
    config = project.isolated.home / ".apm" / "config.json"
    saved = json.loads(config.read_text(encoding="utf-8")) if config.exists() else {}
    saved["mcp_registry_url"] = "https://registry.example.test:bad"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps(saved), encoding="utf-8")
    audited, check = project.audit("registry-broken-setting-audit")
    assert audited.returncode == 0, audited.stdout + audited.stderr
    assert check["passed"] is True


def test_frozen_install_refuses_a_changed_registry_without_writing_the_lock(
    tmp_path: Path, apm_binary_path: Path, registries
) -> None:
    served, other = registries
    project = _Project(tmp_path, apm_binary_path, served)
    project.write_manifest([_SERVER])
    project.audit("registry-frozen-seed")
    assert project.run("install", scenario="registry-frozen-install").returncode == 0
    before = project.lock_path.read_bytes()

    project.use_registry(other)
    refused = project.run("install", "--frozen", scenario="registry-frozen-refused")
    output = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode != 0, output
    assert f"'{_SERVER}' resolves against registry '{other.url}'" in output, output
    assert f"recorded '{served.url}'" in output
    assert project.lock_path.read_bytes() == before
