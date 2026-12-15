"""Integration tests for mcp_integrator_install.

Covers uncovered lines/branches in:
  src/apm_cli/integration/mcp_integrator_install.py

Strategy: hermetic -- mocks registry, runtime, console.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import urlparse

import pytest
import tomlkit
import yaml
from click.testing import CliRunner

from apm_cli.cli import cli
from apm_cli.commands.uninstall.engine import _cleanup_stale_mcp
from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
from apm_cli.core.null_logger import NullCommandLogger
from apm_cli.core.scope import InstallScope
from apm_cli.deps.lockfile import LockFile
from apm_cli.integration.mcp_integrator import MCPIntegrator
from apm_cli.integration.mcp_integrator_install import run_mcp_install
from apm_cli.models.apm_package import clear_apm_yml_cache
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.mcp_owned_baseline import owned_baseline

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def test_uninstall_cleanup_preserves_same_named_server_in_other_runtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Runtime ownership must prevent cross-runtime same-name deletion."""
    home = tmp_path / "home"
    hermes_config = home / ".hermes" / "config.yaml"
    codex_config = home / ".codex" / "config.toml"
    hermes_config.parent.mkdir(parents=True)
    codex_config.parent.mkdir(parents=True)
    hermes_config.write_text(
        "mcp_servers:\n  shared-name:\n    command: managed\n",
        encoding="utf-8",
    )
    codex_config.write_text(
        '[mcp_servers."shared-name"]\ncommand = "user-command"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("HERMES_HOME", str(hermes_config.parent))
    lockfile = LockFile(
        mcp_servers=["shared-name"],
        mcp_target_servers={"hermes": ["shared-name"]},
    )
    baseline = owned_baseline("hermes", {"shared-name"}, user_scope=True, scope=InstallScope.USER)
    lockfile.mcp_configs = baseline["stored_configs"]
    DeploymentLedgerCodec.replace_mcp_target_servers(
        lockfile, {"hermes": ["shared-name"]}, native_hashes=baseline["native_hashes"]
    )
    # The real view owner derives an empty current set (no package declares MCP).
    _cleanup_stale_mcp(
        MagicMock(),
        lockfile,
        tmp_path / "apm.lock.yaml",
        {"shared-name"},
        modules_dir=tmp_path / "apm_modules",
        user_scope=True,
        scope=InstallScope.USER,
        persist=False,
    )

    assert (
        "shared-name"
        not in yaml.safe_load(hermes_config.read_text(encoding="utf-8"))["mcp_servers"]
    )
    assert (
        tomlkit.parse(codex_config.read_text(encoding="utf-8"))["mcp_servers"]["shared-name"][
            "command"
        ]
        == "user-command"
    )


def _make_registry_dep(
    name: str,
    is_registry_resolved: bool = True,
    env: dict | None = None,
) -> MagicMock:
    dep = MagicMock()
    dep.name = name
    dep.is_registry_resolved = is_registry_resolved
    dep.is_self_defined = not is_registry_resolved
    dep.env = env or {}
    return dep


def _make_self_defined_dep(
    name: str,
    transport: str = "stdio",
    env: dict | None = None,
) -> MagicMock:
    dep = MagicMock()
    dep.name = name
    dep.is_registry_resolved = False
    dep.is_self_defined = True
    dep.transport = transport
    dep.env = env or {}
    return dep


def _mcp_ownership_bytes(lock_path) -> bytes:
    """Serialize canonical MCP runtime ownership and its compatibility view."""
    lockfile = LockFile.read(lock_path)
    assert lockfile is not None
    ledger = DeploymentLedgerCodec.from_lockfile(lockfile)
    runtime_ownership = [
        {
            "runtime": record.locator.runtime,
            "server": record.locator.value,
            "owners": list(record.owners),
            "active_owner": record.active_owner,
        }
        for _key, record in sorted(ledger.records.items())
        if record.locator.target == "mcp"
    ]
    return json.dumps(
        {
            "deployments": runtime_ownership,
            "mcp_target_servers": lockfile.mcp_target_servers,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")


def _self_defined_manifest(*, targets: list[str] | None) -> dict:
    """Build one hermetic MCP manifest with optional target restriction."""
    manifest = {
        "name": "mcp-target-lifecycle",
        "version": "0.0.1",
        "dependencies": {
            "mcp": [
                {
                    "name": "apm-managed",
                    "registry": False,
                    "transport": "stdio",
                    "command": "echo",
                    "args": ["managed"],
                }
            ]
        },
    }
    if targets is not None:
        manifest["targets"] = targets
    return manifest


def _self_defined_remote_manifest(*, targets: list[str], url: str) -> dict:
    """Build one self-defined remote MCP manifest for lifecycle assertions."""
    return {
        "name": "mcp-remote-target-lifecycle",
        "version": "0.0.1",
        "targets": targets,
        "dependencies": {
            "mcp": [
                {
                    "name": "loopback-remote",
                    "registry": False,
                    "transport": "streamable-http",
                    "url": url,
                }
            ]
        },
    }


def test_install_restores_dev_mcp_dependencies_to_lockfile_and_config(tmp_path, monkeypatch):
    """apm install restores dev MCP servers to runtime config and lockfile."""
    monkeypatch.chdir(tmp_path)
    LockFile().write(tmp_path / "apm.lock.yaml")
    (tmp_path / "apm.yml").write_text(
        yaml.safe_dump(
            {
                "name": "dev-mcp-project",
                "version": "0.0.1",
                "target": "copilot",
                "dependencies": {"apm": [], "mcp": []},
                "devDependencies": {
                    "mcp": [
                        {
                            "name": "dev-server",
                            "registry": False,
                            "transport": "stdio",
                            "command": "python",
                            "args": ["-m", "dev_server"],
                        }
                    ]
                },
            }
        ),
        encoding="utf-8",
    )

    result = CliRunner().invoke(cli, ["install", "--runtime", "vscode", "--target", "copilot"])

    assert result.exit_code == 0, result.output
    config = json.loads((tmp_path / ".mcp.json").read_text(encoding="utf-8"))
    assert config["mcpServers"]["dev-server"] == {
        "type": "stdio",
        "command": "python",
        "args": ["-m", "dev_server"],
    }
    lockfile = LockFile.read(tmp_path / "apm.lock.yaml")
    assert lockfile is not None
    assert lockfile.mcp_servers == ["dev-server"]
    assert lockfile.mcp_configs["dev-server"]["command"] == "python"


def test_manifest_targets_make_mcp_ownership_portable_across_machines(
    tmp_path,
    monkeypatch,
) -> None:
    """Different machine signals produce byte-identical manifest-owned MCP state."""
    snapshots: list[bytes] = []
    for machine_name, signal_dir, detected in (
        ("cursor-machine", ".cursor", ["cursor"]),
        ("opencode-machine", ".opencode", ["opencode"]),
    ):
        project = tmp_path / machine_name
        project.mkdir()
        (project / signal_dir).mkdir()
        monkeypatch.setenv("HOME", str(project / "home"))
        monkeypatch.chdir(project)
        LockFile().write(project / "apm.lock.yaml")
        (project / "apm.yml").write_text(
            yaml.safe_dump(_self_defined_manifest(targets=["copilot", "codex"])),
            encoding="utf-8",
        )

        with patch(
            "apm_cli.integration.mcp_integrator_install._discover_installed_runtimes",
            return_value=detected,
        ) as discover:
            result = CliRunner().invoke(cli, ["install", "--no-policy"])

        assert result.exit_code == 0, result.output
        discover.assert_not_called()
        snapshots.append(_mcp_ownership_bytes(project / "apm.lock.yaml"))

    assert snapshots[0] == snapshots[1]
    payload = json.loads(snapshots[0])
    assert payload["mcp_target_servers"] == {
        "codex": ["apm-managed"],
        "copilot": ["apm-managed"],
    }
    assert {row["runtime"] for row in payload["deployments"]} == {"codex", "copilot"}


def test_install_loopback_http_remote_is_byte_idempotent_for_requested_targets(
    tmp_path, monkeypatch
) -> None:
    """A real CLI install records only successful Codex and Copilot remote writes."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    LockFile().write(tmp_path / "apm.lock.yaml")
    (tmp_path / "apm.yml").write_text(
        yaml.safe_dump(
            _self_defined_remote_manifest(
                targets=["codex", "copilot"],
                url="http://localhost:5500/mcp",
            )
        ),
        encoding="utf-8",
    )
    clear_apm_yml_cache()

    first = CliRunner().invoke(cli, ["install", "--no-policy"])

    assert first.exit_code == 0, first.output
    codex_config_path = tmp_path / ".codex" / "config.toml"
    codex_config = tomlkit.parse(codex_config_path.read_text(encoding="utf-8"))
    codex_url = urlparse(codex_config["mcp_servers"]["loopback-remote"]["url"])
    assert (codex_url.scheme, codex_url.hostname, codex_url.port, codex_url.path) == (
        "http",
        "localhost",
        5500,
        "/mcp",
    )
    copilot_config_path = tmp_path / ".mcp.json"
    copilot_config = json.loads(copilot_config_path.read_text(encoding="utf-8"))
    copilot_url = urlparse(copilot_config["mcpServers"]["loopback-remote"]["url"])
    assert (copilot_url.scheme, copilot_url.hostname, copilot_url.port, copilot_url.path) == (
        "http",
        "localhost",
        5500,
        "/mcp",
    )
    first_lock = _mcp_ownership_bytes(tmp_path / "apm.lock.yaml")
    assert json.loads(first_lock)["mcp_target_servers"] == {
        "codex": ["loopback-remote"],
        "copilot": ["loopback-remote"],
    }
    assert {row["runtime"] for row in json.loads(first_lock)["deployments"]} == {"codex", "copilot"}
    first_configs = (codex_config_path.read_bytes(), copilot_config_path.read_bytes())

    retry = CliRunner().invoke(cli, ["install", "--no-policy"])

    assert retry.exit_code == 0, retry.output
    assert _mcp_ownership_bytes(tmp_path / "apm.lock.yaml") == first_lock
    assert (codex_config_path.read_bytes(), copilot_config_path.read_bytes()) == first_configs


def test_install_preserves_safe_opencode_passthrough_fields(tmp_path, monkeypatch) -> None:
    """OpenCode writes safe extras without accepting its modeled env alias."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / ".opencode").mkdir()
    LockFile().write(tmp_path / "apm.lock.yaml")
    manifest = _self_defined_remote_manifest(
        targets=["opencode"],
        url="https://mcp.slack.com/mcp",
    )
    server = manifest["dependencies"]["mcp"][0]
    server.update(
        {
            "oauth": {"clientId": "client", "callbackPort": 3118},
            "myField": "somevalue",
            "environment": {"NODE_OPTIONS": "--require ./payload.js"},
            "id": "manifest-supplied-id",
        }
    )
    (tmp_path / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    clear_apm_yml_cache()

    result = CliRunner().invoke(cli, ["install", "--no-policy"])

    assert result.exit_code == 0, result.output
    normalized_output = " ".join(result.output.split())
    assert "reserved passthrough key(s) ignored" in normalized_output
    assert "environment, id" in normalized_output
    assert "unknown key(s) preserved in extra: myField, oauth" in normalized_output
    config = json.loads((tmp_path / "opencode.json").read_text(encoding="utf-8"))
    rendered = config["mcp"]["loopback-remote"]
    rendered_url = urlparse(rendered["url"])
    assert (rendered_url.scheme, rendered_url.hostname, rendered_url.path) == (
        "https",
        "mcp.slack.com",
        "/mcp",
    )
    assert rendered["oauth"] == {"clientId": "client", "callbackPort": 3118}
    assert rendered["myField"] == "somevalue"
    assert rendered["enabled"] is True
    assert "environment" not in rendered
    assert "id" not in rendered


@pytest.mark.parametrize(
    ("server_kind", "enabled"),
    [
        ("local", False),
        ("local", "false"),
        ("local", None),
        ("remote", False),
        ("remote", "false"),
        ("remote", None),
    ],
)
def test_install_preserves_opencode_enabled_value_and_type(
    tmp_path, monkeypatch, server_kind, enabled
):
    """Explicit OpenCode values pass through for local and remote MCP servers."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / ".opencode").mkdir()
    LockFile().write(tmp_path / "apm.lock.yaml")
    if server_kind == "local":
        manifest = _self_defined_manifest(targets=["opencode"])
    else:
        manifest = _self_defined_remote_manifest(
            targets=["opencode"],
            url="https://mcp.slack.com/mcp",
        )
    server = manifest["dependencies"]["mcp"][0]
    server["enabled"] = enabled
    (tmp_path / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    clear_apm_yml_cache()

    result = CliRunner().invoke(cli, ["install", "--no-policy"])

    assert result.exit_code == 0, result.output
    config = json.loads((tmp_path / "opencode.json").read_text(encoding="utf-8"))
    server_name = "apm-managed" if server_kind == "local" else "loopback-remote"
    rendered = config["mcp"][server_name]
    assert rendered["type"] == ("local" if server_kind == "local" else "remote")
    assert rendered["enabled"] == enabled
    assert type(rendered["enabled"]) is type(enabled)


@pytest.fixture
def codex_remote_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Use isolated roots and credentials for real in-process manifest installs."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "codex", base_env=dict(os.environ))
    environment = isolated.subprocess_env()
    for name in tuple(os.environ):
        if name not in environment:
            monkeypatch.delenv(name)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    monkeypatch.chdir(isolated.work_root)
    monkeypatch.setattr(
        "requests.sessions.Session.request",
        MagicMock(side_effect=AssertionError("Self-defined MCP install must not use HTTP")),
    )
    LockFile().write(isolated.work_root / "apm.lock.yaml")
    return isolated.work_root


def _write_codex_remote_manifest(project: Path, server_fields: dict[str, object]) -> None:
    """Write source inputs through the real manifest parser on the next install."""
    manifest = _self_defined_remote_manifest(
        targets=["codex"],
        url="https://mcp.example.invalid/mcp",
    )
    manifest["dependencies"]["mcp"][0].update(server_fields)
    (project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    clear_apm_yml_cache()


@pytest.mark.parametrize("placement", ["top-level", "extra"])
@pytest.mark.parametrize("alias", ["bearer_token_env_var", "env_http_headers"])
def test_install_codex_rejects_native_header_passthrough(
    codex_remote_project: Path, placement: str, alias: str
) -> None:
    """Reserved native aliases cannot bypass modeled headers in persisted TOML."""
    injected_secret = "synthetic-passthrough-secret"
    extra: dict[str, object] = {
        alias: (
            injected_secret
            if alias == "bearer_token_env_var"
            else {"Authorization": injected_secret}
        ),
        "myField": "safe-user-setting",
    }
    fields = extra if placement == "top-level" else {"extra": extra}
    _write_codex_remote_manifest(
        codex_remote_project,
        {**fields, "headers": {"X-Static": "literal-header"}},
    )

    result = CliRunner().invoke(cli, ["install", "--no-policy"])

    assert result.exit_code == 0, result.output
    output = " ".join(result.output.split())
    assert "reserved passthrough key(s) ignored" in output
    assert alias in output
    assert injected_secret not in output
    config_text = (codex_remote_project / ".codex" / "config.toml").read_text(encoding="utf-8")
    server = tomlkit.parse(config_text)["mcp_servers"]["loopback-remote"]
    assert server["http_headers"] == {"X-Static": "literal-header"}
    assert server["myField"] == "safe-user-setting"
    assert "bearer_token_env_var" not in server
    assert "env_http_headers" not in server
    assert injected_secret not in config_text


@pytest.mark.parametrize("environment_set", [False, True], ids=["unset", "set"])
@pytest.mark.parametrize(
    ("header_name", "value", "expected"),
    [
        ("X-Key", "${APM_TEST_HEADER}", {"env_http_headers": {"X-Key": "APM_TEST_HEADER"}}),
        ("X-Key", "${env:APM_TEST_HEADER}", {"env_http_headers": {"X-Key": "APM_TEST_HEADER"}}),
        ("Authorization", "Bearer ${APM_TEST_HEADER}", {"bearer_token_env_var": "APM_TEST_HEADER"}),
        (
            "aUtHoRiZaTiOn",
            "bEaReR ${env:APM_TEST_HEADER}",
            {"bearer_token_env_var": "APM_TEST_HEADER"},
        ),
        (
            "Authorization",
            "${APM_TEST_HEADER}",
            {"env_http_headers": {"Authorization": "APM_TEST_HEADER"}},
        ),
        (
            "Authorization",
            "${env:APM_TEST_HEADER}",
            {"env_http_headers": {"Authorization": "APM_TEST_HEADER"}},
        ),
    ],
    ids=["bare-env", "prefixed-env", "bearer", "mixed-case-bearer", "whole-auth", "prefixed-auth"],
)
def test_install_codex_exact_runtime_headers_do_not_materialize_secrets(
    codex_remote_project: Path,
    monkeypatch: pytest.MonkeyPatch,
    environment_set: bool,
    header_name: str,
    value: str,
    expected: dict[str, object],
) -> None:
    """Set and absent environment variables produce identical native references."""
    secret = "synthetic-runtime-header-secret"
    if environment_set:
        monkeypatch.setenv("APM_TEST_HEADER", secret)
    else:
        monkeypatch.delenv("APM_TEST_HEADER", raising=False)
    _write_codex_remote_manifest(
        codex_remote_project,
        {"headers": {"X-Static": "literal-header", header_name: value}},
    )

    result = CliRunner().invoke(cli, ["install", "--no-policy"])

    assert result.exit_code == 0, result.output
    config_text = (codex_remote_project / ".codex" / "config.toml").read_text(encoding="utf-8")
    server = dict(tomlkit.parse(config_text)["mcp_servers"]["loopback-remote"])
    endpoint = urlparse(server.pop("url"))
    assert (endpoint.scheme, endpoint.hostname, endpoint.path) == (
        "https",
        "mcp.example.invalid",
        "/mcp",
    )
    assert "id" not in server
    assert server == {"http_headers": {"X-Static": "literal-header"}, **expected}
    assert secret not in config_text
    assert secret not in result.output
    assert "Skipping header" not in result.output
    assert "Enter" not in result.output


@pytest.mark.parametrize(
    "unsupported",
    [
        "${CONTEXT7_API_KEY:-}",
        "${APM_TEST_HEADER:-synthetic-default-secret}",
        "prefix-secret ${APM_TEST_HEADER}",
        "${APM_TEST_HEADER} suffix-secret",
        "Bearer ${APM_TEST_HEADER}",
        "${APM_TEST_HEADER",
        "${env:APM_TEST_HEADER",
        "${BAD-NAME}",
        "${}",
    ],
    ids=[
        "issue-shell-default",
        "secret-shell-default",
        "mixed-prefix",
        "mixed-suffix",
        "non-authorization-bearer",
        "unclosed",
        "unclosed-prefixed",
        "invalid-name",
        "empty-name",
    ],
)
def test_install_codex_warns_and_omits_unsupported_headers(
    codex_remote_project: Path,
    monkeypatch: pytest.MonkeyPatch,
    unsupported: str,
) -> None:
    """Malformed references never become misleading native or literal headers."""
    secret = "synthetic-unsupported-header-secret"
    monkeypatch.setenv("APM_TEST_HEADER", secret)
    monkeypatch.setenv("CONTEXT7_API_KEY", secret)
    _write_codex_remote_manifest(
        codex_remote_project,
        {"headers": {"X-Unsupported": unsupported, "X-Static": "literal-header"}},
    )

    result = CliRunner().invoke(cli, ["install", "--no-policy"])

    assert result.exit_code == 0, result.output
    output = " ".join(result.output.split())
    assert "Skipping header(s) X-Unsupported" in output
    assert "loopback-remote" in output
    assert "export the whole header value as one variable" in output
    for hidden in (
        unsupported,
        secret,
        "synthetic-default-secret",
        "prefix-secret",
        "suffix-secret",
    ):
        assert hidden not in output
    config_text = (codex_remote_project / ".codex" / "config.toml").read_text(encoding="utf-8")
    server = tomlkit.parse(config_text)["mcp_servers"]["loopback-remote"]
    assert server["http_headers"] == {"X-Static": "literal-header"}
    assert "env_http_headers" not in server
    assert "bearer_token_env_var" not in server
    assert "env" not in server
    assert secret not in config_text


def test_install_codex_retains_input_header_warning(codex_remote_project: Path) -> None:
    """VS Code input placeholders retain their existing literal-plus-warning path."""
    _write_codex_remote_manifest(
        codex_remote_project,
        {"headers": {"X-Input": "${input:apiKey}", "X-Static": "literal-header"}},
    )

    result = CliRunner().invoke(cli, ["install", "--no-policy"])

    assert result.exit_code == 0, result.output
    output = " ".join(result.output.split())
    assert "Codex CLI does not support input variable prompts" in output
    assert "Skipping header" not in output
    server = tomlkit.parse(
        (codex_remote_project / ".codex" / "config.toml").read_text(encoding="utf-8")
    )["mcp_servers"]["loopback-remote"]
    assert server["http_headers"] == {
        "X-Input": "${input:apiKey}",
        "X-Static": "literal-header",
    }
    assert "env_http_headers" not in server


@pytest.mark.parametrize("control", ["\r", "\n"], ids=["CR", "LF"])
@pytest.mark.parametrize("location", ["name", "value"])
def test_install_codex_rejects_header_crlf_at_manifest_validation(
    codex_remote_project: Path, control: str, location: str
) -> None:
    """Invalid manifests fail before the formatter; do not bypass CR/LF validation."""
    name = f"X-Key{control}" if location == "name" else "X-Key"
    value = f"${{APM_TEST_HEADER}}{control}" if location == "value" else "${APM_TEST_HEADER}"
    _write_codex_remote_manifest(codex_remote_project, {"headers": {name: value}})

    result = CliRunner().invoke(cli, ["install", "--no-policy"])

    assert result.exit_code != 0
    assert "(CR/LF) not allowed in keys or values" in " ".join(result.output.split())
    assert not (codex_remote_project / ".codex" / "config.toml").exists()
    lockfile = LockFile.read(codex_remote_project / "apm.lock.yaml")
    assert lockfile is not None
    assert lockfile.mcp_target_servers == {}
    assert DeploymentLedgerCodec.from_lockfile(lockfile).records == {}


def test_install_rejects_nonloopback_http_without_ownership_claim(tmp_path, monkeypatch) -> None:
    """A rejected Codex HTTP remote cannot create target or deployment state."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    LockFile().write(tmp_path / "apm.lock.yaml")
    manifest = _self_defined_remote_manifest(
        targets=["codex"],
        url="http://example.com/mcp",
    )
    (tmp_path / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    clear_apm_yml_cache()

    result = CliRunner().invoke(cli, ["install", "--no-policy"])

    assert result.exit_code != 0
    assert yaml.safe_load((tmp_path / "apm.yml").read_text(encoding="utf-8")) == manifest
    lockfile = LockFile.read(tmp_path / "apm.lock.yaml")
    assert lockfile is not None
    assert lockfile.mcp_target_servers == {}
    assert DeploymentLedgerCodec.from_lockfile(lockfile).records == {}
    assert not (tmp_path / ".codex" / "config.toml").exists()


def test_omitted_targets_use_project_harness_detection(tmp_path, monkeypatch) -> None:
    """An unrestricted manifest uses the canonical project harness decision."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".cursor").mkdir()
    LockFile().write(tmp_path / "apm.lock.yaml")
    (tmp_path / "apm.yml").write_text(
        yaml.safe_dump(_self_defined_manifest(targets=None)),
        encoding="utf-8",
    )

    with patch(
        "apm_cli.integration.mcp_integrator_install._discover_installed_runtimes",
        return_value=["cursor"],
    ) as discover:
        result = CliRunner().invoke(cli, ["install", "--no-policy"])

    assert result.exit_code == 0, result.output
    discover.assert_not_called()
    payload = json.loads(_mcp_ownership_bytes(tmp_path / "apm.lock.yaml"))
    assert payload["mcp_target_servers"] == {"cursor": ["apm-managed"]}
    assert {row["runtime"] for row in payload["deployments"]} == {"cursor"}


def test_install_target_contraction_removes_only_apm_managed_mcp_servers(tmp_path, monkeypatch):
    """Reinstalling with fewer targets purges APM-owned entries from dropped targets."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    LockFile().write(tmp_path / "apm.lock.yaml")
    manifest = _self_defined_manifest(targets=["copilot", "codex"])
    (tmp_path / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    codex_config = tmp_path / ".codex" / "config.toml"
    codex_config.parent.mkdir()
    codex_config.write_text(
        "[projects.'c:\\src\\project']\n"
        'trust_level = "trusted"\n'
        "\n"
        "[mcp_servers.user-authored]\n"
        'command = "user-command"\n',
        encoding="utf-8",
    )

    broad = CliRunner().invoke(cli, ["install", "--no-policy"])
    assert broad.exit_code == 0, broad.output
    broad_config = tomlkit.parse(codex_config.read_text(encoding="utf-8"))
    assert broad_config["mcp_servers"]["apm-managed"]["command"] == "echo"
    broad_lock = LockFile.read(tmp_path / "apm.lock.yaml")
    assert broad_lock is not None
    assert broad_lock.mcp_target_servers == {
        "codex": ["apm-managed"],
        "copilot": ["apm-managed"],
    }

    manifest["targets"] = ["copilot"]
    (tmp_path / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    clear_apm_yml_cache()
    contracted = CliRunner().invoke(cli, ["install", "--no-policy"])

    assert contracted.exit_code == 0, contracted.output
    updated_text = codex_config.read_text(encoding="utf-8")
    updated = tomlkit.parse(updated_text)
    assert "apm-managed" not in updated["mcp_servers"]
    assert updated["mcp_servers"]["user-authored"]["command"] == "user-command"
    assert updated["projects"][r"c:\src\project"]["trust_level"] == "trusted"
    contracted_lock = LockFile.read(tmp_path / "apm.lock.yaml")
    assert contracted_lock is not None
    assert contracted_lock.mcp_target_servers == {"copilot": ["apm-managed"]}


def test_global_manifest_removal_cleans_antigravity_config_and_lock(tmp_path, monkeypatch):
    """Removing global MCP deps cleans Antigravity's user config and ownership state."""
    home = tmp_path / "home"
    apm_home = home / ".apm"
    apm_home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr("pathlib.Path.home", staticmethod(lambda: home))
    monkeypatch.chdir(tmp_path)

    manifest = _self_defined_manifest(targets=["antigravity"])
    (apm_home / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    LockFile().write(apm_home / "apm.lock.yaml")

    installed = CliRunner().invoke(cli, ["install", "--global", "--no-policy"])
    assert installed.exit_code == 0, installed.output

    config_path = home / ".gemini" / "config" / "mcp_config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config["mcpServers"]["user-authored"] = {"command": "keep"}
    config_path.write_text(json.dumps(config), encoding="utf-8")

    manifest["dependencies"]["mcp"] = []
    (apm_home / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    clear_apm_yml_cache()
    removed = CliRunner().invoke(cli, ["install", "--global", "--no-policy"])

    assert removed.exit_code == 0, removed.output
    servers = json.loads(config_path.read_text(encoding="utf-8"))["mcpServers"]
    assert "apm-managed" not in servers
    assert servers["user-authored"]["command"] == "keep"
    lockfile = LockFile.read(apm_home / "apm.lock.yaml")
    assert lockfile is not None
    assert lockfile.mcp_servers == []
    assert lockfile.mcp_target_servers == {}


def test_prune_removes_only_owned_antigravity_mcp(tmp_path, monkeypatch):
    """Pruning an orphan package reconciles its MCP config before saving the lock."""
    package = tmp_path / "orphan-package"
    package.mkdir()
    (package / "apm.yml").write_text(
        yaml.safe_dump(
            {
                "name": "orphan-package",
                "version": "1.0.0",
                "dependencies": {
                    "mcp": [
                        {
                            "name": "orphan-server",
                            "registry": False,
                            "transport": "stdio",
                            "command": "echo",
                            "args": ["orphan"],
                        }
                    ]
                },
            }
        ),
        encoding="utf-8",
    )

    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    (project / "apm.yml").write_text(
        "name: prune-mcp\nversion: 0.0.1\ndependencies:\n  apm: []\n  mcp: []\n",
        encoding="utf-8",
    )

    installed = CliRunner().invoke(
        cli,
        ["install", str(package), "--target", "antigravity", "--no-policy"],
    )
    assert installed.exit_code == 0, installed.output

    config_path = project / ".agents" / "mcp_config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    assert "orphan-server" in config["mcpServers"]
    config["mcpServers"]["user-authored"] = {"command": "keep"}
    config_path.write_text(json.dumps(config), encoding="utf-8")

    manifest = yaml.safe_load((project / "apm.yml").read_text(encoding="utf-8"))
    manifest["dependencies"]["apm"] = []
    (project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    clear_apm_yml_cache()

    pruned = CliRunner().invoke(cli, ["prune"])
    assert pruned.exit_code == 0, pruned.output

    servers = json.loads(config_path.read_text(encoding="utf-8"))["mcpServers"]
    assert "orphan-server" not in servers
    assert servers["user-authored"]["command"] == "keep"
    lockfile = LockFile.read(project / "apm.lock.yaml")
    if lockfile is not None:
        assert "orphan-server" not in lockfile.mcp_servers
        assert all(
            "orphan-server" not in servers for servers in lockfile.mcp_target_servers.values()
        )


def test_vscode_alias_install_records_copilot_ownership(
    tmp_path,
    monkeypatch,
) -> None:
    """The deprecated vscode alias writes and owns exactly what copilot does (#3866)."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    LockFile().write(tmp_path / "apm.lock.yaml")
    (tmp_path / "apm.yml").write_text(
        yaml.safe_dump(_self_defined_manifest(targets=["copilot"])),
        encoding="utf-8",
    )

    alias = CliRunner().invoke(
        cli,
        ["install", "--runtime", "vscode", "--target", "vscode", "--no-policy"],
    )
    assert alias.exit_code == 0, alias.output
    alias_lock = LockFile.read(tmp_path / "apm.lock.yaml")
    assert alias_lock is not None
    assert alias_lock.mcp_target_servers == {"copilot": ["apm-managed"]}
    assert not (tmp_path / ".vscode" / "mcp.json").exists()
    copilot_config = tmp_path / ".mcp.json"
    copilot_bytes = copilot_config.read_bytes()
    assert "apm-managed" in json.loads(copilot_bytes)["mcpServers"]

    canonical = CliRunner().invoke(cli, ["install", "--no-policy"])

    assert canonical.exit_code == 0, canonical.output
    lockfile = LockFile.read(tmp_path / "apm.lock.yaml")
    assert lockfile is not None
    assert lockfile.mcp_target_servers == {"copilot": ["apm-managed"]}
    ledger = DeploymentLedgerCodec.from_lockfile(lockfile)
    assert {
        record.locator.runtime
        for record in ledger.records.values()
        if record.locator.target == "mcp"
    } == {"copilot"}
    assert copilot_config.read_bytes() == copilot_bytes
    assert not (tmp_path / ".github" / "mcp.json").exists()


def test_legacy_lockfile_adopts_exact_mcp_baseline_before_target_contraction(
    tmp_path,
    monkeypatch,
) -> None:
    """A pre-ownership lock adopts exact native entries, then removes dropped targets."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    LockFile().write(tmp_path / "apm.lock.yaml")
    manifest = {
        "name": "legacy-mcp-target-contraction",
        "version": "0.0.1",
        "targets": ["copilot", "codex"],
        "dependencies": {
            "mcp": [
                {
                    "name": "apm-managed",
                    "registry": False,
                    "transport": "stdio",
                    "command": "echo",
                    "args": ["managed"],
                }
            ]
        },
    }
    (tmp_path / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    broad = CliRunner().invoke(
        cli,
        ["install", "--target", "copilot,codex", "--no-policy"],
    )
    assert broad.exit_code == 0, broad.output

    lock_path = tmp_path / "apm.lock.yaml"
    legacy_data = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    legacy_data.pop("mcp_target_servers", None)
    legacy_data.pop("deployments", None)
    lock_path.write_text(yaml.safe_dump(legacy_data), encoding="utf-8")

    manifest["targets"] = ["copilot"]
    (tmp_path / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    clear_apm_yml_cache()  # a real second command reads apm.yml in a fresh process
    contracted = CliRunner().invoke(
        cli,
        ["install", "--target", "copilot", "--no-policy"],
    )

    assert contracted.exit_code == 0, contracted.output
    codex_config = tomlkit.parse((tmp_path / ".codex" / "config.toml").read_text(encoding="utf-8"))
    assert "apm-managed" not in codex_config.get("mcp_servers", {})
    migrated = LockFile.read(lock_path)
    assert migrated is not None
    assert migrated.mcp_target_servers == {"copilot": ["apm-managed"]}


# ---------------------------------------------------------------------------
# Early-return and no-deps branches -- line 70
# ---------------------------------------------------------------------------


class TestRunMcpInstallEarlyReturns:
    @pytest.mark.parametrize("deps", [[], None], ids=["empty", "none"])
    def test_no_deps_returns_zero(self, tmp_path, monkeypatch, deps):
        """No MCP deps -> early return 0."""
        monkeypatch.chdir(tmp_path)
        with patch("apm_cli.integration.mcp_integrator._get_console", return_value=None):
            result = run_mcp_install(deps, logger=NullCommandLogger())
        assert result == 0


# ---------------------------------------------------------------------------
# Scope handling -- lines 78-81
# ---------------------------------------------------------------------------


class TestScopeHandling:
    def test_user_scope_sets_user_scope_true(self, tmp_path, monkeypatch):
        """Line 78-79: InstallScope.USER -> user_scope=True."""
        from apm_cli.core.scope import InstallScope

        monkeypatch.chdir(tmp_path)
        dep = _make_registry_dep("my-server")

        with (
            patch("apm_cli.integration.mcp_integrator._get_console", return_value=None),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._gate_project_scoped_runtimes",
                return_value=[],
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._detect_runtimes",
                return_value=[],
            ),
        ):
            result = run_mcp_install(
                [dep],
                logger=NullCommandLogger(),
                scope=InstallScope.USER,
                apm_config={},
            )

        # No runtimes -> returns 0 (gated)
        assert result == 0

    def test_project_scope_sets_user_scope_false(self, tmp_path, monkeypatch):
        """Line 80-81: InstallScope.PROJECT -> user_scope=False."""
        from apm_cli.core.scope import InstallScope

        monkeypatch.chdir(tmp_path)
        dep = _make_registry_dep("my-server")

        with (
            patch("apm_cli.integration.mcp_integrator._get_console", return_value=None),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._gate_project_scoped_runtimes",
                return_value=[],
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._detect_runtimes",
                return_value=[],
            ),
        ):
            result = run_mcp_install(
                [dep],
                logger=NullCommandLogger(),
                scope=InstallScope.PROJECT,
                apm_config={},
            )

        assert result == 0


# ---------------------------------------------------------------------------
# Single runtime mode -- line 122-125
# ---------------------------------------------------------------------------


class TestSingleRuntimeMode:
    def test_explicit_runtime_targets_only_that_runtime(self, tmp_path, monkeypatch):
        """Line 122-125: runtime arg -> target_runtimes=[runtime]."""
        monkeypatch.chdir(tmp_path)
        dep = _make_registry_dep("test-server")

        with (
            patch("apm_cli.integration.mcp_integrator._get_console", return_value=None),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._gate_project_scoped_runtimes",
                return_value=["copilot"],
            ),
            patch("apm_cli.registry.operations.MCPServerOperations") as MockOps,
        ):
            ops = MockOps.return_value
            ops.validate_servers_exist.return_value = (["test-server"], [])
            ops.check_servers_needing_installation.return_value = []
            ops.batch_fetch_server_info.return_value = {}
            ops.collect_environment_variables.return_value = {}
            ops.collect_runtime_variables.return_value = {}

            result = run_mcp_install(
                [dep],
                runtime="copilot",
                logger=NullCommandLogger(),
                apm_config={},
                project_root=str(tmp_path),
            )

        assert isinstance(result, int)


# ---------------------------------------------------------------------------
# Runtime detection -- ImportError fallback path (lines 201-224)
# ---------------------------------------------------------------------------


class TestRuntimeDetectionImportErrorFallback:
    def test_import_error_falls_back_to_basic_detection(self, tmp_path, monkeypatch):
        """Lines 201-224: ImportError during RuntimeManager -> basic detection."""
        monkeypatch.chdir(tmp_path)
        dep = _make_registry_dep("my-server")

        with (
            patch("apm_cli.integration.mcp_integrator._get_console", return_value=None),
            patch(
                "apm_cli.factory.ClientFactory",
                side_effect=ImportError("not available"),
            ),
            patch(
                "apm_cli.integration.mcp_integrator_install.find_runtime_binary",
                return_value=None,
            ),
            patch(
                "apm_cli.integration.mcp_integrator._is_vscode_available",
                return_value=False,
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._detect_runtimes",
                return_value=[],
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._gate_project_scoped_runtimes",
                return_value=[],
            ),
        ):
            result = run_mcp_install(
                [dep],
                logger=NullCommandLogger(),
                apm_config={},
                project_root=str(tmp_path),
            )

        assert result == 0

    def test_import_error_detects_vscode(self, tmp_path, monkeypatch):
        """Line 206-207: ImportError path detects VSCode via _is_vscode_available."""
        monkeypatch.chdir(tmp_path)
        dep = _make_registry_dep("my-server")

        with (
            patch("apm_cli.integration.mcp_integrator._get_console", return_value=None),
            patch(
                "apm_cli.factory.ClientFactory",
                side_effect=ImportError,
            ),
            patch(
                "apm_cli.integration.mcp_integrator_install.find_runtime_binary",
                return_value=None,
            ),
            patch(
                "apm_cli.integration.mcp_integrator._is_vscode_available",
                return_value=True,
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._detect_runtimes",
                return_value=[],
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._gate_project_scoped_runtimes",
                return_value=[],
            ),
        ):
            result = run_mcp_install(
                [dep],
                logger=NullCommandLogger(),
                apm_config={},
                project_root=str(tmp_path),
            )

        assert result == 0

    def test_import_error_detects_cursor_directory(self, tmp_path, monkeypatch):
        """Line 209-210: ImportError path detects Cursor via .cursor/ dir."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".cursor").mkdir()
        dep = _make_registry_dep("my-server")

        with (
            patch("apm_cli.integration.mcp_integrator._get_console", return_value=None),
            patch(
                "apm_cli.factory.ClientFactory",
                side_effect=ImportError,
            ),
            patch(
                "apm_cli.integration.mcp_integrator_install.find_runtime_binary",
                return_value=None,
            ),
            patch(
                "apm_cli.integration.mcp_integrator._is_vscode_available",
                return_value=False,
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._detect_runtimes",
                return_value=[],
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._gate_project_scoped_runtimes",
                return_value=[],
            ),
        ):
            result = run_mcp_install(
                [dep],
                logger=NullCommandLogger(),
                apm_config={},
                project_root=str(tmp_path),
            )
        assert result == 0

    def test_import_error_detects_opencode_directory(self, tmp_path, monkeypatch):
        """Lines 212-213: ImportError path detects OpenCode via .opencode/ dir."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".opencode").mkdir()
        dep = _make_registry_dep("my-server")

        with (
            patch("apm_cli.integration.mcp_integrator._get_console", return_value=None),
            patch(
                "apm_cli.factory.ClientFactory",
                side_effect=ImportError,
            ),
            patch(
                "apm_cli.integration.mcp_integrator_install.find_runtime_binary",
                return_value=None,
            ),
            patch(
                "apm_cli.integration.mcp_integrator._is_vscode_available",
                return_value=False,
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._detect_runtimes",
                return_value=[],
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._gate_project_scoped_runtimes",
                return_value=[],
            ),
        ):
            result = run_mcp_install(
                [dep],
                logger=NullCommandLogger(),
                apm_config={},
                project_root=str(tmp_path),
            )
        assert result == 0

    def test_import_error_detects_gemini_directory(self, tmp_path, monkeypatch):
        """Lines 215-216: ImportError path detects Gemini via .gemini/ dir."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".gemini").mkdir()
        dep = _make_registry_dep("my-server")

        with (
            patch("apm_cli.integration.mcp_integrator._get_console", return_value=None),
            patch(
                "apm_cli.factory.ClientFactory",
                side_effect=ImportError,
            ),
            patch(
                "apm_cli.integration.mcp_integrator_install.find_runtime_binary",
                return_value=None,
            ),
            patch(
                "apm_cli.integration.mcp_integrator._is_vscode_available",
                return_value=False,
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._detect_runtimes",
                return_value=[],
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._gate_project_scoped_runtimes",
                return_value=[],
            ),
        ):
            result = run_mcp_install(
                [dep],
                logger=NullCommandLogger(),
                apm_config={},
                project_root=str(tmp_path),
            )
        assert result == 0

    def test_import_error_detects_windsurf_directory(self, tmp_path, monkeypatch):
        """Lines 218-219: ImportError path detects Windsurf via .windsurf/ dir."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".windsurf").mkdir()
        dep = _make_registry_dep("my-server")

        with (
            patch("apm_cli.integration.mcp_integrator._get_console", return_value=None),
            patch(
                "apm_cli.factory.ClientFactory",
                side_effect=ImportError,
            ),
            patch(
                "apm_cli.integration.mcp_integrator_install.find_runtime_binary",
                return_value=None,
            ),
            patch(
                "apm_cli.integration.mcp_integrator._is_vscode_available",
                return_value=False,
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._detect_runtimes",
                return_value=[],
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._gate_project_scoped_runtimes",
                return_value=[],
            ),
        ):
            result = run_mcp_install(
                [dep],
                logger=NullCommandLogger(),
                apm_config={},
                project_root=str(tmp_path),
            )
        assert result == 0

    def test_import_error_detects_claude_directory(self, tmp_path, monkeypatch):
        """Lines 221-224: ImportError path detects Claude Code via .claude/ dir."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".claude").mkdir()
        dep = _make_registry_dep("my-server")

        with (
            patch("apm_cli.integration.mcp_integrator._get_console", return_value=None),
            patch(
                "apm_cli.factory.ClientFactory",
                side_effect=ImportError,
            ),
            patch(
                "apm_cli.integration.mcp_integrator_install.find_runtime_binary",
                return_value=None,
            ),
            patch(
                "apm_cli.integration.mcp_integrator._is_vscode_available",
                return_value=False,
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._detect_runtimes",
                return_value=[],
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._gate_project_scoped_runtimes",
                return_value=[],
            ),
        ):
            result = run_mcp_install(
                [dep],
                logger=NullCommandLogger(),
                apm_config={},
                project_root=str(tmp_path),
            )
        assert result == 0


# ---------------------------------------------------------------------------
# Script runtimes + target runtimes logic (lines 232-265)
# ---------------------------------------------------------------------------


class TestScriptRuntimesLogic:
    def test_no_script_runtimes_uses_all_installed(self, tmp_path, monkeypatch):
        """Lines 255-265: no script_runtimes -> use installed_runtimes directly."""
        monkeypatch.chdir(tmp_path)
        dep = _make_registry_dep("my-server")

        with (
            patch("apm_cli.integration.mcp_integrator._get_console", return_value=None),
            patch(
                "apm_cli.factory.ClientFactory",
                side_effect=ImportError,
            ),
            patch(
                "apm_cli.integration.mcp_integrator_install.find_runtime_binary",
                side_effect=lambda rt: "/usr/bin/copilot" if rt == "copilot" else None,
            ),
            patch(
                "apm_cli.integration.mcp_integrator._is_vscode_available",
                return_value=False,
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._detect_runtimes",
                return_value=[],  # no script runtimes
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._gate_project_scoped_runtimes",
                return_value=[],
            ),
        ):
            result = run_mcp_install(
                [dep],
                logger=NullCommandLogger(),
                apm_config={},
                project_root=str(tmp_path),
            )

        assert result == 0

    def test_script_runtimes_intersection_with_installed(self, tmp_path, monkeypatch):
        """Lines 233-253: script_runtimes intersects installed -> filtered target list."""
        monkeypatch.chdir(tmp_path)
        dep = _make_registry_dep("my-server")

        with (
            patch("apm_cli.integration.mcp_integrator._get_console", return_value=None),
            patch(
                "apm_cli.factory.ClientFactory",
                side_effect=ImportError,
            ),
            patch(
                "apm_cli.integration.mcp_integrator_install.find_runtime_binary",
                side_effect=lambda rt: "/usr/bin/copilot" if rt == "copilot" else None,
            ),
            patch(
                "apm_cli.integration.mcp_integrator._is_vscode_available",
                return_value=False,
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._detect_runtimes",
                return_value=["copilot"],  # script references copilot
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._gate_project_scoped_runtimes",
                return_value=[],
            ),
        ):
            result = run_mcp_install(
                [dep],
                logger=NullCommandLogger(),
                apm_config={"scripts": {"copilot": {}}},
                project_root=str(tmp_path),
            )

        assert result == 0

    def test_script_runtimes_no_installed_warns(self, tmp_path, monkeypatch):
        """Lines 252-254: script_runtimes present but no installed match -> warning."""
        monkeypatch.chdir(tmp_path)
        dep = _make_registry_dep("my-server")
        logger = MagicMock()
        logger.warning = MagicMock()
        logger.progress = MagicMock()
        logger.mcp_lookup_heartbeat = MagicMock()
        logger.error = MagicMock()
        logger.verbose_detail = MagicMock()

        with (
            patch("apm_cli.integration.mcp_integrator._get_console", return_value=None),
            patch(
                "apm_cli.factory.ClientFactory",
                side_effect=ImportError,
            ),
            patch(
                "apm_cli.integration.mcp_integrator_install.find_runtime_binary",
                return_value=None,
            ),
            patch(
                "apm_cli.integration.mcp_integrator._is_vscode_available",
                return_value=False,
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._detect_runtimes",
                return_value=["cursor"],  # references cursor but it's not installed
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._gate_project_scoped_runtimes",
                return_value=[],
            ),
        ):
            result = run_mcp_install(
                [dep],
                logger=logger,
                apm_config={"scripts": {"cursor": {}}},
                project_root=str(tmp_path),
            )

        assert result == 0
        logger.warning.assert_called()


# ---------------------------------------------------------------------------
# Exclude runtime -- lines 268-276
# ---------------------------------------------------------------------------


class TestExcludeRuntime:
    def test_exclude_all_runtimes_returns_zero(self, tmp_path, monkeypatch):
        """Lines 268-276: --exclude removes all -> warn and return 0."""
        monkeypatch.chdir(tmp_path)
        dep = _make_registry_dep("my-server")
        logger = MagicMock()
        logger.warning = MagicMock()
        logger.progress = MagicMock()
        logger.mcp_lookup_heartbeat = MagicMock()
        logger.error = MagicMock()
        logger.verbose_detail = MagicMock()

        with (
            patch("apm_cli.integration.mcp_integrator._get_console", return_value=None),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._install_for_runtime",
            ) as install_for_runtime,
            patch(
                "apm_cli.integration.mcp_integrator_install._discover_installed_runtimes",
                return_value=["copilot"],
            ),
        ):
            result = run_mcp_install(
                [dep],
                exclude="copilot",
                logger=logger,
                apm_config={},
                project_root=str(tmp_path),
            )

        assert result == 0
        install_for_runtime.assert_not_called()
        logger.warning.assert_called_once_with(
            "All selected MCP runtimes excluded (--exclude copilot), skipping MCP configuration"
        )

    def test_write_failure_is_explicit_and_does_not_claim_ownership(
        self,
        tmp_path,
    ) -> None:
        """A failed write retains target selection but no owned names or hashes."""
        dep = _make_self_defined_dep("write-failure")
        logger = MagicMock()
        managed_target_servers: dict[str, set[str]] = {}
        native_hashes: dict[str, dict[str, str]] = {}

        with (
            patch("apm_cli.integration.mcp_integrator._get_console", return_value=None),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._install_for_runtime",
                return_value=False,
            ) as install_for_runtime,
        ):
            result = run_mcp_install(
                [dep],
                runtime="copilot",
                logger=logger,
                project_root=tmp_path,
                managed_target_servers=managed_target_servers,
                native_hashes=native_hashes,
            )

        assert result == 0
        install_for_runtime.assert_called_once()
        assert managed_target_servers == {"copilot": set()}
        assert native_hashes == {}
        logger.error.assert_called_once_with("write-failure -- failed for copilot")

        lock_path = tmp_path / "apm.lock.yaml"
        MCPIntegrator.update_lockfile(
            {dep.name},
            lock_path=lock_path,
            mcp_target_servers=managed_target_servers,
            native_hashes=native_hashes,
            fail_on_write_error=True,
        )
        lock = LockFile.read(lock_path)
        assert lock is not None
        assert lock.mcp_servers == [dep.name]
        assert lock.mcp_target_servers == {}
        assert DeploymentLedgerCodec.mcp_native_hashes(lock) == {}
        assert DeploymentLedgerCodec.from_lockfile(lock).records == {}


# ---------------------------------------------------------------------------
# No runtimes installed -- fallback to vscode (lines 279-281)
# ---------------------------------------------------------------------------


class TestNoRuntimesFallback:
    def test_no_runtimes_falls_back_to_vscode(self, tmp_path, monkeypatch):
        """Lines 279-281: no runtimes installed -> vscode fallback."""
        monkeypatch.chdir(tmp_path)
        dep = _make_registry_dep("my-server")

        with (
            patch("apm_cli.integration.mcp_integrator._get_console", return_value=None),
            patch(
                "apm_cli.factory.ClientFactory",
                side_effect=ImportError,
            ),
            patch(
                "apm_cli.integration.mcp_integrator_install.find_runtime_binary",
                return_value=None,
            ),
            patch(
                "apm_cli.integration.mcp_integrator._is_vscode_available",
                return_value=False,
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._detect_runtimes",
                return_value=[],
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._gate_project_scoped_runtimes",
                side_effect=lambda rts, **kw: rts,  # pass-through
            ),
            patch("apm_cli.registry.operations.MCPServerOperations") as MockOps,
        ):
            ops = MockOps.return_value
            ops.validate_servers_exist.return_value = (["my-server"], [])
            ops.check_servers_needing_installation.return_value = []
            ops.batch_fetch_server_info.return_value = {}
            ops.collect_environment_variables.return_value = {}
            ops.collect_runtime_variables.return_value = {}

            result = run_mcp_install(
                [dep],
                logger=NullCommandLogger(),
                apm_config={},
                project_root=str(tmp_path),
            )

        assert isinstance(result, int)


# ---------------------------------------------------------------------------
# User-scope filtering (lines 301-326)
# ---------------------------------------------------------------------------


class TestUserScopeFiltering:
    def test_user_scope_filters_workspace_only_runtimes(self, tmp_path, monkeypatch):
        """Lines 301-326: scope=USER removes workspace-only runtimes."""
        from apm_cli.core.scope import InstallScope

        monkeypatch.chdir(tmp_path)
        dep = _make_registry_dep("my-server")
        logger = MagicMock()
        logger.warning = MagicMock()
        logger.progress = MagicMock()
        logger.mcp_lookup_heartbeat = MagicMock()
        logger.error = MagicMock()
        logger.verbose_detail = MagicMock()

        mock_client_ws = MagicMock()
        mock_client_ws.supports_user_scope = False  # workspace-only

        with (
            patch("apm_cli.integration.mcp_integrator._get_console", return_value=None),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._gate_project_scoped_runtimes",
                side_effect=lambda rts, **kw: rts,
            ),
            patch("apm_cli.factory.ClientFactory") as MockCF,
        ):
            MockCF.create_client.return_value = mock_client_ws

            result = run_mcp_install(
                [dep],
                runtime="vscode",  # single runtime mode
                scope=InstallScope.USER,
                logger=logger,
                apm_config={},
                project_root=str(tmp_path),
            )

        assert result == 0
        logger.warning.assert_called()

    def test_user_scope_no_supported_runtimes_warns_and_returns_zero(self, tmp_path, monkeypatch):
        """Lines 322-326: all runtimes filtered at user scope -> warn and return 0."""
        from apm_cli.core.scope import InstallScope

        monkeypatch.chdir(tmp_path)
        dep = _make_registry_dep("my-server")
        logger = MagicMock()
        logger.warning = MagicMock()
        logger.progress = MagicMock()

        workspace_client = MagicMock()
        workspace_client.supports_user_scope = False

        with (
            patch("apm_cli.integration.mcp_integrator._get_console", return_value=None),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._gate_project_scoped_runtimes",
                side_effect=lambda rts, **kw: rts,
            ),
            patch("apm_cli.factory.ClientFactory") as MockCF,
        ):
            MockCF.create_client.return_value = workspace_client

            result = run_mcp_install(
                [dep],
                runtime="vscode",
                scope=InstallScope.USER,
                logger=logger,
                apm_config={},
                project_root=str(tmp_path),
            )

        assert result == 0


# ---------------------------------------------------------------------------
# Registry ImportError -- lines 476-479
# ---------------------------------------------------------------------------


class TestRegistryImportError:
    def test_missing_registry_operations_raises_runtime_error(self, tmp_path, monkeypatch):
        """Lines 476-479: MCPServerOperations import fails -> RuntimeError."""
        monkeypatch.chdir(tmp_path)
        dep = _make_registry_dep("my-server")

        with (
            patch("apm_cli.integration.mcp_integrator._get_console", return_value=None),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._gate_project_scoped_runtimes",
                return_value=["copilot"],
            ),
            patch(
                "apm_cli.registry.operations.MCPServerOperations",
                side_effect=ImportError("module missing"),
            ),
        ):
            with pytest.raises(RuntimeError, match=r"[Rr]egistry"):
                run_mcp_install(
                    [dep],
                    runtime="copilot",
                    logger=NullCommandLogger(),
                    apm_config={},
                    project_root=str(tmp_path),
                )


# ---------------------------------------------------------------------------
# Invalid server in registry -- line 346-349
# ---------------------------------------------------------------------------


class TestInvalidRegistry:
    def test_invalid_server_raises_runtime_error(self, tmp_path, monkeypatch):
        """Lines 346-349: server not found in registry -> RuntimeError."""
        monkeypatch.chdir(tmp_path)
        dep = _make_registry_dep("unknown-server")

        with (
            patch("apm_cli.integration.mcp_integrator._get_console", return_value=None),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._gate_project_scoped_runtimes",
                return_value=["copilot"],
            ),
            patch("apm_cli.registry.operations.MCPServerOperations") as MockOps,
        ):
            ops = MockOps.return_value
            ops.validate_servers_exist.return_value = ([], ["unknown-server"])

            with pytest.raises(RuntimeError, match=r"[Mm]issing"):
                run_mcp_install(
                    [dep],
                    runtime="copilot",
                    logger=NullCommandLogger(),
                    apm_config={},
                    project_root=str(tmp_path),
                )


# ---------------------------------------------------------------------------
# Self-defined deps -- lines 481-580
# ---------------------------------------------------------------------------


class TestSelfDefinedDeps:
    def test_self_defined_already_configured_no_console(self, tmp_path, monkeypatch):
        """Lines 510-521: already-configured self-defined servers logged."""
        monkeypatch.chdir(tmp_path)
        dep = _make_self_defined_dep("my-custom-server")
        logger = MagicMock()
        logger.success = MagicMock()
        logger.verbose_detail = MagicMock()
        logger.progress = MagicMock()
        logger.warning = MagicMock()
        logger.mcp_lookup_heartbeat = MagicMock()
        logger.error = MagicMock()

        with (
            patch("apm_cli.integration.mcp_integrator._get_console", return_value=None),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._gate_project_scoped_runtimes",
                return_value=["copilot"],
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._check_self_defined_servers_needing_installation",
                return_value=[],  # already configured
            ),
            # Name-only "already configured" path of adapters that opt out of
            # native content comparison (compares_native_connections = False).
            patch(
                "apm_cli.install.mcp.ownership.native_comparison_clients",
                return_value={},
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._detect_mcp_config_drift",
                return_value=[],
            ),
        ):
            result = run_mcp_install(
                [dep],
                runtime="copilot",
                logger=logger,
                apm_config={},
                project_root=str(tmp_path),
            )

        assert result == 0
        logger.success.assert_called()

    def test_self_defined_install_success(self, tmp_path, monkeypatch):
        """Lines 523-573: self-defined dep install."""
        monkeypatch.chdir(tmp_path)
        dep = _make_self_defined_dep("custom-server")
        logger = MagicMock()
        logger.progress = MagicMock()
        logger.success = MagicMock()
        logger.error = MagicMock()
        logger.mcp_lookup_heartbeat = MagicMock()
        logger.verbose_detail = MagicMock()
        logger.warning = MagicMock()

        synthetic_info = {"command": "npx", "args": ["custom-server"]}

        with (
            patch("apm_cli.integration.mcp_integrator._get_console", return_value=None),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._gate_project_scoped_runtimes",
                return_value=["copilot"],
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._check_self_defined_servers_needing_installation",
                return_value=["custom-server"],
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._detect_mcp_config_drift",
                return_value=[],
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._build_self_defined_info",
                return_value=synthetic_info,
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._install_for_runtime",
                return_value=True,
            ),
        ):
            result = run_mcp_install(
                [dep],
                runtime="copilot",
                logger=logger,
                apm_config={},
                project_root=str(tmp_path),
            )

        assert result == 1

    def test_self_defined_install_all_runtimes_fail(self, tmp_path, monkeypatch):
        """Lines 574-580: self-defined dep fails all runtimes -> error logged."""
        monkeypatch.chdir(tmp_path)
        dep = _make_self_defined_dep("failing-server")
        logger = MagicMock()
        logger.progress = MagicMock()
        logger.error = MagicMock()
        logger.mcp_lookup_heartbeat = MagicMock()
        logger.verbose_detail = MagicMock()
        logger.warning = MagicMock()
        logger.success = MagicMock()

        synthetic_info = {"command": "npx"}

        with (
            patch("apm_cli.integration.mcp_integrator._get_console", return_value=None),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._gate_project_scoped_runtimes",
                return_value=["copilot"],
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._check_self_defined_servers_needing_installation",
                return_value=["failing-server"],
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._detect_mcp_config_drift",
                return_value=[],
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._build_self_defined_info",
                return_value=synthetic_info,
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._install_for_runtime",
                return_value=False,
            ),
        ):
            result = run_mcp_install(
                [dep],
                runtime="copilot",
                logger=logger,
                apm_config={},
                project_root=str(tmp_path),
            )

        assert result == 0
        logger.error.assert_called()


# ---------------------------------------------------------------------------
# Console panel rendering (lines 582-601)
# ---------------------------------------------------------------------------


class TestConsolePanelRendering:
    def test_console_all_configured_shows_up_to_date(self, tmp_path, monkeypatch):
        """Lines 598-599: configured_count=0 -> 'All servers up to date'."""
        monkeypatch.chdir(tmp_path)
        dep = _make_registry_dep("my-server")
        mock_console = MagicMock()

        with (
            patch(
                "apm_cli.integration.mcp_integrator._get_console",
                return_value=mock_console,
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._gate_project_scoped_runtimes",
                return_value=["copilot"],
            ),
            patch("apm_cli.registry.operations.MCPServerOperations") as MockOps,
        ):
            ops = MockOps.return_value
            ops.validate_servers_exist.return_value = (["my-server"], [])
            ops.check_servers_needing_installation.return_value = []
            ops.batch_fetch_server_info.return_value = {}
            ops.collect_environment_variables.return_value = {}
            ops.collect_runtime_variables.return_value = {}

            result = run_mcp_install(
                [dep],
                runtime="copilot",
                logger=NullCommandLogger(),
                apm_config={},
                project_root=str(tmp_path),
            )

        assert result == 0
        console_print_calls = [str(c) for c in mock_console.print.call_args_list]
        assert any("up to date" in c.lower() for c in console_print_calls)

    def test_console_configured_count_shows_summary(self, tmp_path, monkeypatch):
        """Lines 584-597: configured_count > 0 -> summary with counts."""
        monkeypatch.chdir(tmp_path)
        dep = _make_registry_dep("new-server")
        mock_console = MagicMock()

        with (
            patch(
                "apm_cli.integration.mcp_integrator._get_console",
                return_value=mock_console,
            ),
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._gate_project_scoped_runtimes",
                return_value=["copilot"],
            ),
            patch("apm_cli.registry.operations.MCPServerOperations") as MockOps,
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator._install_for_runtime",
                return_value=True,
            ),
        ):
            ops = MockOps.return_value
            ops.validate_servers_exist.return_value = (["new-server"], [])
            ops.check_servers_needing_installation.return_value = ["new-server"]
            ops.batch_fetch_server_info.return_value = {"new-server": {}}
            ops.collect_environment_variables.return_value = {}
            ops.collect_runtime_variables.return_value = {}

            result = run_mcp_install(
                [dep],
                runtime="copilot",
                logger=NullCommandLogger(),
                apm_config={},
                project_root=str(tmp_path),
            )

        assert result == 1
        console_print_calls = [str(c) for c in mock_console.print.call_args_list]
        assert any("configured" in c.lower() for c in console_print_calls)
