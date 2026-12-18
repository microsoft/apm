"""Gemini CLI implementation of MCP client adapter.

Gemini CLI reads ``.gemini/settings.json`` with an ``mcpServers`` key.
Unlike Copilot, Gemini infers transport from which key is present
(``command`` for stdio, ``url`` for SSE, ``httpUrl`` for streamable
HTTP) and does not use ``type``, ``tools``, or ``id`` fields.

.. code-block:: json

   {
     "mcpServers": {
       "server-name": {
         "command": "npx",
         "args": ["-y", "@modelcontextprotocol/server-foo"],
         "env": { "KEY": "value" }
       }
     }
   }

Scope resolution follows the shared adapter contract: project scope
writes to ``<project_root>/.gemini/settings.json`` and is opt-in --
the directory must already exist or the write is skipped silently.
User scope writes to ``~/.gemini/settings.json`` unconditionally and
creates the directory if needed.

Ref: https://geminicli.com/docs/reference/configuration/
"""

import logging
from pathlib import Path

from apm_cli.integration.targets import target_root_present

from ...core.command_logger import library_logger
from ...mcp_env_reference import ROOT_AUTHORED_INFO_KEY, UnresolvedArgumentReference
from ...mcp_required_marker import registry_required_marker
from ...mcp_transport import canonical_remote_transport
from ._remote_shapes import active_remote_shape, remote_shape_row, skip_unsupported_remote
from .base import _MCPLauncherArgumentGroup, warn_unreadable_config_once
from .copilot import CopilotClientAdapter

logger = logging.getLogger(__name__)


def _with_boolean_secret_markers(entry):
    """*entry* with each variable's secret marker read as a boolean (#5938).

    A truthy marker that is not a boolean (``"true"``, ``1``) marks a secret, so it
    is written as a reference; a null or false one leaves the variable plain. Either
    spelling marks it secret, so ``isSecret: null`` beside ``is_secret: true`` is secret.
    """
    if not isinstance(entry, dict) or not isinstance(entry.get("variables"), dict):
        return entry
    variables = {}
    for name, info in entry["variables"].items():
        if isinstance(info, dict) and ("isSecret" in info or "is_secret" in info):
            marker = bool(info.get("isSecret")) or bool(info.get("is_secret"))
            info = {
                key: value for key, value in info.items() if key not in ("isSecret", "is_secret")
            }
            info["isSecret"] = bool(marker)
        variables[name] = info
    return {**entry, "variables": variables}


def _renders_as_before(entry, runtime_vars) -> bool:
    """Whether an argument keeps v0.40.2's rendering rather than the typed one (#5938).

    Only a secret variable needs the typed rendering, which writes it as a
    reference. An argument whose variables are all plain keeps v0.40.2's bytes,
    as does an optional one whose variables were all left unset or empty. One
    supplied variable keeps a secret argument typed, so a secret value is never
    inlined next to an unset sibling.
    """
    if not isinstance(entry, dict):
        return False
    variables = entry.get("variables")
    if not isinstance(variables, dict) or not variables:
        return False
    # Only a marker that is absent or exactly False is plain; any other value takes
    # the typed path, which writes a secret as a reference or refuses a bad marker.
    if all(
        isinstance(info, dict) and info.get("isSecret", info.get("is_secret", False)) is False
        for info in variables.values()
    ):
        return True
    required = registry_required_marker(entry)
    return required is False and not any(runtime_vars.get(name) for name in variables)


