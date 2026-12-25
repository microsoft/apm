"""Tests for scope-aware MCP installation (issue #637).

Verifies that ``apm install --global`` installs MCP servers to
global-capable runtimes (Copilot CLI, Codex CLI, JetBrains Copilot)
instead of blanket-skipping all MCP installation at user scope.
"""

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from apm_cli.adapters.client.base import MCPClientAdapter
from apm_cli.adapters.client.codex import CodexClientAdapter
from apm_cli.adapters.client.copilot import CopilotClientAdapter
from apm_cli.adapters.client.cursor import CursorClientAdapter
from apm_cli.adapters.client.intellij import IntelliJClientAdapter
from apm_cli.adapters.client.opencode import OpenCodeClientAdapter
from apm_cli.adapters.client.vscode import VSCodeClientAdapter
from apm_cli.core.scope import InstallScope
from apm_cli.factory import ClientFactory
from tests.utils.mcp_owned_baseline import owned_baseline

# ---------------------------------------------------------------------------
# 1. Adapter supports_user_scope attribute
# ---------------------------------------------------------------------------


class TestAdapterUserScopeSupport(unittest.TestCase):
    """Verify supports_user_scope is declared correctly on every adapter."""

    def test_base_class_defaults_to_false(self):
        """MCPClientAdapter.supports_user_scope defaults to False."""
        self.assertFalse(MCPClientAdapter.supports_user_scope)

    def test_copilot_supports_user_scope(self):
        """Copilot CLI writes to ~/.copilot/ and should support user scope."""
        adapter = CopilotClientAdapter()
        self.assertTrue(adapter.supports_user_scope)

    def test_codex_supports_user_scope(self):
        """Codex CLI writes to ~/.codex/ and should support user scope."""
        adapter = CodexClientAdapter()
        self.assertTrue(adapter.supports_user_scope)

    def test_intellij_supports_user_scope(self):
        """JetBrains Copilot writes to a user config dir and supports user scope."""
        adapter = IntelliJClientAdapter()
        self.assertTrue(adapter.supports_user_scope)

    def test_vscode_does_not_support_user_scope(self):
        """VS Code writes to .vscode/ (workspace) and should NOT support user scope."""
        adapter = VSCodeClientAdapter()
        self.assertFalse(adapter.supports_user_scope)

    def test_cursor_supports_user_scope(self):
        """Cursor has both project and ~/.cursor/mcp.json config paths."""
        adapter = CursorClientAdapter()
        self.assertTrue(adapter.supports_user_scope)

    def test_opencode_supports_user_scope(self):
        """OpenCode has both project and ~/.config/opencode config paths."""
        adapter = OpenCodeClientAdapter()
        self.assertTrue(adapter.supports_user_scope)

    def test_factory_created_adapters_scope(self):
        """ClientFactory-created adapters report the correct scope support."""
        global_runtimes = {"copilot", "codex", "intellij", "cursor", "opencode"}
        workspace_runtimes = {"vscode"}

        for rt in global_runtimes:
            adapter = ClientFactory.create_client(rt)
            self.assertTrue(
                adapter.supports_user_scope,
                f"{rt} adapter should support user scope",
            )

        for rt in workspace_runtimes:
            adapter = ClientFactory.create_client(rt)
            self.assertFalse(
                adapter.supports_user_scope,
                f"{rt} adapter should NOT support user scope",
            )

    def test_global_paths_create_config_and_preserve_existing_servers(self):
        """Both adapters write global configs without a project signal."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fake_home = root / "home"
            project = root / "unmarked-project"
            project.mkdir()
            cases = (
                (
                    CursorClientAdapter(project_root=project, user_scope=True),
                    fake_home / ".cursor" / "mcp.json",
                    "mcpServers",
                    {"command": "npx", "args": ["--yes", "example"]},
                ),
                (
                    OpenCodeClientAdapter(project_root=project, user_scope=True),
                    fake_home / ".config" / "opencode" / "opencode.json",
                    "mcp",
                    {"command": "npx", "args": ["--yes", "example"]},
                ),
            )
            with patch.object(Path, "home", return_value=fake_home):
                for adapter, config_path, key, server in cases:
                    self.assertEqual(Path(adapter.get_config_path()), config_path)
                    self.assertTrue(adapter.update_config({"managed": server}))
                    self.assertTrue(config_path.is_file())
                    if os.name != "nt":
                        # Entries can carry resolved secrets.
                        self.assertEqual(stat.S_IMODE(config_path.stat().st_mode), 0o600)
                    config_path.write_text(
                        json.dumps({"unrelated": 1, key: {"foreign": {}}}),
                        encoding="utf-8",
                    )
                    adapter.update_config({"managed": server})
                    contents = json.loads(config_path.read_text(encoding="utf-8"))
                    self.assertEqual(contents["unrelated"], 1)
                    self.assertEqual(set(contents[key]), {"foreign", "managed"})
            self.assertFalse((project / ".cursor").exists())
            self.assertFalse((project / "opencode.json").exists())

    def test_unparseable_global_config_is_not_overwritten(self):
        """A JSONC or corrupt user config is left intact instead of replaced."""
        jsonc = '{\n  // user settings\n  "model": "x",\n  "mcp": {"mine": {}},\n}\n'
        with tempfile.TemporaryDirectory() as directory:
            fake_home = Path(directory)
            configs = (
                (CursorClientAdapter, fake_home / ".cursor" / "mcp.json"),
                (OpenCodeClientAdapter, fake_home / ".config" / "opencode" / "opencode.json"),
            )
            with patch.object(Path, "home", return_value=fake_home):
                for adapter_cls, config_path in configs:
                    config_path.parent.mkdir(parents=True)
                    config_path.write_text(jsonc, encoding="utf-8")
                    adapter = adapter_cls(project_root=fake_home, user_scope=True)
                    self.assertFalse(adapter.update_config({"managed": {"command": "npx"}}))
                    self.assertEqual(config_path.read_text(encoding="utf-8"), jsonc)

    def test_skipped_global_config_warnings_name_the_file_and_a_next_step(self):
        """Each warning that blocks a user-config rewrite stands alone with its fix."""
        with tempfile.TemporaryDirectory() as directory:
            fake_home = Path(directory)
            configs = (
                (CursorClientAdapter, fake_home / ".cursor" / "mcp.json"),
                (OpenCodeClientAdapter, fake_home / ".config" / "opencode" / "opencode.json"),
            )
            with patch.object(Path, "home", return_value=fake_home):
                for adapter_cls, config_path in configs:
                    config_path.parent.mkdir(parents=True)
                    adapter = adapter_cls(project_root=fake_home, user_scope=True)
                    unsafe_contents = {
                        "unreadable": b"\xff\xfe{",
                        "JSONC": b'{\n  // user settings\n  "model": "x",\n}\n',
                        "invalid server map": json.dumps({adapter.mcp_servers_key: []}).encode(),
                    }
                    for case, raw in unsafe_contents.items():
                        with self.subTest(adapter=adapter_cls.__name__, case=case):
                            config_path.write_bytes(raw)
                            with patch("apm_cli.core.null_logger._rich_warning") as warn:
                                self.assertIsNone(adapter._read_json_config_for_update(config_path))
                            warn.assert_called_once()
                            message = warn.call_args.args[0]
                            self.assertIn(str(config_path), message)
                            self.assertIn("manually", message)

    @unittest.skipIf(os.name == "nt", "symlink creation requires elevated Windows rights")
    def test_symlinked_global_config_dir_is_not_written(self):
        """User-scope writes refuse the symlinks that stale cleanup refuses."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fake_home = root / "home"
            dotfiles = root / "dotfiles"
            (dotfiles / "cursor").mkdir(parents=True)
            (dotfiles / "config").mkdir()
            fake_home.mkdir()
            (fake_home / ".cursor").symlink_to(dotfiles / "cursor", target_is_directory=True)
            (fake_home / ".config").symlink_to(dotfiles / "config", target_is_directory=True)
            with patch.object(Path, "home", return_value=fake_home):
                for adapter_cls in (CursorClientAdapter, OpenCodeClientAdapter):
                    adapter = adapter_cls(project_root=fake_home, user_scope=True)
                    self.assertFalse(adapter.update_config({"managed": {"command": "npx"}}))
            self.assertEqual(list(dotfiles.rglob("*.json")), [])


