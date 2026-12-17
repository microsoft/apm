"""Tests for conservative legacy MCP ownership adoption."""

import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from apm_cli.adapters.client.claude import ClaudeClientAdapter
from apm_cli.adapters.client.codex import CodexClientAdapter
from apm_cli.install.errors import RequiredIntegrationError
from apm_cli.install.mcp.ownership import (
    NativeMcpConnectionState,
    adopt_legacy_mcp_target_servers,
    compare_native_mcp_connection,
    mcp_native_hash,
    migrate_legacy_project_target_servers,
    project_mcp_cleanup_reachable,
    require_removable_mcp_connections,
)
from apm_cli.integration.mcp_integrator import MCPIntegrator
from apm_cli.models.dependency.mcp import MCPDependency

pytestmark = pytest.mark.component

ManagedClaude = tuple[ClaudeClientAdapter, dict, dict]


@pytest.fixture
def managed_claude(tmp_path: Path) -> ManagedClaude:
    """Use real model rendering and native reads for the ownership decision."""
    client = ClaudeClientAdapter(project_root=tmp_path)
    stored = {
        "name": "managed",
        "registry": False,
        "transport": "stdio",
        "command": "python",
        "args": ["-m", "fixture_server"],
        "env": {"KEEP": "value"},
    }
    native = client.render_server_config(
        MCPIntegrator._build_self_defined_info(MCPDependency.from_dict(stored))
    )
    native.update(cwd="/fixture-cwd", oauthAccount={"accountUuid": "keep"})
    return client, stored, native


def _compare_managed_claude(
    client: ClaudeClientAdapter,
    stored: dict | None,
    native: dict,
    requested: dict | None,
    *,
    managed: bool = True,
) -> NativeMcpConnectionState:
    path = Path(client.get_config_path())
    path.write_text(json.dumps({"mcpServers": {"managed": native}}), encoding="utf-8")
    before = path.read_bytes()
    info = (
        MCPIntegrator._build_self_defined_info(MCPDependency.from_dict(requested))
        if requested is not None
        else None
    )
    result = compare_native_mcp_connection(
        client, "managed", requested_info=info, stored_config=stored, managed=managed
    )
    assert path.read_bytes() == before
    return result


def _remote_request() -> dict:
    return {
        "name": "managed",
        "registry": False,
        "transport": "http",
        "url": "https://example.invalid/mcp",
    }


@pytest.mark.parametrize("update", [False, True])
def test_native_only_cwd_keeps_verified_managed_state(
    managed_claude: ManagedClaude, update: bool
) -> None:
    client, stored, native = managed_claude
    requested = _remote_request() if update else deepcopy(stored)
    before = deepcopy((native, stored, requested))
    result = _compare_managed_claude(client, stored, native, requested)
    expected = (
        NativeMcpConnectionState.UPDATE_MANAGED
        if update
        else NativeMcpConnectionState.MATCHING_MANAGED
    )
    assert result is expected
    assert (native, stored, requested) == before


def test_removal_reads_one_snapshot_without_reusing_it_on_later_calls(
    managed_claude: ManagedClaude,
) -> None:
    client, stored, native = managed_claude
    native.pop("cwd")
    path = Path(client.get_config_path())
    path.write_text(
        json.dumps({"mcpServers": {"managed": native, "second": native}}), encoding="utf-8"
    )
    baselines = {"managed": stored, "second": {**stored, "name": "second"}}
    with patch.object(client, "get_current_config", wraps=client.get_current_config) as read:
        require_removable_mcp_connections(client, set(baselines), baselines)
        assert read.call_count == 1
        edited = {**native, "command": "personal"}
        path.write_text(
            json.dumps({"mcpServers": {"managed": native, "second": edited}}), encoding="utf-8"
        )
        before = path.read_bytes()
        with pytest.raises(RequiredIntegrationError, match="second"):
            require_removable_mcp_connections(client, set(baselines), baselines)
        assert read.call_count == 2
    assert path.read_bytes() == before


def test_explicit_empty_snapshot_is_not_replaced_by_a_native_read(
    managed_claude: ManagedClaude,
) -> None:
    client, stored, native = managed_claude
    _compare_managed_claude(client, stored, native, stored)
    with patch.object(client, "get_current_config", wraps=client.get_current_config) as read:
        state = compare_native_mcp_connection(
            client,
            "managed",
            requested_info=None,
            stored_config=stored,
            managed=True,
            existing_configs={},
        )
    read.assert_not_called()
    assert state is NativeMcpConnectionState.ABSENT