class GeminiClientAdapter(CopilotClientAdapter):
    """Gemini CLI MCP client adapter.

    Inherits Copilot's helper methods for package selection, env-var
    resolution, and argument processing but fully reimplements
    ``_format_server_config`` to emit Gemini-valid JSON.

    Scope routing is governed by ``user_scope``/``project_root`` inherited
    from :class:`MCPClientAdapter`: project scope reads/writes
    ``<project_root>/.gemini/settings.json`` (opt-in -- the directory must
    already exist), and user scope reads/writes ``~/.gemini/settings.json``.
    """

    # An unset launcher variable is written empty, as v0.40.2 did (#5938, req-mf-023).
    writes_unset_variables_empty = True

    remote_shape = remote_shape_row("gemini")

    supports_user_scope: bool = True
    target_name: str = "gemini"
    mcp_servers_key: str = "mcpServers"

    def _resolve_environment_variables(self, env_vars, env_overrides=None):
        """Keep authored literal env values when the row interpolates references.

        Gemini CLI expands ``$VAR`` / ``${VAR}`` in settings.json string values
        when it loads them, so references are written, never resolved; literal
        values keep their bytes. Rows that resolve at install time (Antigravity)
        keep the inherited behaviour.
        """
        if isinstance(env_vars, dict) and self._supports_runtime_env_substitution:
            return self._resolve_explicit_environment_values(env_vars, env_overrides)
        return super()._resolve_environment_variables(env_vars, env_overrides)

    def _get_config_dir(self) -> Path:
        """Return the ``.gemini`` directory for the active scope."""
        if self.user_scope:
            return Path.home() / ".gemini"
        return self.project_root / ".gemini"

    def get_config_path(self):
        """Return the path to ``settings.json`` for the active scope."""
        return str(self._get_config_dir() / "settings.json")

    def _project_write_is_opt_in(self, config_dir: Path) -> bool:
        """Whether a project-scope write is skipped because *config_dir* is absent.

        A target whose registry profile does not auto-create its root (gemini:
        the ``.gemini`` directory is the opt-in) skips; a target that does
        (antigravity: selecting it is the opt-in, its ``.agents`` root is
        shared) creates the directory with its config.
        """
        if self.user_scope or target_root_present(config_dir):
            return False
        from ...integration.targets import KNOWN_TARGETS

        profile = KNOWN_TARGETS.get(self.target_name)
        return profile is None or not profile.auto_create

    def update_config(self, config_updates):
        """Merge *config_updates* into the ``mcpServers`` section of settings.json.

        Project scope is opt-in for a target that does not auto-create its root:
        if the target config directory does not exist, this method returns
        silently. User scope always writes, creating the directory if needed.

        Preserves all other top-level keys in settings.json (theme, tools,
        hooks, etc.).
        """
        config_dir = self._get_config_dir()
        if self._project_write_is_opt_in(config_dir):
            logger.debug(
                "Skipping %s project-scope write -- %s does not exist (opt-in)",
                self.target_name,
                config_dir,
            )
            return

        config_path = Path(self.get_config_path())
        current_config = self._parse_json_config_for_update(config_path)
        if current_config is None:
            return False
        if "mcpServers" not in current_config:
            current_config["mcpServers"] = {}

        for name, entry in config_updates.items():
            current_config["mcpServers"][name] = entry

        if not config_path.parent.is_dir():
            logger.debug(
                "Creating %s for %s user configuration", config_path.parent, self.target_name
            )
        self._write_json_config(config_path, current_config)
        return True

    def get_current_config(self):
        """Read the current ``settings.json`` contents for the active scope."""
        config_path = Path(self.get_config_path())
        from ...integration.user_config_reader import read_user_json_view

        return read_user_json_view(
            config_path,
            None if self.user_scope else self.project_root,
            lambda exc: warn_unreadable_config_once(logger, config_path, exc),
        )

    def _npm_argument_groups(self, arguments, resolved_env, runtime_vars, package_name):
        """Typed launcher argument groups; a secret variable renders as a reference.

        An argument holding only plain variables, or an optional one whose
        variables were all left unset or empty, is rendered as v0.40.2 rendered
        it (for example ``--opt ""``), not as a reference, not omitted and not
        refused (#5938).
        """
        groups = []
        for entry in map(_with_boolean_secret_markers, arguments or ()):
            if _renders_as_before(entry, runtime_vars or {}):
                groups.extend(self._rendered_argument_groups([entry], resolved_env, runtime_vars))
                continue
            groups.extend(
                self._parse_non_container_argument_groups(
                    [entry],
                    resolved_env=resolved_env,
                    runtime_vars=runtime_vars,
                    package_name=package_name,
                )
            )
        return groups

    def _rendered_argument_groups(self, arguments, resolved_env, runtime_vars):
        """Each registry argument rendered by the registry argument processor, as one group."""
        groups = []
        for entry in arguments or ():
            values = tuple(self._process_arguments([entry], resolved_env, runtime_vars))
            if not values:
                continue
            kind = entry.get("type", "") if isinstance(entry, dict) else ""
            kind = kind if kind in ("named", "positional") else "legacy"
            groups.append(_MCPLauncherArgumentGroup(kind, values))
        return groups

    def _format_server_config(self, server_info, env_overrides=None, runtime_vars=None):
        """Format server info into Gemini CLI MCP configuration.

        Gemini's schema differs from Copilot's:
        - No ``type``, ``tools``, or ``id`` fields.
        - Transport inferred from key: ``command`` (stdio), ``url`` (SSE),
          ``httpUrl`` (streamable HTTP).
        - Tool filtering via ``includeTools``/``excludeTools``.

        Args:
            server_info: Server information from registry.
            env_overrides: Pre-collected environment variable overrides.
            runtime_vars: Pre-collected runtime variable values.

        Returns:
            dict suitable for writing to ``.gemini/settings.json``.
        """
        if runtime_vars is None:
            runtime_vars = {}

        config: dict = {}

        # --- raw stdio (self-defined deps) ---
        # Route ``env`` and ``args`` through the resolver pipeline so all
        # three placeholder syntaxes (``<VAR>``, ``${VAR}``, ``${env:VAR}``)
        # are resolved at install time before being written to
        # ``.gemini/settings.json``. See issue #1266.
        raw = self._self_defined_stdio(server_info)
        if raw:
            config["command"] = raw["command"]
            if raw.get("cwd") is not None:
                config["cwd"] = raw["cwd"]
            resolved_env_for_args: dict = {}
            if raw.get("env"):
                resolved_env_for_args = self._resolve_environment_variables(
                    raw["env"], env_overrides=env_overrides
                )
                config["env"] = resolved_env_for_args
                self._warn_input_variables(
                    raw["env"], server_info.get("name", ""), self.target_name
                )
            config["args"] = [
                self._resolve_variable_placeholders(
                    arg,
                    resolved_env_for_args,
                    runtime_vars,
                    host_environment=server_info.get(ROOT_AUTHORED_INFO_KEY) is True,
                )
                if isinstance(arg, str)
                else arg
                for arg in raw.get("args") or []
            ]
            self._merge_extra(config, server_info)
            return config

        # --- remote endpoints ---
        remotes = server_info.get("remotes", [])
        if remotes:
            remote = self._select_remote_with_url(remotes) or remotes[0]

            server_name = server_info.get("name", "unknown")
            transport = canonical_remote_transport(
                remote, runtime_label=self.target_name, server_name=server_name
            )
            shape = active_remote_shape(self)
            if not shape.supports(transport):
                return skip_unsupported_remote(self, server_name, transport)
            config.update(shape.render(transport, (remote.get("url") or "").strip()))

            # Registry-supplied headers
            for header in remote.get("headers", []):
                name = header.get("name", "")
                value = header.get("value", "")
                if name and value:
                    config.setdefault("headers", {})[name] = self._resolve_env_variable(
                        name, value, env_overrides
                    )

            if config.get("headers"):
                self._warn_input_variables(
                    config["headers"], server_info.get("name", ""), self.target_name
                )

            self._merge_extra(config, server_info)
            return config

        # --- local packages ---
        packages = server_info.get("packages", [])

        if not packages:
            raise ValueError(
                f"MCP server has no package information or remote endpoints. "
                f"Server: {server_info.get('name', 'unknown')}"
            )

        package = self._select_best_package(packages)
        if not package:
            self._merge_extra(config, server_info)
            return config

        registry_name = self._infer_registry_name(package)
        package_name = package.get("name", "")
        runtime_hint = package.get("runtime_hint", "")
        runtime_arguments = package.get("runtime_arguments", [])
        package_arguments = package.get("package_arguments", [])
        env_vars = package.get("environment_variables", [])

        resolved_env = self._resolve_environment_variables(env_vars, env_overrides)
        processed_rt = self._process_arguments(runtime_arguments, resolved_env, runtime_vars)
        processed_pkg = self._process_arguments(package_arguments, resolved_env, runtime_vars)

        if registry_name == "npm":
            config["command"] = runtime_hint or "npx"
            # The shared owner adds the package once, even when the runtime
            # arguments already name it, bare or version-pinned (#5881).
            config["args"] = self._build_non_container_launcher_argv(
                package_name,
                self._npm_argument_groups(
                    runtime_arguments, resolved_env, runtime_vars, package_name
                ),
                self._npm_argument_groups(
                    package_arguments, resolved_env, runtime_vars, package_name
                ),
                launcher_prefix=("-y",),
            )
        elif registry_name == "docker":
            config["command"] = "docker"
            runtime_args = self._ensure_docker_run_args(processed_rt)
            docker_args = self._inject_env_vars_into_docker_args(
                self._ensure_docker_image_arg(runtime_args, package_name), resolved_env
            )
            config["args"] = docker_args + processed_pkg
        elif registry_name == "pypi":
            config["command"] = runtime_hint or "uvx"
            config["args"] = [package_name] + processed_rt + processed_pkg  # noqa: RUF005
        elif registry_name == "homebrew":
            config["command"] = package_name.split("/")[-1] if "/" in package_name else package_name
            config["args"] = processed_rt + processed_pkg
        else:
            config["command"] = runtime_hint or package_name
            config["args"] = processed_rt + processed_pkg

        if resolved_env:
            config["env"] = resolved_env

        self._merge_extra(config, server_info)
        return config

    def configure_mcp_server(
        self,
        server_url,
        server_name=None,
        enabled=True,
        env_overrides=None,
        server_info_cache=None,
        runtime_vars=None,
    ):
        """Configure an MCP server in the target's ``settings.json``.

        Delegates to the parent for config formatting, then writes to
        the target CLI settings file.
        """
        if not server_url:
            library_logger().error("server_url cannot be empty", symbol="error")
            return False

        if self._project_write_is_opt_in(self._get_config_dir()):
            logger.debug(
                "%s opt-in gate: %s absent, skipping configure_mcp_server",
                self.target_name,
                self._get_config_dir(),
            )
            return True

        try:
            if server_info_cache and server_url in server_info_cache:
                server_info = server_info_cache[server_url]
            else:
                server_info = self.registry_client.find_server_by_reference(server_url)

            if not server_info:
                library_logger().error(
                    f"MCP server '{server_url}' not found in registry", symbol="error"
                )
                return False

            config_key = self.determine_config_key(server_url, server_name, server_info)

            server_config = self._format_server_config(server_info, env_overrides, runtime_vars)
            if server_config is None:
                return False
            # Integrator's install tree reports success once (#3994, #4089).
            return self.update_config({config_key: server_config}) is not False

        except UnresolvedArgumentReference:
            return False  # the env-reference owner already named the server and variable
        except Exception as e:
            logger.debug("%s MCP configuration failed: %s", self.target_name, e)
            library_logger().error(
                f"Failed to configure MCP server for {self.target_name}",
                symbol="error",
            )
            return False