# ---------------------------------------------------------------------------
# 2. MCPIntegrator scope filtering
# ---------------------------------------------------------------------------


class TestMCPIntegratorScopeFiltering(unittest.TestCase):
    """Verify MCPIntegrator.install() filters runtimes by scope."""

    @patch("apm_cli.registry.operations.MCPServerOperations")
    @patch("apm_cli.integration.mcp_integrator.MCPIntegrator._install_for_runtime")
    @patch("apm_cli.integration.mcp_integrator._is_vscode_available", return_value=False)
    @patch("shutil.which", return_value=None)
    def test_user_scope_skips_workspace_only_runtimes(
        self, mock_which, mock_vscode, mock_install_rt, mock_ops_cls
    ):
        """At USER scope, workspace-only runtimes are not targeted."""
        from apm_cli.integration.mcp_integrator import MCPIntegrator

        mock_install_rt.return_value = True
        mock_ops = MagicMock()
        mock_ops.validate_servers_exist.return_value = (["test/server"], [])
        mock_ops.check_servers_needing_installation.return_value = ["test/server"]
        mock_ops_cls.return_value = mock_ops

        with (
            patch.object(MCPIntegrator, "_detect_runtimes", return_value=set()),
            patch("apm_cli.runtime.manager.RuntimeManager") as mock_mgr_cls,
        ):
            mock_mgr = MagicMock()
            mock_mgr.is_runtime_available.return_value = True
            mock_mgr_cls.return_value = mock_mgr

            MCPIntegrator.install(
                mcp_deps=["test/server"],
                runtime=None,
                exclude=None,
                verbose=False,
                apm_config={},
                scope=InstallScope.USER,
            )

        # VS Code remains workspace-only. Cursor and OpenCode are eligible
        # when their user-scope presence signals exist.
        called_runtimes = {call.args[0] for call in mock_install_rt.call_args_list}
        workspace_only = {"vscode"}
        self.assertFalse(
            called_runtimes & workspace_only,
            f"Workspace-only runtimes should not be called at USER scope, "
            f"but got: {called_runtimes & workspace_only}",
        )

    @patch("apm_cli.registry.operations.MCPServerOperations")
    @patch("apm_cli.integration.mcp_integrator.MCPIntegrator._install_for_runtime")
    @patch("apm_cli.integration.mcp_integrator._is_vscode_available", return_value=True)
    @patch("shutil.which", return_value="/usr/bin/copilot")
    def test_project_scope_includes_all_runtimes(
        self, mock_which, mock_vscode, mock_install_rt, mock_ops_cls
    ):
        """At PROJECT scope (default), all runtimes are eligible."""
        from apm_cli.integration.mcp_integrator import MCPIntegrator

        mock_install_rt.return_value = True
        mock_ops = MagicMock()
        mock_ops.validate_servers_exist.return_value = (["test/server"], [])
        mock_ops.check_servers_needing_installation.return_value = ["test/server"]
        mock_ops_cls.return_value = mock_ops

        with (
            patch.object(MCPIntegrator, "_detect_runtimes", return_value=set()),
            patch("apm_cli.runtime.manager.RuntimeManager") as mock_mgr_cls,
        ):
            mock_mgr = MagicMock()
            mock_mgr.is_runtime_available.return_value = True
            mock_mgr_cls.return_value = mock_mgr

            MCPIntegrator.install(
                mcp_deps=["test/server"],
                runtime=None,
                apm_config={},
                scope=InstallScope.PROJECT,
            )

        called_runtimes = {call.args[0] for call in mock_install_rt.call_args_list}
        # VS Code presence selects copilot (root .mcp.json) at PROJECT scope;
        # vscode is no longer an MCP runtime (#3866).
        self.assertIn("copilot", called_runtimes)
        self.assertNotIn("vscode", called_runtimes)

    def test_user_scope_explicit_workspace_runtime_returns_zero(self):
        """--global --runtime vscode should warn and return 0."""
        from apm_cli.integration.mcp_integrator import MCPIntegrator

        count = MCPIntegrator.install(
            mcp_deps=["test/server"],
            runtime="vscode",
            scope=InstallScope.USER,
        )
        self.assertEqual(count, 0)

    def test_user_scope_explicit_global_runtime_proceeds(self):
        """--global --runtime copilot should NOT be filtered out."""
        from apm_cli.integration.mcp_integrator import MCPIntegrator

        with (
            patch.object(MCPIntegrator, "_install_for_runtime", return_value=True) as mock_install,
            patch("apm_cli.registry.operations.MCPServerOperations") as mock_ops_cls,
        ):
            mock_ops = MagicMock()
            mock_ops.validate_servers_exist.return_value = (["test/server"], [])
            mock_ops.check_servers_needing_installation.return_value = ["test/server"]
            mock_ops_cls.return_value = mock_ops

            MCPIntegrator.install(
                mcp_deps=["test/server"],
                runtime="copilot",
                scope=InstallScope.USER,
            )

        # copilot should have been called
        self.assertTrue(mock_install.called)
        self.assertEqual(mock_install.call_args_list[0].args[0], "copilot")

    def test_user_scope_explicit_cursor_and_opencode_proceed(self):
        """Both runtimes remain selected for a user-scope MCP install."""
        from apm_cli.integration.mcp_integrator import MCPIntegrator

        for runtime in ("cursor", "opencode"):
            with (
                self.subTest(runtime=runtime),
                patch.object(MCPIntegrator, "_install_for_runtime", return_value=True) as install,
                patch("apm_cli.registry.operations.MCPServerOperations") as operations_cls,
            ):
                operations = operations_cls.return_value
                operations.validate_servers_exist.return_value = (["test/server"], [])
                operations.check_servers_needing_installation.return_value = ["test/server"]

                MCPIntegrator.install(
                    mcp_deps=["test/server"],
                    runtime=runtime,
                    scope=InstallScope.USER,
                )

                self.assertTrue(install.called)
                self.assertEqual(install.call_args.args[0], runtime)
                self.assertTrue(install.call_args.kwargs["user_scope"])

    def test_scope_user_overrides_false_user_scope_flag(self):
        """USER scope should force user-scope path resolution even if the boolean disagrees."""
        from apm_cli.integration.mcp_integrator import MCPIntegrator

        with (
            patch.object(MCPIntegrator, "_install_for_runtime", return_value=True) as mock_install,
            patch("apm_cli.registry.operations.MCPServerOperations") as mock_ops_cls,
        ):
            mock_ops = MagicMock()
            mock_ops.validate_servers_exist.return_value = (["test/server"], [])
            mock_ops.check_servers_needing_installation.return_value = ["test/server"]
            mock_ops_cls.return_value = mock_ops

            MCPIntegrator.install(
                mcp_deps=["test/server"],
                runtime="copilot",
                scope=InstallScope.USER,
                user_scope=False,
            )

        assert mock_install.call_args.kwargs["user_scope"] is True

    def test_scope_none_treated_as_project(self):
        """When scope is None, all runtimes are eligible (backward compat)."""
        from apm_cli.integration.mcp_integrator import MCPIntegrator

        with (
            patch.object(MCPIntegrator, "_install_for_runtime", return_value=True) as mock_install,
            patch(
                "apm_cli.integration.mcp_integrator._is_vscode_available",
                return_value=True,
            ),
            patch("apm_cli.runtime.manager.RuntimeManager") as mock_mgr_cls,
            patch("apm_cli.registry.operations.MCPServerOperations") as mock_ops_cls,
        ):
            mock_mgr = MagicMock()
            mock_mgr.is_runtime_available.return_value = True
            mock_mgr_cls.return_value = mock_mgr
            mock_ops = MagicMock()
            mock_ops.validate_servers_exist.return_value = (["test/server"], [])
            mock_ops.check_servers_needing_installation.return_value = ["test/server"]
            mock_ops_cls.return_value = mock_ops
            with patch.object(MCPIntegrator, "_detect_runtimes", return_value=set()):
                MCPIntegrator.install(
                    mcp_deps=["test/server"],
                    apm_config={},
                    scope=None,
                )

        called_runtimes = {call.args[0] for call in mock_install.call_args_list}
        # VS Code presence selects copilot, not a vscode runtime (#3866).
        self.assertIn("copilot", called_runtimes)
        self.assertNotIn("vscode", called_runtimes)