@pytest.mark.parametrize("native_cwd", ["/declared", "/edited", None])
def test_declared_cwd_remains_part_of_baseline(
    managed_claude: ManagedClaude, native_cwd: str | None
) -> None:
    client, stored, native = managed_claude
    stored["cwd"] = "/declared"
    if native_cwd is None:
        native.pop("cwd")
    else:
        native["cwd"] = native_cwd
    expected = (
        NativeMcpConnectionState.UPDATE_MANAGED
        if native_cwd == "/declared"
        else NativeMcpConnectionState.CONFLICT
    )
    assert _compare_managed_claude(client, stored, native, _remote_request()) is expected


def test_declared_cwd_can_be_updated_from_a_verified_baseline(
    managed_claude: ManagedClaude,
) -> None:
    client, stored, native = managed_claude
    stored["cwd"] = native["cwd"]
    requested = {**stored, "cwd": "/replacement"}
    result = _compare_managed_claude(client, stored, native, requested)
    assert result is NativeMcpConnectionState.UPDATE_MANAGED


@pytest.mark.parametrize("same", [False, True])
def test_request_cannot_acquire_native_only_cwd(managed_claude: ManagedClaude, same: bool) -> None:
    client, stored, native = managed_claude
    requested = {**stored, "cwd": "/fixture-cwd" if same else "/replacement"}
    expected = (
        NativeMcpConnectionState.MATCHING_FOREIGN if same else NativeMcpConnectionState.CONFLICT
    )
    assert _compare_managed_claude(client, stored, native, requested) is expected


@pytest.mark.parametrize("request_kind", ["repeat", "changed", "exact-native"])
def test_foreign_cwd_never_reaches_projection(
    managed_claude: ManagedClaude, request_kind: str
) -> None:
    client, stored, native = managed_claude
    requested = _remote_request() if request_kind == "changed" else dict(stored)
    if request_kind == "exact-native":
        requested["cwd"] = native["cwd"]
    with patch.object(
        client, "project_managed_server_config", wraps=client.project_managed_server_config
    ) as projection:
        result = _compare_managed_claude(client, stored, native, requested, managed=False)
    projection.assert_not_called()
    expected = (
        NativeMcpConnectionState.MATCHING_FOREIGN
        if request_kind == "exact-native"
        else NativeMcpConnectionState.CONFLICT
    )
    assert result is expected


@pytest.mark.parametrize("baseline_kind", ["missing", "invalid", "registry"])
def test_unverified_baseline_never_reaches_projection(
    managed_claude: ManagedClaude, baseline_kind: str
) -> None:
    client, stored, native = managed_claude
    baseline = {
        "missing": None,
        "invalid": {**stored, "cwd": 42},
        "registry": {"name": "managed"},
    }[baseline_kind]
    with patch.object(
        client, "project_managed_server_config", wraps=client.project_managed_server_config
    ) as projection:
        result = _compare_managed_claude(client, baseline, native, _remote_request())
    projection.assert_not_called()
    assert result is NativeMcpConnectionState.CONFLICT


def test_removal_never_projects_native_only_cwd(managed_claude: ManagedClaude) -> None:
    client, stored, native = managed_claude
    with patch.object(
        client, "project_managed_server_config", wraps=client.project_managed_server_config
    ) as projection:
        assert (
            _compare_managed_claude(client, stored, native, None)
            is NativeMcpConnectionState.CONFLICT
        )
        path = Path(client.get_config_path())
        before = path.read_bytes()
        with pytest.raises(RequiredIntegrationError, match="managed baseline"):
            require_removable_mcp_connections(client, {"managed"}, {"managed": stored})
    projection.assert_not_called()
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("command", "personal"),
        ("args", ["personal"]),
        ("env", {"KEEP": "edited"}),
        ("url", "https://personal.invalid/mcp"),
        ("headers", {"X-Personal": "value"}),
        ("extra-key", {"keep": True}),
    ],
)
def test_projection_keeps_other_native_drift_visible(
    managed_claude: ManagedClaude, key: str, value: object
) -> None:
    client, stored, native = managed_claude
    native[key] = value
    assert (
        _compare_managed_claude(client, stored, native, _remote_request())
        is NativeMcpConnectionState.CONFLICT
    )


def test_failed_projected_baseline_does_not_project_foreign_matching(
    managed_claude: ManagedClaude,
) -> None:
    client, stored, native = managed_claude
    native["command"] = "personal"
    requested = {**stored, "command": "personal"}
    assert (
        _compare_managed_claude(client, stored, native, requested)
        is NativeMcpConnectionState.CONFLICT
    )


@pytest.mark.parametrize(
    "cwd",
    [None, True, 1, [], {}, "", " \t", "bad\x00path", "../other", r"..\other", "%2e%2e/other"],
)
def test_invalid_native_cwd_stays_a_conflict(managed_claude: ManagedClaude, cwd: object) -> None:
    client, stored, native = managed_claude
    native["cwd"] = cwd
    assert (
        _compare_managed_claude(client, stored, native, _remote_request())
        is NativeMcpConnectionState.CONFLICT
    )


