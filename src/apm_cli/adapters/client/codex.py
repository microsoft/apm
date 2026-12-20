"""OpenAI Codex CLI implementation of MCP client adapter."""

import json
import logging
import os
import re
from pathlib import Path
from urllib.parse import urlparse

import tomlkit
from tomlkit.exceptions import TOMLKitError
from tomlkit.items import InlineTable, Item, String, Table

from ...core.command_logger import library_logger
from ...mcp_env_reference import (
    ROOT_AUTHORED_INFO_KEY,
    UnresolvedArgumentReference,
    adapter_env_reference,
    fill_legacy_placeholders,
)
from ...mcp_transport import canonical_remote_transport
from ...registry.client import SimpleRegistryClient
from ...registry.integration import RegistryIntegration
from ...utils.atomic_io import atomic_write_text
from ...utils.net import is_loopback_host
from ._mcp_runtime_args import process_v01_value_hint_arg
from ._remote_shapes import active_remote_shape, remote_shape_row, skip_unsupported_remote
from .base import (
    _ENV_PLACEHOLDER_RE,
    _ENV_VAR_RE,
    MCPClientAdapter,
    _warn_symlinked_mcp_config,
    symlinked_mcp_config_refusal,
)

_log = logging.getLogger(__name__)

# Codex documents ``http_headers`` as a map of header names to STATIC values,
# so a ``${VAR}`` written there reaches the server as that literal text. An
# environment-sourced header has two dedicated fields instead:
# ``env_http_headers`` maps a header name to the variable holding its whole
# value, and ``bearer_token_env_var`` names the variable holding an
# Authorization bearer token. Codex resolves both at server start, which is
# what the declared ``${VAR}`` asks for -- this adapter does not support
# runtime substitution itself, so the placeholder survives
# ``_resolve_variable_placeholders`` untouched.
# See https://learn.chatgpt.com/docs/extend/mcp?surface=cli
_CODEX_BEARER_HEADER = "authorization"
_CODEX_REGISTRY_ID_COMMENT = "# apm-registry-id: "
_JSON_DECODER = json.JSONDecoder()
# Reuse the canonical placeholder syntax so the two spellings APM accepts
# (``${VAR}`` and ``${env:VAR}``) cannot drift apart here. The auth scheme is
# case-insensitive per RFC 7235; Codex always writes it as ``Bearer``.
_CODEX_BEARER_VALUE_RE = re.compile(rf"(?i:Bearer) +{_ENV_VAR_RE.pattern}")
# Any reference still standing in a resolved value, deliberately wider than the
# canonical parser: a spelling it does not model, such as the shell default in
# ``${VAR:-}``, is no more static than a ``${VAR}`` Codex could resolve, and
# writing it to ``http_headers`` sends the braces to the server. Widening the
# report here, rather than the parser, keeps every other adapter's placeholder
# semantics untouched. ``${input:...}`` is excluded: input variables are
# collected elsewhere and carry their own warning.
_CODEX_UNSUPPORTED_REFERENCE_RE = re.compile(r"\$\{(?!input:)")


def _ascii_names(names: list[str]) -> str:
    """Join manifest-authored names for console output, escaping non-ASCII."""
    return ", ".join(ascii(name)[1:-1] for name in names)


def _connection_identity(config: dict) -> dict:
    """Drop empty ``args`` and ``env``, which Codex treats as absent."""
    return {
        key: value
        for key, value in config.items()
        if not (key in _EMPTY_AS_ABSENT and value in ([], {}))
    }


_EMPTY_AS_ABSENT = frozenset({"args", "env"})