# ---------------------------------------------------------------------------
# 3. remove_stale scope filtering
# ---------------------------------------------------------------------------


class TestRemoveStaleScopeFiltering(unittest.TestCase):
    """Verify MCPIntegrator.remove_stale() respects scope."""

    def test_user_scope_cleans_only_global_cursor_and_opencode_configs(self):
        """Global cleanup removes managed names without touching project files."""
        from apm_cli.integration.mcp_integrator import MCPIntegrator

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fake_home = root / "home"
            project = root / "project"
            for config in (
                fake_home / ".cursor" / "mcp.json",
                fake_home / ".config" / "opencode" / "opencode.json",
                project / ".cursor" / "mcp.json",
                project / "opencode.json",
            ):
                config.parent.mkdir(parents=True, exist_ok=True)
                key = "mcpServers" if config.name == "mcp.json" else "mcp"
                config.write_text(json.dumps({key: {"keep": {}, "stale": {}}}), encoding="utf-8")
            vscode_config = project / ".vscode" / "mcp.json"
            vscode_config.parent.mkdir()
            vscode_config.write_text(json.dumps({"servers": {"stale": {}}}), encoding="utf-8")

            with patch.object(Path, "home", return_value=fake_home):
                for runtime in ("cursor", "opencode", "vscode"):
                    MCPIntegrator.remove_stale(
                        stale_names={"stale"},
                        runtime=runtime,
                        project_root=project,
                        scope=InstallScope.USER,
                        **owned_baseline(
                            runtime, {"stale"}, project_root=project, scope=InstallScope.USER
                        ),
                    )

            for config in (
                fake_home / ".cursor" / "mcp.json",
                fake_home / ".config" / "opencode" / "opencode.json",
            ):
                key = "mcpServers" if config.name == "mcp.json" else "mcp"
                servers = json.loads(config.read_text(encoding="utf-8"))[key]
                self.assertEqual(set(servers), {"keep"})
            for config in (project / ".cursor" / "mcp.json", project / "opencode.json"):
                key = "mcpServers" if config.name == "mcp.json" else "mcp"
                servers = json.loads(config.read_text(encoding="utf-8"))[key]
                self.assertEqual(set(servers), {"keep", "stale"})
            # VS Code stays workspace-only: USER scope never touches .vscode/.
            self.assertIn("stale", json.loads(vscode_config.read_text(encoding="utf-8"))["servers"])