def test_legacy_vscode_ownership_migrates_to_active_copilot_runtime() -> None:
    target_servers = {
        "vscode": {"managed", "shared"},
        "copilot": {"existing", "shared"},
    }

    migrate_legacy_project_target_servers(
        target_servers,
        active_runtimes={"copilot", "codex"},
        user_scope=False,
    )

    assert target_servers == {
        "copilot": {"existing", "managed", "shared"},
    }


@pytest.mark.parametrize(
    ("active_runtimes", "user_scope"),
    [
        ({"vscode"}, False),
        ({"copilot"}, True),
    ],
)
def test_legacy_vscode_ownership_stays_for_native_or_user_scope(
    active_runtimes: set[str],
    user_scope: bool,
) -> None:
    target_servers = {"vscode": {"managed"}}

    migrate_legacy_project_target_servers(
        target_servers,
        active_runtimes=active_runtimes,
        user_scope=user_scope,
    )

    assert target_servers == {"vscode": {"managed"}}


@pytest.mark.parametrize(
    ("native_config", "expected"),
    [
        ({"command": "echo", "args": ["managed"]}, {"codex": {"managed"}}),
        ({"command": "user-edited", "args": ["managed"]}, {}),
    ],
)
def test_legacy_adoption_requires_exact_native_baseline(
    tmp_path,
    native_config,
    expected,
) -> None:
    """User-edited native entries are never guessed to be APM-owned."""
    client = SimpleNamespace(
        mcp_servers_key="mcp_servers",
        get_current_config=lambda: {"mcp_servers": {"managed": native_config}},
        render_server_config=lambda _info: {
            "command": "echo",
            "args": ["managed"],
        },
    )
    stored = {
        "managed": {
            "name": "managed",
            "registry": False,
            "transport": "stdio",
            "command": "echo",
            "args": ["managed"],
        }
    }
    with (
        patch("apm_cli.factory.ClientFactory.supported_clients", return_value=["codex"]),
        patch("apm_cli.factory.ClientFactory.create_client", return_value=client),
    ):
        adopted = adopt_legacy_mcp_target_servers(
            server_names={"managed"},
            stored_configs=stored,
            project_root=tmp_path,
            user_scope=False,
        )

    assert adopted == expected


@pytest.mark.parametrize(
    ("command", "enabled", "expected"),
    [
        (["echo", "managed"], True, {"opencode": {"managed"}}),
        (["user-edited", "managed"], True, {}),
        (["echo", "managed"], 1, {}),
    ],
)
def test_legacy_adoption_compares_native_opencode_entries(
    tmp_path, command, enabled, expected
) -> None:
    """OpenCode baselines use the ``mcp`` entry shape APM writes."""
    config = tmp_path / ".config" / "opencode" / "opencode.json"
    config.parent.mkdir(parents=True)
    entry = {"type": "local", "enabled": enabled, "command": command}
    config.write_text(json.dumps({"mcp": {"managed": entry}}), encoding="utf-8")
    stored = {
        "managed": {
            "name": "managed",
            "registry": False,
            "transport": "stdio",
            "command": "echo",
            "args": ["managed"],
        }
    }
    with (
        patch.object(Path, "home", return_value=tmp_path),
        patch("apm_cli.factory.ClientFactory.supported_clients", return_value=["opencode"]),
    ):
        adopted = adopt_legacy_mcp_target_servers(
            server_names={"managed"},
            stored_configs=stored,
            project_root=tmp_path,
            user_scope=True,
        )

    assert adopted == expected


def test_legacy_adoption_inspects_intellij_obsolete_config(tmp_path) -> None:
    """Exact legacy IntelliJ entries may be adopted for path migration."""
    baseline = {"command": "echo", "args": ["managed"]}
    client = SimpleNamespace(
        target_name="intellij",
        mcp_servers_key="servers",
        get_current_config=lambda: {"servers": {}},
        get_legacy_current_config=lambda: {"servers": {"managed": baseline}},
        render_server_config=lambda _info: baseline,
    )
    stored = {
        "managed": {
            "name": "managed",
            "registry": False,
            "transport": "stdio",
            "command": "echo",
            "args": ["managed"],
        }
    }
    with (
        patch("apm_cli.factory.ClientFactory.supported_clients", return_value=["intellij"]),
        patch("apm_cli.factory.ClientFactory.create_client", return_value=client),
    ):
        adopted = adopt_legacy_mcp_target_servers(
            server_names={"managed"},
            stored_configs=stored,
            project_root=tmp_path,
            user_scope=False,
        )

    assert adopted == {"intellij": {"managed"}}


