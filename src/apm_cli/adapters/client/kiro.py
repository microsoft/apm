"""Kiro IDE implementation of MCP client adapter.

Kiro reads MCP configuration from ``.kiro/settings/mcp.json`` at project
scope and ``~/.kiro/settings/mcp.json`` at user scope. The schema uses a
``mcpServers`` object whose server entries support stdio ``command`` /
``args`` / ``env`` and remote ``url`` / ``headers`` entries. Kiro resolves
``${VAR}`` environment placeholders at runtime, so this adapter preserves
placeholders instead of writing host secrets to disk.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from apm_cli.integration.targets import target_root_present

from ...core.command_logger import library_logger
from ...mcp_transport import canonical_remote_transport
from ._remote_shapes import active_remote_shape, remote_shape_row, skip_unsupported_remote
from .base import warn_unreadable_config_once
from .copilot import CopilotClientAdapter

logger = logging.getLogger(__name__)


class KiroClientAdapter(CopilotClientAdapter):
    """Kiro IDE MCP client adapter."""

    remote_shape = remote_shape_row("kiro")

    supports_user_scope: bool = True
    _client_label: str = "Kiro"
    target_name: str = "kiro"
    mcp_servers_key: str = "mcpServers"

    def _get_kiro_root(self) -> Path:
        """Return the ``.kiro`` directory for the active scope."""
        if self.user_scope:
            return Path.home() / ".kiro"
        return self.project_root / ".kiro"

    def get_config_path(self) -> str:
        """Return the Kiro MCP config path for the active scope."""
        return str(self._get_kiro_root() / "settings" / "mcp.json")

    def get_current_config(self) -> dict[str, Any]:
        """Read the current Kiro MCP config."""
        config_path = Path(self.get_config_path())
        from ...integration.user_config_reader import read_user_json_view

        data = read_user_json_view(
            config_path,
            None if self.user_scope else self.project_root,
            lambda exc: warn_unreadable_config_once(logger, config_path, exc),
        )
        return data if isinstance(data, dict) else {}

    def update_config(self, config_updates: dict[str, dict[str, Any]]) -> bool | None:
        """Merge *config_updates* into Kiro's ``mcpServers`` object.

        Project scope is opt-in: the workspace must already contain ``.kiro/``.
        User scope creates ``~/.kiro/settings/`` on demand.
        """
        kiro_root = self._get_kiro_root()
        if not self.user_scope and not target_root_present(kiro_root):
            logger.debug("Skipping Kiro project-scope write -- %s does not exist", kiro_root)
            return None

        config_path = Path(self.get_config_path())
        current_config = self._parse_json_config_for_update(config_path)
        if current_config is None:
            return False
        current_config.setdefault(self.mcp_servers_key, {}).update(config_updates)
        self._write_json_config(config_path, current_config)
        return True

    @staticmethod
    def _header_mapping(remote: dict[str, Any]) -> dict[str, str]:
        """Return registry remote headers as string key-value pairs."""
        headers = remote.get("headers", {})
        if isinstance(headers, list):
            return {
                str(h["name"]): str(h["value"])
                for h in headers
                if isinstance(h, dict) and "name" in h and "value" in h
            }
        if isinstance(headers, dict):
            return {str(name): str(value) for name, value in headers.items()}
        return {}

    @staticmethod
    def _copy_kiro_extensions(config: dict[str, Any], server_info: dict[str, Any]) -> None:
        """Carry Kiro-specific MCP fields when the registry supplies them."""
        for key in ("autoApprove", "disabledTools", "disabled"):
            if key in server_info and server_info[key] is not None:
                config[key] = server_info[key]

    def server_refusal(self, server_info: dict[str, Any]) -> str | None:
        """Reason a registry-declared harness cannot hold this server (read before render)."""
        spec = getattr(self, "mcp_json_spec", None)
        if spec is None:
            return None
        from ...mcp_env_reference import adapter_env_reference
        from .mcp_json_values import declared_refusal

        name = self.determine_config_key(server_info.get("name", ""), None, server_info)
        row = adapter_env_reference(self)
        # Judge values in the spelling the formatter writes (<VAR>, ${env:VAR} -> ${VAR}).
        translate = self._translate_env_placeholder_for_runtime
        stdio = {
            key: [translate(v) for v in value] if isinstance(value, list) else translate(value)
            for key, value in (self._self_defined_stdio(server_info) or {}).items()
        }
        selected = self.selected_remote(server_info)  # the one remote the writer renders
        remotes = [{**selected, "url": translate(selected.get("url"))}] if selected else []
        reason = declared_refusal(spec, row, name, stdio, {**server_info, "remotes": remotes})
        if reason is None and not stdio and server_info.get("packages"):
            reason = self._registry_package_refusal(spec, row, name, server_info)
        if reason is None and spec.name_equivalent:
            from ...core.conflict_detector import object_server_table
            from .mcp_json_values import name_collision

            existing = object_server_table(self.get_current_config(), self.mcp_servers_key)
            reason = name_collision(spec, name, existing or {})
        return reason

    def _registry_package_refusal(self, spec, row, name: str, server_info: dict) -> str | None:
        """Judge a registry package's launcher as the formatter builds it (generated args)."""
        from .mcp_json_values import encode_mcp_server

        self._comparison_render_depth += 1
        try:
            launcher = self._format_kiro_server(server_info, {}, {})
        except Exception:  # an unusable payload is reported by the write path, per server
            return None
        finally:
            self._comparison_render_depth -= 1
        return encode_mcp_server(spec, row, name, launcher)[1] if launcher else None

    def _format_server_config(
        self,
        server_info: dict[str, Any],
        env_overrides: dict[str, str] | None = None,
        runtime_vars: dict[str, str] | None = None,
    ) -> dict[str, Any] | None:
        """Format the entry, encoded for a registry-declared harness (writes and comparisons)."""
        config = self._format_kiro_server(server_info, env_overrides, runtime_vars)
        spec = getattr(self, "mcp_json_spec", None)
        if spec is None or not isinstance(config, dict):
            return config
        from ...mcp_env_reference import adapter_env_reference
        from .mcp_json_values import encode_mcp_server

        name = self.determine_config_key(server_info.get("name", ""), None, server_info)
        encoded, reason = encode_mcp_server(spec, adapter_env_reference(self), name, config)
        if reason and not self._comparison_render_depth:
            library_logger().warning(
                f"Skipping MCP server '{name}' for {spec.label}: {reason}; nothing written for it.",
                symbol="warning",
            )
        return encoded

    def _format_kiro_server(
        self,
        server_info: dict[str, Any],
        env_overrides: dict[str, str] | None = None,
        runtime_vars: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Format registry or self-defined server info for Kiro."""
        if runtime_vars is None:
            runtime_vars = {}

        raw = self._self_defined_stdio(server_info)
        if raw:
            config: dict[str, Any] = {"command": raw["command"]}
            if raw.get("cwd") is not None:
                config["cwd"] = raw["cwd"]
            resolved_env_for_args: dict[str, Any] = {}
            if raw.get("env"):
                resolved_env_for_args = self._resolve_environment_variables(
                    raw["env"], env_overrides=env_overrides
                )
                config["env"] = resolved_env_for_args
                self._warn_input_variables(
                    raw["env"], server_info.get("name", ""), self._client_label
                )
            config["args"] = [
                self._resolve_variable_placeholders(arg, resolved_env_for_args, runtime_vars)
                if isinstance(arg, str)
                else arg
                for arg in raw.get("args") or []
            ]
            self._copy_kiro_extensions(config, server_info)
            self._merge_extra(config, server_info)
            return config

        remotes = server_info.get("remotes", [])
        if remotes:
            remote = self._select_remote_with_url(remotes) or remotes[0]
            server_name = server_info.get("name", "unknown")
            transport = canonical_remote_transport(
                remote, runtime_label=self._client_label, server_name=server_name
            )
            shape = active_remote_shape(self)
            if not shape.supports(transport):
                return skip_unsupported_remote(self, server_name, transport)
            config = shape.render(transport, (remote.get("url") or "").strip())
            headers = {
                name: self._resolve_env_variable(name, value, env_overrides)
                if isinstance(value, str)
                else value
                for name, value in self._header_mapping(remote).items()
                if name
            }
            if headers:
                config["headers"] = headers
                self._warn_input_variables(headers, server_info.get("name", ""), self._client_label)
            self._copy_kiro_extensions(config, server_info)
            self._merge_extra(config, server_info)
            return config

        packages = server_info.get("packages", [])
        if not packages:
            raise ValueError(
                "MCP server has incomplete configuration in registry - "
                "no package information or remote endpoints available. "
                f"Server: {server_info.get('name', 'unknown')}"
            )

        config = {}
        package = self._select_and_dispatch_best_package(
            config,
            packages,
            env_overrides,
            runtime_vars,
        )
        if not package:
            raise ValueError(
                f"No supported package type found for {self._client_label}. "
                f"Server: {server_info.get('name', 'unknown')}."
            )
        self._copy_kiro_extensions(config, server_info)
        self._merge_extra(config, server_info)
        return config

    def configure_mcp_server(
        self,
        server_url: str,
        server_name: str | None = None,
        enabled: bool = True,
        env_overrides: dict[str, str] | None = None,
        server_info_cache: dict[str, Any] | None = None,
        runtime_vars: dict[str, str] | None = None,
    ) -> bool:
        """Configure an MCP server in Kiro's MCP config."""
        if not server_url:
            library_logger().error("server_url cannot be empty", symbol="error")
            return False

        if not self.user_scope and not target_root_present(self._get_kiro_root()):
            logger.debug(
                "Kiro opt-in gate: %s absent, skipping configure_mcp_server",
                self._get_kiro_root(),
            )
            return True

        # Fallback key for the error message when the registry lookup raises.
        config_key = self.determine_config_key(server_url, server_name)

        try:
            server_info = self._fetch_server_info(server_url, server_info_cache)
            if server_info is None:
                return False

            config_key = self.determine_config_key(server_url, server_name, server_info)
            spec = getattr(self, "mcp_json_spec", None)
            self._last_env_placeholder_keys = set()
            self._last_legacy_angle_vars = set()

            server_config = self._format_server_config(server_info, env_overrides, runtime_vars)
            if server_config is None:  # refused (mcp_env_reference) or unsupported
                return False
            if not enabled:
                server_config["disabled"] = True
            # Integrator's install tree reports success once (#3994, #4089).
            written = self.update_config({config_key: server_config}) is not False
            names = ", ".join(sorted(self._last_env_placeholder_keys))
            if written and spec is not None and names:
                library_logger().info(
                    f"{spec.label} reads {names} for '{config_key}' from the environment; "
                    "define them before starting it",
                    symbol="info",
                )
            return written
        except Exception as exc:
            logger.debug("Kiro MCP configuration failed: %s", exc)
            library_logger().error(
                f"Failed to configure MCP server '{config_key}' for {self._client_label}",
                symbol="error",
            )
            return False