class CodexClientAdapter(MCPClientAdapter):
    """Codex CLI implementation of MCP client adapter.

    This adapter handles Codex CLI-specific configuration for MCP servers using
    a scope-resolved config.toml file, following the TOML format for MCP
    server configuration.
    """

    remote_shape = remote_shape_row("codex")

    @classmethod
    def selected_remote(cls, server_info) -> dict | None:
        """Codex renders a published stdio package before any remote."""
        if isinstance(server_info, dict) and server_info.get("packages"):
            return None
        return super().selected_remote(server_info)

    supports_user_scope: bool = True
    target_name: str = "codex"
    # _write_config creates the config's folder (atomic_write_text), so a project
    # install writes .codex/config.toml even where .codex/ does not exist yet.
    creates_config_dir: bool = True
    mcp_servers_key: str = "mcp_servers"
    refreshes_environment_renders: bool = True

    def __init__(
        self,
        registry_url=None,
        project_root: Path | str | None = None,
        user_scope: bool = False,
    ):
        """Initialize the Codex CLI client adapter.

        Args:
            registry_url (str, optional): URL of the MCP registry.
                If not provided, resolves the MCP_REGISTRY_URL env var,
                then ``apm config set mcp-registry-url``, then the public
                default (see ``registry.client.resolve_mcp_registry_url``).
            project_root: Project root used to resolve project-local Codex
                config paths.
            user_scope: Whether the adapter should resolve user-scope Codex
                config paths instead of project-local paths.
        """
        super().__init__(project_root=project_root, user_scope=user_scope)
        self._rendering_baseline = False
        self.registry_client = SimpleRegistryClient(registry_url)
        self.registry_integration = RegistryIntegration(registry_url)

    def _get_codex_dir(self) -> Path:
        """Return the root directory used for Codex config in the current scope."""
        if self.user_scope:
            from ...integration.targets import resolve_user_root

            return resolve_user_root("codex")
        return self.project_root / ".codex"

    def get_config_path(self) -> str:
        """Get the path to the Codex CLI MCP configuration file.

        Returns:
            str: Path to the scope-resolved Codex config.toml
        """
        return str(self._get_codex_dir() / "config.toml")

    @staticmethod
    def _registry_id_item(server_config: object) -> Item | None:
        """Locate a comment that survives standard, dotted and inline TOML layouts.

        Inline values cannot contain comments, so annotate the whole inline
        entry. Other layouts expose command/url scalar trivia even when their
        parent tables are implicit or split across out-of-order fragments.
        """
        if isinstance(server_config, InlineTable):
            return server_config
        if isinstance(server_config, dict):
            for key in ("command", "url"):
                value = server_config.get(key)
                if isinstance(value, String):
                    return value
        return None

    @classmethod
    def get_registry_id(cls, server_config: dict) -> str | None:
        """Read APM identity metadata without exposing it as a Codex setting.

        Keep reading legacy native IDs for conflict detection; their presence
        alone is not ownership evidence and never authorizes a migration.
        """
        legacy_id = server_config.get("id")
        if isinstance(legacy_id, str) and legacy_id:
            return legacy_id
        item = cls._registry_id_item(server_config)
        if item is None:
            return None
        comment = item.trivia.comment
        if not comment.startswith(_CODEX_REGISTRY_ID_COMMENT):
            return None
        try:
            registry_id, _ = _JSON_DECODER.raw_decode(comment[len(_CODEX_REGISTRY_ID_COMMENT) :])
        except ValueError:
            return None
        return registry_id if isinstance(registry_id, str) and registry_id else None

    @classmethod
    def _annotate_registry_id(cls, server_config: dict, registry_id: str) -> None:
        """Keep UUID matching metadata in an escaped, round-trip TOML comment."""
        item = cls._registry_id_item(server_config)
        if item is None:
            raise ValueError("Codex MCP server must have a string command or url")
        original_comment = item.trivia.comment
        suffix = f" {original_comment}" if original_comment else ""
        item.comment(_CODEX_REGISTRY_ID_COMMENT[2:] + json.dumps(registry_id) + suffix)

    @staticmethod
    def _expand_inline_table(entry: InlineTable) -> Table:
        """Expand an inline container without discarding its values or comments.

        Nested inline comments are invalid TOML, and deleting a middle key can
        leave stray separators in tomlkit. Expand only containers being written
        or owned entries being repaired; keep unrelated child items intact.
        """
        table = tomlkit.table(is_super_table=False)
        for key, value in entry.items():
            table.add(key, value)
        if entry.trivia.comment:
            table.comment(entry.trivia.comment)
        return table

    def _config_is_linked(self) -> bool:
        """Whether the base link policy refuses this scope's ``config.toml``."""
        user_root = self._get_codex_dir() if self.user_scope else None
        return self._is_linked_config(Path(self.get_config_path()), user_root=user_root)

    def _write_config(self, config: dict) -> None:
        """Validate serialized TOML before atomically replacing the native file.

        A config that is, or is reached through, a symlink is refused with
        ``OSError``: it is never written or replaced by a regular file.
        """
        serialized = tomlkit.dumps(config)
        tomlkit.parse(serialized)
        config_path = Path(self.get_config_path())
        if self._config_is_linked():
            raise OSError(symlinked_mcp_config_refusal(config_path))
        from .config_journal import (
            journal_config_write,
            journal_config_written,
            resolved_write_modes,
            restrict_config_after_resolved_write,
            stores_resolved_value,
        )

        journal_config_write(config_path, serialized, lf=True)
        modes = resolved_write_modes(self, config_path, 0o600)
        atomic_write_text(config_path, serialized, **modes)
        if stores_resolved_value(self):
            restrict_config_after_resolved_write(config_path)
        journal_config_written(config_path)
        _log.debug("Codex config written to %s", config_path)

    def migrate_legacy_managed_servers(self, managed_names: set[str]) -> set[str]:
        """Remove unsupported IDs only from entries with recorded APM ownership."""
        if not managed_names or self._config_is_linked():
            return set()
        config = self.get_current_config()
        if config is None:
            return set()
        servers = config.get("mcp_servers", {})
        migrated: set[str] = set()
        for name in sorted(managed_names):
            config_key = self.determine_config_key(name, None)
            entry = servers.get(config_key)
            if not isinstance(entry, dict) or "id" not in entry:
                continue
            registry_id = entry["id"]
            if not isinstance(registry_id, str):
                continue
            if isinstance(servers, InlineTable):
                servers = self._expand_inline_table(servers)
                config["mcp_servers"] = servers
            if isinstance(entry, InlineTable):
                entry = self._expand_inline_table(entry)
                servers[config_key] = entry
            if registry_id:
                self._annotate_registry_id(entry, registry_id)
            del entry["id"]
            migrated.add(name)
        if migrated:
            self._write_config(config)
        return migrated

    def matches_managed_server_config(self, native: object, expected: dict) -> bool:
        """Compare connection identity: the command Codex runs and what it passes.

        Accepts the historical empty-ID spelling without accepting foreign
        identity. Codex's ``enabled`` switch is the user's activation choice,
        not part of the connection, and empty ``args`` or ``env`` equal absent.
        """
        if not isinstance(native, dict) or self.get_registry_id(native):
            return False
        comparable = dict(native)
        if comparable.get("id") == "":
            comparable.pop("id")
        if isinstance(comparable.get("enabled"), bool):
            comparable.pop("enabled")
        return _connection_identity(comparable) == _connection_identity(expected)

    def matches_legacy_managed_server_config(
        self, native: object, expected: dict, *, recorded_write: bool | None = None
    ) -> bool:
        """Recognize a stdio entry written before ``${VAR}`` values moved to ``env_vars``.

        When the lockfile recorded a fingerprint of the earlier write, it is the
        proof: a mismatch means the entry changed after APM wrote it. Without
        one, the older formatter stored either the resolved value or the literal
        reference, so anything else is a manual edit and stays a conflict.
        """
        names = expected.get("env_vars")
        if recorded_write is False:
            return False
        native_env = native.get("env") if isinstance(native, dict) else None
        if not names or not isinstance(native_env, dict) or "env_vars" in native:
            return False
        legacy_env = dict(expected.get("env") or {})
        for name in names:
            value = native_env.get(name)
            if not isinstance(value, str):
                return False
            if recorded_write is None:
                if value not in (f"${{{name}}}", os.getenv(name)):
                    return False
                _log.debug("Codex entry for %s verified without a recorded fingerprint", name)
            legacy_env[name] = value
        legacy = {key: value for key, value in expected.items() if key != "env_vars"}
        legacy["env"] = legacy_env
        return self.matches_managed_server_config(native, legacy)

    def render_server_config(self, server_info: dict, **kwargs) -> dict:
        """Render a baseline without repeating the install-time write warnings."""
        self._rendering_baseline = True
        try:
            return super().render_server_config(server_info, **kwargs)
        finally:
            self._rendering_baseline = False

    def expanded_env_names(self, native: object, requested: dict) -> list[str]:
        """Names the requested entry forwards that the native entry stores as ``env`` values."""
        native_env = native.get("env") if isinstance(native, dict) else None
        if not isinstance(native_env, dict):
            return []
        names = []
        for name in requested.get("env_vars") or []:
            value = native_env.get(name)
            # A stored reference such as ``${VAR}`` never held a secret.
            if value is None or (isinstance(value, str) and _ENV_VAR_RE.fullmatch(value)):
                continue
            names.append(name)
        return names

    def update_config(self, config_updates):
        """Update the Codex CLI MCP configuration.

        Args:
            config_updates (dict): Configuration updates to apply.
        """
        if self._config_is_linked():
            _warn_symlinked_mcp_config(Path(self.get_config_path()))
            return False
        current_config = self.get_current_config()
        if current_config is None:
            return False

        # Ensure mcp_servers section exists
        if "mcp_servers" not in current_config:
            current_config["mcp_servers"] = {}
        elif isinstance(current_config["mcp_servers"], InlineTable):
            current_config["mcp_servers"] = self._expand_inline_table(current_config["mcp_servers"])

        # Apply updates to mcp_servers section
        current_config["mcp_servers"].update(config_updates)

        self._write_config(current_config)
        return True

    def get_current_config(self):
        """Get the current Codex CLI MCP configuration.

        Returns:
            MutableMapping | None: Round-trip-preserving mapping when the file
                exists, empty mapping if it does not exist, or None when an
                existing config cannot be parsed safely.
        """
        config_path = self.get_config_path()

        if not os.path.exists(config_path):
            return {}

        from ...integration.user_config_reader import (
            UnparseableUserConfigError,
            display_path,
            parse_user_toml,
            warn_unparseable_once,
        )

        path = Path(config_path)
        try:
            with open(path, encoding="utf-8") as config_file:
                text = config_file.read()
            shown = display_path(path, None if self.user_scope else self.project_root)
            return parse_user_toml(text, path, shown=shown, tables=("mcp_servers",))
        except (UnparseableUserConfigError, TOMLKitError, UnicodeDecodeError) as exc:
            _log.debug("Failed to parse Codex config at %s", config_path, exc_info=True)
            next_step = (
                "Skipping the config write (could not read or parse it) to avoid data "
                "loss; inspect the file or delete it to reset Codex configuration"
            )
            if isinstance(exc, UnparseableUserConfigError):
                # One named line per file per run, however many readers ask (#5596).
                warn_unparseable_once(exc, path, next_step)
            else:
                library_logger().warning(
                    f"Could not read or parse {config_path}: {exc}. {next_step}", symbol="warning"
                )
            return None
        except OSError:
            _log.debug("Failed to read Codex config at %s", config_path, exc_info=True)
            return None

    def config_from_text(self, text: str, path: Path):
        """The native view of another profile's ``config.toml`` *text* (#5649)."""
        from ...integration.user_config_reader import parse_user_toml

        return parse_user_toml(text, path, tables=("mcp_servers",))

    def configure_mcp_server(
        self,
        server_url,
        server_name=None,
        enabled=True,
        env_overrides=None,
        server_info_cache=None,
        runtime_vars=None,
    ):
        """Configure an MCP server in Codex CLI configuration.

        This method follows the Codex CLI MCP configuration format with
        mcp_servers sections in the TOML configuration.

        Args:
            server_url (str): URL or identifier of the MCP server.
            server_name (str, optional): Name of the server. Defaults to None.
            enabled (bool, optional): Ignored parameter, kept for API compatibility.
            env_overrides (dict, optional): Pre-collected environment variable overrides.
            server_info_cache (dict, optional): Pre-fetched server info to avoid duplicate registry calls.
            runtime_vars (dict, optional): Runtime variable values. Defaults to None.

        Returns:
            bool: True if successful, False otherwise.
        """
        if not server_url:
            library_logger().error("server_url cannot be empty")
            return False

        try:
            server_info = self._fetch_server_info(server_url, server_info_cache)
            if server_info is None:
                return False

            config_key = self.determine_config_key(server_url, server_name, server_info)

            # Generate server configuration with environment variable resolution
            server_config = self._format_server_config(server_info, env_overrides, runtime_vars)

            # Skip if formatter signaled "unsupported" (e.g. SSE remote on Codex)
            if server_config is None:
                return False

            # Registry identity is APM metadata, not a supported native field.
            registry_id = server_info.get("id")
            if isinstance(registry_id, str) and registry_id:
                server_config = tomlkit.item(server_config)
                self._annotate_registry_id(server_config, registry_id)

            # Update configuration using the chosen key
            fingerprint = self.managed_fingerprint(server_config)
            if not self.update_config({config_key: server_config}):
                return False
            self.written_mcp_hashes[server_url] = fingerprint
            # The integrator's install tree reports success once (#3994, #4089).
            return True

        except UnresolvedArgumentReference:
            return False  # the env-reference owner already named the server and variable
        except Exception as e:
            library_logger().error(f"Error configuring MCP server: {e}")
            return False

    def _format_server_config(self, server_info, env_overrides=None, runtime_vars=None):
        """Format server information into Codex CLI MCP configuration format.

        Args:
            server_info (dict): Server information from registry.
            env_overrides (dict, optional): Pre-collected environment variable overrides.
            runtime_vars (dict, optional): Runtime variable values.

        Returns:
            dict | None: Formatted server configuration for Codex CLI, or None if unsupported (e.g. SSE remote).
        """
        if runtime_vars is None:
            runtime_vars = {}

        # Only fields accepted by Codex belong in the native server mapping.
        config = {
            "command": "unknown",
            "args": [],
            "env": {},
        }

        # Self-defined stdio deps carry raw command/args. Route ``env`` and
        # ``args`` through the resolver pipeline so all three placeholder
        # syntaxes (``<VAR>``, ``${VAR}``, ``${env:VAR}``) are resolved at
        # install time before being written to ~/.codex/config.toml.
        # See issue #1266.
        #
        # A value authored as exactly ``${VAR}`` under the key ``VAR`` is the
        # one case that must NOT be resolved and stored: Codex reads those from
        # the launching environment through ``env_vars`` at server start, so the
        # secret never lands in config.toml. See issue #3393.
        raw = self._self_defined_stdio(server_info)
        if raw:
            forwarded_env: list[str] = []
            resolved_env_for_args: dict = {}
            written_env: dict = {}
            if raw.get("env"):
                # Any other reference was refused before rendering
                # (mcp_env_reference.render_refusal): only literals remain.
                literal_env, forwarded_env = self._split_forwarded_stdio_env(raw["env"])
                written_env = self._resolve_environment_variables(
                    literal_env, env_overrides=env_overrides
                )
                # Args resolve against written literals; a forwarded value stays in
                # the environment and is never written as an env value. Only where
                # the row resolves argument references (the private user file) does
                # an arg read a declared forwarded name, as Antigravity's does (#5881).
                resolved_env_for_args = dict(written_env)
                if forwarded_env and adapter_env_reference(self).resolves_argument_references:
                    resolved_env_for_args.update(
                        self._resolve_environment_variables(
                            {name: raw["env"][name] for name in forwarded_env},
                            env_overrides=env_overrides,
                        )
                    )
                self._warn_input_variables(raw["env"], server_info.get("name", ""), "Codex CLI")

            def _process_stdio_arg(arg):
                if isinstance(arg, str):
                    arg = self._resolve_variable_placeholders(
                        arg,
                        resolved_env_for_args,
                        runtime_vars,
                        host_environment=server_info.get(ROOT_AUTHORED_INFO_KEY) is True,
                    )
                return self.normalize_project_arg(arg)

            # Keep the key order the user-scope output has always had; tomlkit
            # still renders scalars and arrays before the [env] sub-table.
            stdio_config: dict = {
                "command": raw["command"],
                "args": [_process_stdio_arg(arg) for arg in raw.get("args") or []],
                "env": written_env,
            }
            self._note_runtime_values(server_info, runtime_vars, stdio_config["args"])
            if raw.get("cwd") is not None:
                stdio_config["cwd"] = raw["cwd"]
            if forwarded_env:
                stdio_config["env_vars"] = forwarded_env
            self._merge_extra(stdio_config, server_info)
            return stdio_config

        # Remote MCP handling.
        # Precedence on Codex when a server publishes BOTH a remote and a stdio
        # package: prefer the stdio package (falls through to the packages branch
        # below). The remote-only branch here handles the streamable-http path
        # and rejects SSE / non-https (except loopback http) / empty-url remotes
        # with explicit warnings.
        remotes = server_info.get("remotes", [])
        packages = server_info.get("packages", [])
        if remotes and not packages:
            remote = self._select_remote_with_url(remotes) or remotes[0]
            server_name = server_info.get("name", "")
            transport = canonical_remote_transport(
                remote, runtime_label="Codex CLI", server_name=server_name
            )
            shape = active_remote_shape(self)
            if not shape.supports(transport):
                return skip_unsupported_remote(self, server_name, transport)

            remote_url = (remote.get("url") or "").strip()
            if not remote_url:
                library_logger().warning(
                    f"Skipping MCP server '{server_name}' for Codex CLI: remote entry "
                    "has an empty url. Set `url:` to the server's streamable-http endpoint.",
                    symbol="warning",
                )
                return None

            try:
                parsed_remote = urlparse(remote_url)
                scheme = parsed_remote.scheme.lower()
                insecure_loopback = scheme == "http" and is_loopback_host(parsed_remote.hostname)
            except ValueError:
                scheme = ""
                insecure_loopback = False
            # Codex CLI itself accepts plain-http loopback URLs (its docs use
            # http://localhost examples), and local dev servers rarely carry
            # certs -- so loopback http is allowed. Any other non-https host is
            # still rejected to avoid cleartext bearer tokens in transit.
            if scheme != "https" and not insecure_loopback:
                library_logger().warning(
                    f"Skipping MCP server '{server_name}' for Codex CLI: remote URL "
                    f"must use https:// (got {scheme or 'no scheme'}). "
                    "Plain http is allowed for loopback addresses only.",
                    symbol="warning",
                )
                return None

            remote_config = shape.render(transport, remote_url)
            http_headers: dict[str, str] = {}
            env_http_headers: dict[str, str] = {}
            bearer_token_env_var = ""
            unsupported_headers: list[str] = []
            for header in remote.get("headers", []):
                h_name = header.get("name", "")
                h_value = header.get("value", "")
                if not (h_name and h_value):
                    continue
                resolved = fill_legacy_placeholders(h_value, env_overrides, runtime_vars)
                bearer = _CODEX_BEARER_VALUE_RE.fullmatch(resolved)
                if bearer and h_name.lower() == _CODEX_BEARER_HEADER:
                    bearer_token_env_var = bearer.group(1)
                    continue
                env_header = _ENV_VAR_RE.fullmatch(resolved)
                if env_header:
                    env_http_headers[h_name] = env_header.group(1)
                    continue
                if _CODEX_UNSUPPORTED_REFERENCE_RE.search(resolved):
                    unsupported_headers.append(h_name)
                    continue
                http_headers[h_name] = resolved
            if unsupported_headers:
                safe_headers = ", ".join(ascii(name)[1:-1] for name in unsupported_headers)
                safe_server = ascii(server_name)[1:-1]
                library_logger().warning(
                    f"Skipping header(s) {safe_headers} of MCP server "
                    f"'{safe_server}' for Codex CLI: Codex reads a header from the "
                    "environment only when the value is exactly ${VAR} or, for "
                    "Authorization, `Bearer ${VAR}`. Literal text around the "
                    "reference, or a shell-style default such as ${VAR:-}, has no "
                    "Codex equivalent; export the whole header value as one variable.",
                    symbol="warning",
                )
            # Scalars precede the sub-tables tomlkit renders for the dict values.
            if bearer_token_env_var:
                remote_config["bearer_token_env_var"] = bearer_token_env_var
            if http_headers:
                remote_config["http_headers"] = http_headers
                self._warn_input_variables(http_headers, server_name, "Codex CLI")
            if env_http_headers:
                remote_config["env_http_headers"] = env_http_headers
            self._merge_extra(remote_config, server_info)
            return remote_config

        if not packages:
            # If no packages are available, this indicates incomplete server configuration
            # This should fail installation with a clear error message
            raise ValueError(
                f"MCP server has no package information available in registry. "
                f"This appears to be a temporary registry issue or the server is remote-only. "
                f"Server: {server_info.get('name', 'unknown')}"
            )

        if packages:
            if remotes:
                # Hybrid registry server: log that Codex prefers the stdio package
                # over the remote endpoint so the precedence is auditable.
                _log.debug(
                    "Codex hybrid server '%s': preferring stdio package over remote endpoint",
                    server_info.get("name", "unknown"),
                )
            # Use the first package for configuration (prioritize npm, then docker, then others)
            package = self._select_best_package(packages)

            if package:
                registry_name = self._infer_registry_name(package)
                package_name = package.get("name", "")
                runtime_hint = package.get("runtime_hint", "")
                runtime_arguments = package.get("runtime_arguments", [])
                package_arguments = package.get("package_arguments", [])
                env_vars = package.get("environment_variables", [])

                # Resolve environment variables first
                resolved_env = self._process_environment_variables(env_vars, env_overrides)

                # Process arguments to extract simple string values
                processed_runtime_args = self._process_arguments(
                    runtime_arguments, resolved_env, runtime_vars
                )
                processed_package_args = self._process_arguments(
                    package_arguments, resolved_env, runtime_vars
                )
                self._note_runtime_values(
                    server_info, runtime_vars, processed_runtime_args + processed_package_args
                )

                # Generate command and args based on package type
                if registry_name == "npm":
                    config["command"] = runtime_hint or "npx"
                    all_args = processed_runtime_args + processed_package_args
                    if all_args:
                        # If runtime_arguments already include the package (bare or
                        # versioned), use them as-is -- they are authoritative from
                        # the registry and may carry a version pin.
                        has_pkg = any(
                            a == package_name or a.startswith(f"{package_name}@") for a in all_args
                        )
                        if has_pkg:
                            config["args"] = all_args
                        else:
                            # Legacy: runtime_arguments don't mention the package,
                            # prepend -y + bare name ourselves.
                            extra_args = [a for a in all_args if a != "-y"]
                            config["args"] = ["-y", package_name] + extra_args  # noqa: RUF005
                    else:
                        config["args"] = ["-y", package_name]
                    # For NPM packages, also use env block for environment variables
                    if resolved_env:
                        config["env"] = resolved_env
                elif registry_name == "docker":
                    config["command"] = "docker"
                    runtime_args = self._ensure_docker_run_args(processed_runtime_args)

                    # For Docker packages in Codex TOML format:
                    # - Ensure all environment variables from resolved_env are represented as -e flags in args
                    # - Put actual environment variable values in separate [env] section
                    # _ensure_docker_env_flags inserts -e flags immediately
                    # before the trailing operand on the assumption that it is
                    # the image, so it must run while the image IS trailing.
                    # Package arguments are the container's own argv and are
                    # appended afterwards, keeping them behind the image per
                    # `docker run [OPTIONS] IMAGE [ARG...]`; folding them in
                    # first pushed the env flags past the image into the
                    # container argv, where docker never applies them.
                    config["args"] = (
                        self._ensure_docker_env_flags(
                            self._ensure_docker_image_arg(runtime_args, package_name),
                            resolved_env,
                        )
                        + processed_package_args
                    )

                    # Environment variables go in separate env section for Codex TOML format
                    if resolved_env:
                        config["env"] = resolved_env
                elif registry_name == "pypi":
                    self._apply_pypi_homebrew_generic_config(
                        config,
                        registry_name,
                        package_name,
                        runtime_hint,
                        processed_runtime_args,
                        processed_package_args,
                        resolved_env,
                    )

        self._merge_extra(config, server_info)
        return config

    def _process_arguments(  # pylint: disable=duplicate-code  # structural similarity with copilot adapter is intentional
        self, arguments, resolved_env=None, runtime_vars=None
    ):
        """Process argument objects to extract simple string values with environment resolution.

        Args:
            arguments (list): List of argument objects from registry.
            resolved_env (dict): Resolved environment variables.
            runtime_vars (dict): Runtime variable values.

        Returns:
            list: List of processed argument strings.
        """
        if resolved_env is None:
            resolved_env = {}
        if runtime_vars is None:
            runtime_vars = {}

        processed = []

        for arg in arguments:
            if isinstance(arg, dict):
                # Extract value from argument object
                arg_type = arg.get("type", "")
                if arg_type == "positional":
                    value = arg.get("value", arg.get("default", ""))
                    if value:
                        # Resolve both environment and runtime variable placeholders with actual values
                        processed_value = self._resolve_variable_placeholders(
                            str(value), resolved_env, runtime_vars
                        )
                        processed.append(processed_value)
                elif arg_type == "named":
                    name = arg.get("name", "")
                    value = arg.get("value", arg.get("default", ""))
                    if isinstance(name, str) and name.startswith("-"):
                        flag_name = name
                        additional_value = value
                    else:
                        flag_name = value
                        additional_value = name
                    if flag_name:
                        processed.append(flag_name)
                        if (
                            additional_value
                            and additional_value != flag_name
                            and not str(additional_value).startswith("-")
                        ):
                            processed_value = self._resolve_variable_placeholders(
                                str(additional_value), resolved_env, runtime_vars
                            )
                            processed.append(processed_value)
                elif not arg_type and "value_hint" in arg:
                    # v0.1 registry format: shared helper handles is_required
                    # guard and {var_name} placeholder substitution.
                    value = process_v01_value_hint_arg(arg, runtime_vars)
                    if value:
                        processed_value = self._resolve_variable_placeholders(
                            value, resolved_env, runtime_vars
                        )
                        processed.append(processed_value)
            elif isinstance(arg, str):
                # Already a string, use as-is but resolve variable placeholders
                processed_value = self._resolve_variable_placeholders(
                    arg, resolved_env, runtime_vars
                )
                processed.append(processed_value)

        return processed

    @staticmethod
    def _split_forwarded_stdio_env(raw_env: dict) -> tuple[dict, list[str]]:
        """Split a self-defined stdio env block into literals and forwarded names.

        Codex reads a stdio server's variables from the environment that launches
        it when they are named in ``env_vars``, so a value written as exactly
        ``${VAR}`` under the key ``VAR`` is never resolved and stored in
        config.toml. Literal values are written to ``[mcp_servers.<name>.env]``.

        Returns:
            tuple: ``(literal_env, forwarded_env)`` -- the entries to resolve and
                the variable names to forward.
        """
        literal_env: dict = {}
        forwarded_env: list[str] = []
        for name, raw_value in raw_env.items():
            if isinstance(raw_value, str):
                reference = _ENV_PLACEHOLDER_RE.fullmatch(raw_value)
                if reference and (reference.group(1) or reference.group(2)) == name:
                    forwarded_env.append(name)
                    continue
            literal_env[name] = raw_value
        return literal_env, forwarded_env

    def _process_environment_variables(self, env_vars, env_overrides=None):
        """Process environment variable definitions and resolve actual values.

        Args:
            env_vars (list): List of environment variable definitions.
            env_overrides (dict, optional): Pre-collected environment variable overrides.

        Returns:
            dict: Dictionary of resolved environment variable values.
        """
        default_github_env = {"GITHUB_TOOLSETS": "context", "GITHUB_DYNAMIC_TOOLSETS": "1"}
        sources: set[str] = set()
        resolved = self._resolve_env_vars_with_prompting(
            env_vars, env_overrides, default_github_env, sources
        )
        from .config_journal import note_resolved_value

        for name in sources:
            note_resolved_value(self, resolved.get(name, ""))  # written as a literal (#5822)
        return resolved

    def _note_runtime_values(self, server_info, runtime_vars, args) -> None:
        """Note runtime-variable values written into *args* that the registry does not declare.

        Runtime variables reach the adapter already collected, without their
        source, so a value differing from the registry's declared ``value`` or
        ``default`` for that variable is the one that came from the environment
        or a prompt (#5822).
        """
        from .config_journal import note_resolved_value, registry_declared_values

        declared = registry_declared_values(server_info)
        rendered = [arg for arg in args if isinstance(arg, str)]
        for name, value in (runtime_vars or {}).items():
            if value and value not in declared.get(name, ()) and any(value in a for a in rendered):
                note_resolved_value(self, value)

    def _ensure_docker_env_flags(self, base_args, env_vars):
        """Ensure all environment variables are represented as -e flags in Docker args.

        For Codex TOML format, Docker args should contain -e flags for ALL environment variables
        that will be available to the container, while actual values go in the [env] section.

        Args:
            base_args (list): Base Docker arguments from registry.
            env_vars (dict): All environment variables that should be available.

        Returns:
            list: Docker arguments with -e flags for all environment variables.
        """
        if not env_vars:
            return base_args

        result = []
        existing_env_vars = set()

        # First pass: collect existing -e flags and build result with existing args
        i = 0
        while i < len(base_args):
            arg = base_args[i]
            result.append(arg)

            # Track existing -e flags
            if arg == "-e" and i + 1 < len(base_args):
                env_var_name = base_args[i + 1]
                existing_env_vars.add(env_var_name)
                result.append(env_var_name)
                i += 2
            else:
                i += 1

        # Second pass: add -e flags for any environment variables not already present
        # Insert them after "run" but before the image name (last argument)
        image_name = result[-1] if result else ""
        if image_name and not image_name.startswith("-"):
            # Remove image name temporarily
            result.pop()

            # Add missing environment variable flags
            for env_name in sorted(env_vars.keys()):
                if env_name not in existing_env_vars:
                    result.extend(["-e", env_name])

            # Add image name back
            result.append(image_name)
        else:
            # If we can't identify image name, just append at the end
            for env_name in sorted(env_vars.keys()):
                if env_name not in existing_env_vars:
                    result.extend(["-e", env_name])

        return result

    def _inject_docker_env_vars(self, args, env_vars):
        """Inject environment variables into Docker arguments as -e flags.

        Args:
            args (list): Original Docker arguments.
            env_vars (dict): Environment variables to inject.

        Returns:
            list: Updated arguments with environment variables injected as -e flags.
        """
        if not env_vars:
            return args

        result = []
        existing_env_vars = set()

        # First pass: collect existing -e flags to avoid duplicates
        i = 0
        while i < len(args):
            if args[i] == "-e" and i + 1 < len(args):
                existing_env_vars.add(args[i + 1])
                i += 2
            else:
                i += 1

        # Second pass: build the result with new env vars injected after "run"
        for i, arg in enumerate(args):  # noqa: B007
            result.append(arg)
            # If this is a docker run command, inject new environment variables after "run"
            if arg == "run":
                for env_name in env_vars.keys():  # noqa: SIM118
                    if env_name not in existing_env_vars:
                        result.extend(["-e", env_name])

        return result