# --- Claude entries expanded by releases before #3252 -----------------------

_EXPANDED_STORED = {
    "name": "managed",
    "registry": False,
    "transport": "stdio",
    "command": "uvx",
    "args": ["fixture-server", "--token=${OWN_TOKEN}"],
    "env": {"TOKEN": "${OWN_TOKEN}", "MODE": "${OWN_MODE:-safe}", "STATIC": "debug"},
}


def _expanded_native(client: ClaudeClientAdapter, value: str) -> dict:
    """Render the declaration, then expand ${OWN_TOKEN} like earlier releases did."""
    rendered = client.render_server_config(
        MCPIntegrator._build_self_defined_info(MCPDependency.from_dict(_EXPANDED_STORED))
    )
    return json.loads(json.dumps(rendered).replace("${OWN_TOKEN}", value))


def test_expanded_entry_from_earlier_release_is_managed(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("OWN_TOKEN", "own-sentinel")
    client = ClaudeClientAdapter(project_root=tmp_path)
    native = _expanded_native(client, "own-sentinel")

    result = _compare_managed_claude(client, _EXPANDED_STORED, native, _EXPANDED_STORED)

    assert result is NativeMcpConnectionState.UPDATE_MANAGED


@pytest.mark.parametrize("environment_value", [None, "rotated-sentinel"])
def test_expanded_entry_without_proof_is_a_conflict(
    tmp_path, monkeypatch, environment_value: str | None
) -> None:
    monkeypatch.delenv("OWN_TOKEN", raising=False)
    if environment_value is not None:
        monkeypatch.setenv("OWN_TOKEN", environment_value)
    client = ClaudeClientAdapter(project_root=tmp_path)
    native = _expanded_native(client, "own-sentinel")

    result = _compare_managed_claude(client, _EXPANDED_STORED, native, _EXPANDED_STORED)

    assert result is NativeMcpConnectionState.CONFLICT


def test_recorded_write_hash_proves_expanded_entry(tmp_path, monkeypatch) -> None:
    from apm_cli.install.mcp.ownership import mcp_native_hash

    monkeypatch.delenv("OWN_TOKEN", raising=False)
    client = ClaudeClientAdapter(project_root=tmp_path)
    native = _expanded_native(client, "typed-at-a-prompt")
    Path(client.get_config_path()).write_text(
        json.dumps({"mcpServers": {"managed": native}}), encoding="utf-8"
    )

    result = compare_native_mcp_connection(
        client,
        "managed",
        requested_info=MCPIntegrator._build_self_defined_info(
            MCPDependency.from_dict(_EXPANDED_STORED)
        ),
        stored_config=_EXPANDED_STORED,
        managed=True,
        native_hash=mcp_native_hash(native),
    )

    assert result is NativeMcpConnectionState.UPDATE_MANAGED


def test_unmanaged_expanded_entry_is_never_adopted(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("OWN_TOKEN", "own-sentinel")
    client = ClaudeClientAdapter(project_root=tmp_path)
    native = _expanded_native(client, "own-sentinel")

    result = _compare_managed_claude(
        client, _EXPANDED_STORED, native, _EXPANDED_STORED, managed=False
    )

    assert result is NativeMcpConnectionState.CONFLICT


def test_user_scope_expanded_entry_is_not_migrated(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("OWN_TOKEN", "own-sentinel")
    project = ClaudeClientAdapter(project_root=tmp_path)
    expected = project.render_server_config(
        MCPIntegrator._build_self_defined_info(MCPDependency.from_dict(_EXPANDED_STORED))
    )
    native = _expanded_native(project, "own-sentinel")

    assert project.matches_legacy_managed_server_config(native, expected) is True
    assert (
        ClaudeClientAdapter(user_scope=True).matches_legacy_managed_server_config(native, expected)
        is False
    )


_FORWARDED_STDIO = {
    "name": "managed",
    "registry": False,
    "transport": "stdio",
    "command": "python",
    "args": ["-m", "fixture_server"],
    "env": {"MY_TOKEN": "${MY_TOKEN}"},
}


def _compare_codex(
    tmp_path: Path,
    written_value: str,
    recorded_value: str | None = None,
    *,
    user_scope: bool = False,
) -> NativeMcpConnectionState:
    """Compare a Codex entry the older formatter wrote with its current rendering.

    ``recorded_value`` simulates the lockfile fingerprint of the earlier write.
    """
    client = CodexClientAdapter(project_root=tmp_path, user_scope=user_scope)
    requested = MCPIntegrator._build_self_defined_info(MCPDependency.from_dict(_FORWARDED_STDIO))
    native = deepcopy(client.render_server_config(requested))
    native.pop("env_vars")
    native["env"] = {"MY_TOKEN": written_value}
    native_hash = None
    if recorded_value is not None:
        native_hash = mcp_native_hash({**native, "env": {"MY_TOKEN": recorded_value}})
    return compare_native_mcp_connection(
        client,
        "managed",
        requested_info=requested,
        stored_config=_FORWARDED_STDIO,
        managed=True,
        existing_configs={"managed": native},
        native_hash=native_hash,
    )


def test_codex_entry_with_recorded_write_upgrades_after_variable_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MY_TOKEN", "rotated-value")
    state = _compare_codex(tmp_path, "previous-value", recorded_value="previous-value")
    assert state is NativeMcpConnectionState.UPDATE_MANAGED


def test_codex_entry_edited_after_recorded_write_stays_a_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MY_TOKEN", "resolved-value")
    state = _compare_codex(tmp_path, "resolved-value", recorded_value="previous-value")
    assert state is NativeMcpConnectionState.CONFLICT


@pytest.mark.parametrize("written_value", ["${MY_TOKEN}", "resolved-value"])
def test_codex_entry_from_older_formatter_upgrades_as_managed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, written_value: str
) -> None:
    monkeypatch.setenv("MY_TOKEN", "resolved-value")
    assert _compare_codex(tmp_path, written_value) is NativeMcpConnectionState.UPDATE_MANAGED


def test_codex_entry_with_manual_edit_stays_a_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MY_TOKEN", "resolved-value")
    assert _compare_codex(tmp_path, "edited-by-hand") is NativeMcpConnectionState.CONFLICT


@pytest.mark.parametrize("written_value", ["${MY_TOKEN}", "resolved-value"])
def test_codex_user_scope_entry_from_older_formatter_upgrades_to_forwarding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, written_value: str
) -> None:
    """#5773: user scope now forwards by name, so an earlier resolved entry upgrades."""
    monkeypatch.setenv("MY_TOKEN", "resolved-value")
    state = _compare_codex(tmp_path, written_value, user_scope=True)
    assert state is NativeMcpConnectionState.UPDATE_MANAGED


def test_codex_expanded_env_names_lists_forwarded_names_stored_as_values(
    tmp_path: Path,
) -> None:
    client = CodexClientAdapter(project_root=tmp_path)
    requested = {"env_vars": ["A", "B"], "env": {}}
    assert client.expanded_env_names({"env": {"A": "x", "C": "y"}}, requested) == ["A"]
    assert client.expanded_env_names({"command": "x"}, requested) == []
    assert client.expanded_env_names(None, requested) == []
    # A stored reference never held a secret, so it needs no rotation note.
    stored_refs = {"env": {"A": "${A}", "B": "${env:B}"}}
    assert client.expanded_env_names(stored_refs, requested) == []


@pytest.mark.parametrize(
    ("dir_exists", "runtime_scoped", "expected"),
    [(True, False, True), (False, True, True), (False, False, False)],
)
def test_project_cleanup_reachability_follows_opt_in_dir_or_ledger_scope(
    tmp_path: Path, dir_exists: bool, runtime_scoped: bool, expected: bool
) -> None:
    """#3664: ledger-scoped cleanup survives an opt-in directory pruned by uninstall."""
    if dir_exists:
        (tmp_path / ".claude").mkdir()
    assert (
        project_mcp_cleanup_reachable(tmp_path, ".claude", runtime_scoped=runtime_scoped)
        is expected
    )


@pytest.mark.parametrize("runtime", ["claude", None])
def test_remove_stale_cleans_recorded_claude_server_without_claude_dir(
    tmp_path: Path, runtime: str | None
) -> None:
    """Only ledger-scoped cleanup may reach .mcp.json once .claude/ is gone."""
    stored = {"name": "managed", "registry": False, "transport": "stdio", "command": "npx"}
    client = ClaudeClientAdapter(project_root=tmp_path)
    native = client.render_server_config(
        MCPIntegrator._build_self_defined_info(MCPDependency.from_dict(stored))
    )
    config = tmp_path / ".mcp.json"
    user_entry = {"command": "user-server"}
    config.write_text(
        json.dumps({"mcpServers": {"managed": native, "mine": user_entry}}), encoding="utf-8"
    )
    MCPIntegrator.remove_stale(
        {"managed"},
        runtime=runtime,
        project_root=tmp_path,
        stored_configs={"managed": stored},
    )
    servers = json.loads(config.read_text(encoding="utf-8"))["mcpServers"]
    assert ("managed" in servers) is (runtime is None)
    assert servers["mine"] == user_entry


def test_native_comparison_distinguishes_json_types():
    """True vs 1 (and 1 vs 1.0) are different native values, never "already configured"."""
    from apm_cli.adapters.client.base import MCPClientAdapter

    assert MCPClientAdapter.json_identical({"enabled": True}, {"enabled": True})
    assert not MCPClientAdapter.json_identical({"enabled": True}, {"enabled": 1})
    assert not MCPClientAdapter.json_identical({"timeout": 1}, {"timeout": 1.0})
    assert MCPClientAdapter.json_identical({"a": 1, "b": 2}, {"b": 2, "a": 1})


def _recorded_user_claude(tmp_path, monkeypatch, *, recorded_hash: bool, registry: bool = False):
    """A self-defined server APM wrote to ~/.claude.json, as the lockfile records it."""
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.deps.lockfile import LockFile

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    stored = {"name": "srv", "registry": False, "transport": "stdio", "command": "srv-bin"}
    if registry:
        stored = {"name": "srv"}
    client = ClaudeClientAdapter(project_root=tmp_path / "project", user_scope=True)
    native = {"type": "stdio", "command": "srv-bin"}
    path = Path(client.get_config_path())
    path.write_text(json.dumps({"mcpServers": {"srv": native}}), encoding="utf-8")
    lock = LockFile()
    lock.mcp_servers = ["srv"]
    lock.mcp_configs = {"srv": stored}
    hashes = {"claude": {"srv": mcp_native_hash(client.managed_server_config(native))}}
    DeploymentLedgerCodec.replace_mcp_target_servers(
        lock, {"claude": ["srv"]}, native_hashes=hashes if recorded_hash else {}
    )
    return lock, path


def _edited_entries(lock, tmp_path):
    from apm_cli.install.mcp.native_entry import edited_recorded_native_mcp_entries

    return edited_recorded_native_mcp_entries(
        lock, ["claude"], project_root=tmp_path / "project", user_scope=True
    )


def test_a_hand_edited_recorded_user_claude_entry_is_reported(tmp_path, monkeypatch) -> None:
    """#4757: an edit to a recorded ~/.claude.json entry is named with its file; read-only."""
    lock, path = _recorded_user_claude(tmp_path, monkeypatch, recorded_hash=True)
    assert _edited_entries(lock, tmp_path) == []

    path.write_text(json.dumps({"mcpServers": {"srv": {"command": "personal"}}}), encoding="utf-8")
    before = path.read_bytes()

    assert _edited_entries(lock, tmp_path) == [("srv", "claude", path.absolute().as_posix())]
    assert path.read_bytes() == before


def test_a_recorded_entry_without_a_fingerprint_is_not_reported(tmp_path, monkeypatch) -> None:
    """Without a recorded fingerprint there is nothing APM recorded to compare against."""
    lock, path = _recorded_user_claude(tmp_path, monkeypatch, recorded_hash=False)
    path.write_text(json.dumps({"mcpServers": {"srv": {"command": "personal"}}}), encoding="utf-8")
    before = path.read_bytes()

    assert _edited_entries(lock, tmp_path) == []
    assert path.read_bytes() == before


def test_a_hand_edited_user_entry_advises_the_user_scope_install(tmp_path, monkeypatch) -> None:
    """The audit remedy for a user-scope entry runs the user-scope install."""
    from apm_cli.policy.ci_checks import _edited_native_mcp_entries

    lock, path = _recorded_user_claude(tmp_path, monkeypatch, recorded_hash=True)
    path.write_text(json.dumps({"mcpServers": {"srv": {"command": "personal"}}}), encoding="utf-8")
    before = path.read_bytes()

    (check,) = _edited_native_mcp_entries(
        tmp_path / "project", lock, [SimpleNamespace(name="claude")], user_scope=True
    )

    assert check.name == "native-mcp-drift" and not check.passed
    assert "then run 'apm install -g'" in check.message, check.message
    assert check.details == [
        f"MCP server 'srv' in {path.absolute().as_posix()} (claude): the entry differs "
        "from what APM recorded writing"
    ]
    assert path.read_bytes() == before


def test_an_edited_registry_entry_is_not_compared(tmp_path, monkeypatch) -> None:
    """A registry render needs its payload to verify a --frozen heal, so audit never guesses."""
    lock, path = _recorded_user_claude(tmp_path, monkeypatch, recorded_hash=True, registry=True)
    path.write_text(json.dumps({"mcpServers": {"srv": {"command": "personal"}}}), encoding="utf-8")
    before = path.read_bytes()

    assert _edited_entries(lock, tmp_path) == []
    assert path.read_bytes() == before


def _moved_codex_entry(tmp_path, native_command: str):
    """A ``${CLAUDE_PLUGIN_ROOT}`` Codex server recorded at an old clone, now in a moved one."""
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.deps.lockfile import LockFile

    project = tmp_path / "project"
    (project / ".codex").mkdir(parents=True)
    root = (project / "apm_modules" / "o" / "pkg").as_posix()
    stored = {
        "name": "srv",
        "registry": False,
        "transport": "stdio",
        "command": "${CLAUDE_PLUGIN_ROOT}/bin/srv",
    }
    client = CodexClientAdapter(project_root=project)
    recorded = {"command": f"{tmp_path.as_posix()}/old/apm_modules/o/pkg/bin/srv", "args": []}
    client.update_config({"srv": {"command": native_command, "args": []}})
    lock = LockFile()
    lock.mcp_servers = ["srv"]
    lock.mcp_configs = {"srv": stored}
    hashes = {"codex": {"srv": mcp_native_hash(client.managed_server_config(recorded))}}
    DeploymentLedgerCodec.replace_mcp_target_servers(lock, {"codex": ["srv"]}, native_hashes=hashes)
    return lock, project, root, Path(client.get_config_path())


@pytest.mark.parametrize(
    ("command", "reported"),
    [("{root}/bin/srv", False), ("/usr/bin/personal", True)],
    ids=["frozen-rewrite-after-move", "hand-edit"],
)
def test_a_frozen_rewrite_after_a_project_move_is_not_a_hand_edit(
    tmp_path, command, reported
) -> None:
    """--frozen renders ${CLAUDE_PLUGIN_ROOT} at the moved package root but keeps the old
    fingerprint; audit binds the same root, so only a real edit is reported."""
    from apm_cli.install.mcp.native_entry import edited_recorded_native_mcp_entries

    root = (tmp_path / "project" / "apm_modules" / "o" / "pkg").as_posix()
    # --frozen substitutes the root in its native spelling (backslashes on Windows).
    lock, project, root, path = _moved_codex_entry(tmp_path, command.format(root=Path(root)))
    before = path.read_bytes()

    edited = edited_recorded_native_mcp_entries(
        lock, ["codex"], project_root=project, user_scope=False, plugin_roots={"srv": root}
    )

    assert [name for name, _, _ in edited] == (["srv"] if reported else [])
    assert path.read_bytes() == before


def test_a_replay_backed_audit_binds_the_live_package_root(tmp_path) -> None:
    """A cold-cache audit reads declarations from its scratch replay, but compares the
    native entry --frozen wrote at the live (moved) package root, so it is not an edit."""
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.install.audit_replay import PreparedCiAuditReplay
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.policy.ci_checks import _edited_native_mcp_entries, _native_mcp_plugin_roots

    stored = {
        "name": "root-srv",
        "registry": False,
        "transport": "stdio",
        "command": "${CLAUDE_PLUGIN_ROOT}/bin/srv",
    }
    project = tmp_path / "project"
    (project / ".codex").mkdir(parents=True)
    (project / "apm.yml").write_text(
        "name: proj\nversion: 1.0.0\ntargets: [codex]\ndependencies:\n  apm: [acme/srv]\n",
        encoding="utf-8",
    )
    scratch = tmp_path / "scratch" / "apm_modules"
    (scratch / "acme" / "srv").mkdir(parents=True)
    (scratch / "acme" / "srv" / "apm.yml").write_text(
        json.dumps({"name": "srv", "version": "1.0.0", "dependencies": {"mcp": [stored]}}),
        encoding="utf-8",
    )
    lock = LockFile.from_yaml(
        "lockfile_version: '1'\ndependencies:\n  - repo_url: acme/srv\n    host: github.com\n"
        "    resolved_commit: 0123456789abcdef0123456789abcdef01234567\n    depth: 1\n"
    )
    lock.mcp_servers = ["root-srv"]
    lock.mcp_configs = {"root-srv": stored}
    live = (project / "apm_modules" / "acme" / "srv").resolve()
    client = CodexClientAdapter(project_root=project)
    recorded = {"command": f"{tmp_path.as_posix()}/old/apm_modules/acme/srv/bin/srv", "args": []}
    hashes = {"codex": {"root-srv": mcp_native_hash(client.managed_server_config(recorded))}}
    DeploymentLedgerCodec.replace_mcp_target_servers(
        lock, {"codex": ["root-srv"]}, native_hashes=hashes
    )
    replay = PreparedCiAuditReplay(
        scratch_root=scratch.parent,
        modules_root=scratch,
        lockfile_path=project / "apm.lock.yaml",
        tracked_files=None,
        targets=(),
    )
    manifest = APMPackage.from_apm_yml(project / "apm.yml")

    config = Path(client.get_config_path())

    def audit(command: str) -> tuple:
        client.update_config({"root-srv": {"command": command, "args": []}})
        before = config.read_bytes()
        found = _edited_native_mcp_entries(
            project,
            lock,
            [SimpleNamespace(name="codex")],
            user_scope=False,
            plugin_roots=lambda: _native_mcp_plugin_roots(
                project, manifest, lock, prepared_replay=replay, no_policy=True
            ),
        )
        assert config.read_bytes() == before, "audit never writes the native config"
        return found

    # --frozen substitutes the root in its native spelling (backslashes on Windows).
    assert audit(f"{live}/bin/srv") == ()
    (check,) = audit("/usr/bin/personal")
    assert check.name == "native-mcp-drift" and not check.passed
    assert "'root-srv'" in check.details[0]


_ADOPTED = {
    "name": "managed",
    "registry": False,
    "transport": "stdio",
    "command": "npx",
    "args": ["-y", "pkg", "."],
}


@pytest.mark.parametrize(
    ("managed", "native_type", "expected"),
    [
        (False, "absent", NativeMcpConnectionState.MATCHING_FOREIGN),
        (False, None, NativeMcpConnectionState.CONFLICT),
        (True, "absent", NativeMcpConnectionState.CONFLICT),
    ],
    ids=["unowned-absent", "unowned-null", "owned-absent"],
)
def test_only_an_unowned_entry_may_omit_claude_s_stdio_type(
    tmp_path: Path, managed: bool, native_type: object, expected: NativeMcpConnectionState
) -> None:
    """A user's Claude command entry without ``type`` is the connection APM renders with
    ``type: stdio`` (#5478); an explicit null, or an entry APM owns, compares as written."""
    client = ClaudeClientAdapter(project_root=tmp_path)
    native = client.render_server_config(
        MCPIntegrator._build_self_defined_info(MCPDependency.from_dict(_ADOPTED))
    )
    assert native.pop("type") == "stdio"
    if native_type != "absent":
        native["type"] = native_type

    result = _compare_managed_claude(client, _ADOPTED, native, _ADOPTED, managed=managed)

    assert result is expected
    written = json.loads(Path(client.get_config_path()).read_text(encoding="utf-8"))
    assert written["mcpServers"]["managed"] == native


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ({}, NativeMcpConnectionState.MATCHING_FOREIGN),
        ({"id": "registry-uuid"}, NativeMcpConnectionState.CONFLICT),
        ({"env": {"KEEP": "value"}}, NativeMcpConnectionState.CONFLICT),
        ({"env": None}, NativeMcpConnectionState.CONFLICT),
    ],
    ids=["absent-id-empty-env", "present-id", "non-empty-env", "null-env"],
)
def test_a_copilot_user_entry_omits_only_apm_s_id_and_an_empty_env(
    tmp_path: Path, monkeypatch, extra: dict, expected: NativeMcpConnectionState
) -> None:
    """The entry ``copilot mcp add`` writes (``env: {}``, no APM ``id``) is the unowned
    connection APM renders at user scope (#5478); a present id or a set or null env
    compares as written."""
    from apm_cli.adapters.client.copilot import CopilotClientAdapter

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    client = CopilotClientAdapter(project_root=tmp_path, user_scope=True)
    Path(client.get_config_path()).parent.mkdir(parents=True, exist_ok=True)
    native = {"type": "local", "command": "npx", "args": ["-y", "pkg", "."], "tools": ["*"]}
    native.update({"env": {}, **extra})

    result = _compare_managed_claude(client, _ADOPTED, native, _ADOPTED, managed=False)

    assert result is expected
    written = json.loads(Path(client.get_config_path()).read_text(encoding="utf-8"))
    assert written["mcpServers"]["managed"] == native