class TestOpenCodeUserScopeDiscovery(unittest.TestCase):
    """OpenCode's presence signal follows the scope root of its target profile."""

    def _discover_both_paths(self, root: Path, *, user_scope: bool) -> list:
        from apm_cli.integration.mcp_integrator import _is_vscode_available
        from apm_cli.integration.mcp_integrator_install import (
            _discover_installed_runtimes,
            _discover_installed_runtimes_fallback,
        )

        return [
            _discover_installed_runtimes(root, user_scope=user_scope),
            _discover_installed_runtimes_fallback(
                root, _is_vscode_available, user_scope=user_scope
            ),
        ]

    def test_user_scope_uses_global_config_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            fake_home = Path(directory)
            # A project-style marker in $HOME is not a user-scope signal.
            (fake_home / ".opencode").mkdir()
            for runtimes in self._discover_both_paths(fake_home, user_scope=True):
                self.assertNotIn("opencode", runtimes)
            (fake_home / ".config" / "opencode").mkdir(parents=True)
            for runtimes in self._discover_both_paths(fake_home, user_scope=True):
                self.assertIn("opencode", runtimes)

    def test_project_scope_still_uses_opencode_marker(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            (project / ".config" / "opencode").mkdir(parents=True)
            for runtimes in self._discover_both_paths(project, user_scope=False):
                self.assertNotIn("opencode", runtimes)
            (project / ".opencode").mkdir()
            for runtimes in self._discover_both_paths(project, user_scope=False):
                self.assertIn("opencode", runtimes)


# ---------------------------------------------------------------------------
# 4. install.py integration: should_install_mcp not blanket-disabled
# ---------------------------------------------------------------------------


class TestInstallCommandMCPScope(unittest.TestCase):
    """Verify install command forwards scope to MCPIntegrator."""

    @patch("apm_cli.integration.mcp_integrator.MCPIntegrator.install", return_value=0)
    @patch("apm_cli.integration.mcp_integrator.MCPIntegrator.remove_stale")
    @patch("apm_cli.integration.mcp_integrator.MCPIntegrator.update_lockfile")
    def test_install_passes_scope_to_mcp_integrator(self, _update_lock, mock_remove, mock_install):
        """MCPIntegrator.install() receives scope=USER when --global is used."""
        # Directly call MCPIntegrator.install with USER scope and verify
        # the filtering logic works end-to-end (the install command wiring
        # passes scope=scope, which we verify via integration with the
        # MCPIntegrator scope filtering already tested above).
        from apm_cli.integration.mcp_integrator import MCPIntegrator

        with patch("apm_cli.registry.operations.MCPServerOperations") as mock_ops_cls:
            mock_ops = mock_ops_cls.return_value
            mock_ops.validate_servers_exist.return_value = (
                [{"name": "test-server"}],
                [],
            )
            mock_ops.check_servers_needing_installation.return_value = ["test-server"]

            with patch("apm_cli.runtime.manager.RuntimeManager") as mock_rm_cls:
                mock_rm = mock_rm_cls.return_value
                mock_rm.get_installed_runtimes.return_value = [
                    "copilot",
                    "vscode",
                ]

                with patch("apm_cli.factory.ClientFactory.create_client") as mock_cc:
                    copilot_adapter = MagicMock()
                    copilot_adapter.supports_user_scope = True
                    vscode_adapter = MagicMock()
                    vscode_adapter.supports_user_scope = False

                    def side_effect(rt):
                        if rt == "copilot":
                            return copilot_adapter
                        if rt == "vscode":
                            return vscode_adapter
                        raise ValueError(f"Unknown: {rt}")

                    mock_cc.side_effect = side_effect

                    result = MCPIntegrator.install(
                        {"test-server": {"type": "stdio", "command": "test"}},
                        None,
                        None,
                        False,
                        scope=InstallScope.USER,
                    )
                    # Should not raise; vscode filtered out at USER scope
                    self.assertIsInstance(result, int)


# ---------------------------------------------------------------------------
# 5. Regression: update_lockfile receives scope-resolved path (#794)
# ---------------------------------------------------------------------------


class TestUpdateLockfileGlobalScope(unittest.TestCase):
    """Regression tests for #794: update_lockfile must receive scope-resolved path."""

    def test_install_module_passes_lock_path_to_update_lockfile(self):
        """All update_lockfile calls in install.py pass _lock_path positionally."""
        import ast
        from pathlib import Path

        install_src = Path(__file__).resolve().parent.parent.parent / (
            "src/apm_cli/commands/install.py"
        )
        tree = ast.parse(install_src.read_text(encoding="utf-8"))

        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "update_lockfile"
            ):
                # Must have at least 2 positional args (server_names, lock_path)
                self.assertGreaterEqual(
                    len(node.args),
                    2,
                    f"update_lockfile call at line {node.lineno} is missing "
                    f"the lock_path positional argument (regression #794)",
                )

    def test_mcp_command_passes_lock_path_to_update_lockfile(self):
        """update_lockfile call in mcp/command.py passes lock_path positionally."""
        import ast
        from pathlib import Path

        cmd_src = Path(__file__).resolve().parent.parent.parent / (
            "src/apm_cli/install/mcp/command.py"
        )
        tree = ast.parse(cmd_src.read_text(encoding="utf-8"))

        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "update_lockfile"
            ):
                self.assertGreaterEqual(
                    len(node.args),
                    2,
                    f"update_lockfile call at line {node.lineno} is missing "
                    f"the lock_path positional argument (regression #794)",
                )