@pytest.mark.parametrize("module_name", ["cursor", "gemini", "kiro"])
def test_an_adapter_never_inherits_copilot_s_user_scope_defaults(
    tmp_path: Path, monkeypatch, module_name: str
) -> None:
    """Cursor, Gemini and Kiro subclass the Copilot adapter but declare no unowned defaults:
    their own rendered entry stays matching at user scope (QL: keyed by target AND scope)."""
    import importlib

    from apm_cli.adapters.client.copilot import CopilotClientAdapter

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    module = importlib.import_module(f"apm_cli.adapters.client.{module_name}")
    (adapter,) = [
        cls
        for cls in vars(module).values()
        if isinstance(cls, type)
        and issubclass(cls, CopilotClientAdapter)
        and cls.__module__ == module.__name__
    ]
    client = adapter(project_root=tmp_path, user_scope=True)
    Path(client.get_config_path()).parent.mkdir(parents=True, exist_ok=True)
    native = client.render_server_config(
        MCPIntegrator._build_self_defined_info(MCPDependency.from_dict(_ADOPTED))
    )

    result = _compare_managed_claude(client, _ADOPTED, native, _ADOPTED, managed=False)

    assert result is NativeMcpConnectionState.MATCHING_FOREIGN
    written = json.loads(Path(client.get_config_path()).read_text(encoding="utf-8"))
    assert written[client.mcp_servers_key]["managed"] == native