if __name__ == "__main__":
    unittest.main()


def test_user_scope_runtime_list_comes_from_the_adapters() -> None:
    """The supported list is derived from adapters, so intellij appears via its label (S11)."""
    from apm_cli.factory import ClientFactory
    from apm_cli.integration.mcp_user_scope_runtimes import user_scope_runtime_labels

    labels = user_scope_runtime_labels()
    assert "JetBrains Copilot" in labels
    assert ClientFactory.create_client("intellij").supports_user_scope
    assert "VS Code" not in labels


class TestRegistryUserScopeDiscovery(unittest.TestCase):
    """Registry-declared MCP targets are discovered by their user root on both paths (#5835)."""

    def _discover_both_paths(self, root: Path) -> list:
        from apm_cli.integration.mcp_integrator import _is_vscode_available
        from apm_cli.integration.mcp_integrator_install import (
            _discover_installed_runtimes,
            _discover_installed_runtimes_fallback,
        )

        return [
            _discover_installed_runtimes(root, user_scope=True),
            _discover_installed_runtimes_fallback(root, _is_vscode_available, user_scope=True),
        ]

    def _registry_targets(self) -> list[str]:
        from apm_cli.integration.targets import KNOWN_TARGETS

        names = sorted(n for n, p in KNOWN_TARGETS.items() if p.mcp_json and p.user_supported)
        self.assertTrue(names, "no registry-declared MCP target to exercise")
        return names

    def test_default_user_root_selects_the_target(self):
        from apm_cli.integration.targets import USER_ROOT_VARIABLES, resolve_user_root

        for name in self._registry_targets():
            with tempfile.TemporaryDirectory() as directory:
                home = Path(directory)
                variable = USER_ROOT_VARIABLES.get(name)
                env = {variable.env_var: ""} if variable else {}
                with patch.object(Path, "home", return_value=home), patch.dict(os.environ, env):
                    for runtimes in self._discover_both_paths(home):
                        self.assertNotIn(name, runtimes)
                    resolve_user_root(name).mkdir(parents=True)
                    for runtimes in self._discover_both_paths(home):
                        self.assertIn(name, runtimes)

    def test_root_variable_selects_the_target(self):
        from apm_cli.integration.targets import USER_ROOT_VARIABLES

        for name in self._registry_targets():
            variable = USER_ROOT_VARIABLES.get(name)
            if variable is None:
                continue
            with tempfile.TemporaryDirectory() as directory:
                home = Path(directory) / "home"
                home.mkdir()
                root = Path(directory) / "agent-root"
                root.mkdir()
                if variable.xdg_subdir:
                    (root / variable.xdg_subdir).mkdir()
                env = {variable.env_var: str(root)}
                with patch.object(Path, "home", return_value=home), patch.dict(os.environ, env):
                    for runtimes in self._discover_both_paths(home):
                        self.assertIn(name, runtimes)

    def test_xdg_config_home_selects_opencode_on_both_paths(self):
        """#5928 review: the fallback probe reads OpenCode's XDG root like primary discovery."""
        for xdg_has_root, default_has_root, expected in (
            (True, False, True),
            (False, True, False),
        ):
            with tempfile.TemporaryDirectory() as directory:
                home = Path(directory) / "home"
                xdg = Path(directory) / "xdg"
                home.mkdir()
                xdg.mkdir()
                if xdg_has_root:
                    (xdg / "opencode").mkdir()
                if default_has_root:
                    (home / ".config" / "opencode").mkdir(parents=True)
                env = {"XDG_CONFIG_HOME": str(xdg)}
                with patch.object(Path, "home", return_value=home), patch.dict(os.environ, env):
                    for runtimes in self._discover_both_paths(home):
                        self.assertEqual("opencode" in runtimes, expected, runtimes)

    def test_a_user_root_does_not_select_the_target_at_project_scope(self):
        from apm_cli.integration.mcp_integrator import _is_vscode_available
        from apm_cli.integration.mcp_integrator_install import (
            _discover_installed_runtimes,
            _discover_installed_runtimes_fallback,
        )
        from apm_cli.integration.targets import USER_ROOT_VARIABLES, resolve_user_root

        for name in self._registry_targets():
            with tempfile.TemporaryDirectory() as directory:
                home = Path(directory) / "home"
                project = Path(directory) / "project"
                project.mkdir()
                variable = USER_ROOT_VARIABLES.get(name)
                env = {variable.env_var: ""} if variable else {}
                with patch.object(Path, "home", return_value=home), patch.dict(os.environ, env):
                    resolve_user_root(name).mkdir(parents=True)
                    for runtimes in (
                        _discover_installed_runtimes(project, user_scope=False),
                        _discover_installed_runtimes_fallback(
                            project, _is_vscode_available, user_scope=False
                        ),
                    ):
                        self.assertNotIn(name, runtimes)
