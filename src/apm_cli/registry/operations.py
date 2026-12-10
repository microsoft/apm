"""MCP server operations and installation logic."""

import logging
import os
import sys
from pathlib import Path

import requests

from ..core.token_manager import GitHubTokenManager
from ..utils.console import _rich_info
from ..utils.diagnostics import printable_ascii_text
from .client import SimpleRegistryClient

logger = logging.getLogger(__name__)

_GITHUB_MCP_SERVER = "io.github.github/github-mcp-server"
_GITHUB_MCP_PAT_ENV_NAME = "GITHUB_PERSONAL_ACCESS_TOKEN"


def _registry_recovery_hint(registry_client: SimpleRegistryClient) -> str:
    """Return source-specific recovery guidance for custom registry failures."""
    source = getattr(registry_client, "registry_source", None)
    if source == "flag":
        return "verify the --registry URL and registry reachability"
    if source == "env":
        return "verify MCP_REGISTRY_URL and registry reachability"
    if source == "config":
        return "verify the configured registry URL and registry reachability"
    return "verify MCP_REGISTRY_URL or the configured registry URL and registry reachability"


def _environment_value(var_name: str, var_info: dict) -> str | None:
    """The environment's value for a variable, unless it may only take a declared value."""
    if var_info.get("declared_only"):
        return None
    return os.getenv(var_name)


def _may_prompt(var_info: dict) -> bool:
    """A declared-only (project-scope) variable is asked for only on a terminal."""
    return not var_info.get("declared_only") or sys.stdin.isatty()


def _prompt_text(var_name: str, description: str, var_info: dict) -> str:
    text = f"  {var_name}" + (f" ({description})" if description else "")
    if var_info.get("declared_only") and var_info.get("saved_in"):
        text += f" [saved in {var_info['saved_in']}]"
    return text


def _note_ignored_environment(variables: dict[str, dict]) -> None:
    """Name, once, each project-scope variable whose environment value is not used."""
    from apm_cli.core.remediation import MCP_RUNTIME_ENV_IGNORED

    for var_name, var_info in sorted(variables.items()):
        if var_info.get("declared_only") and var_name in os.environ:
            _rich_info(
                f"Ignoring ${printable_ascii_text(var_name)} from the environment for "
                "project-scope MCP server "
                f"'{printable_ascii_text(var_info.get('server', ''))}'; "
                f"{MCP_RUNTIME_ENV_IGNORED.clause()}.",
                symbol="info",
            )


class MCPServerOperations:
    """Handles MCP server operations like conflict detection and installation status."""

    def __init__(self, registry_url: str | None = None, registry_source: str | None = None):
        """Initialize MCP server operations.

        Args:
            registry_url: Optional registry URL override.
            registry_source: Optional source label for recovery text.
        """
        self.registry_client = SimpleRegistryClient(registry_url, registry_source=registry_source)

    def check_servers_needing_installation(
        self,
        target_runtimes: list[str],
        server_references: list[str],
        project_root: Path | str | None = None,
        user_scope: bool = False,
        max_workers: int = 4,
        server_info_cache: dict[str, dict] | None = None,
    ) -> list[str]:
        """Check which MCP servers actually need installation across target runtimes.

        This method checks the actual MCP configuration files to see which servers
        are already installed by comparing server IDs (UUIDs), not names.

        WS2b (#1116): per-server registry lookups run in parallel via a bounded
        ThreadPoolExecutor (uv-inspired, cap 4).

        Args:
            target_runtimes: List of target runtimes to check
            server_references: List of MCP server references (names or IDs)
            project_root: Project root used to resolve project-local client config
                paths when checking install status.
            user_scope: Whether to inspect user-scope config instead of
                project-local config for runtimes that support it.
            max_workers: Max parallel lookups (default 4).

        Returns:
            List of server references that need installation in at least one runtime
        """
        from concurrent.futures import ThreadPoolExecutor

        # Pre-load installed IDs per runtime (O(R) reads instead of O(S*R))
        installed_by_runtime: dict[str, set[str]] = {
            runtime: self._get_installed_server_ids(
                [runtime],
                project_root=project_root,
                user_scope=user_scope,
            )
            for runtime in target_runtimes
        }

        def _check_one(server_ref: str) -> tuple[str, bool]:
            """Return (server_ref, needs_install)."""
            try:
                server_info = None
                if server_info_cache is not None:
                    server_info = server_info_cache.get(server_ref)
                if server_info is None:
                    server_info = self.registry_client.find_server_by_reference(server_ref)
                if not server_info:
                    return (server_ref, True)
                server_id = server_info.get("id")
                if not server_id:
                    return (server_ref, True)
                for runtime in target_runtimes:
                    if server_id not in installed_by_runtime[runtime]:
                        return (server_ref, True)
                return (server_ref, False)
            except Exception:
                return (server_ref, True)

        servers_needing_installation: list[str] = []
        workers = min(max_workers, len(server_references)) if server_references else 1
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="mcp-check") as executor:
            for ref, needs_install in executor.map(_check_one, server_references):
                if needs_install:
                    servers_needing_installation.append(ref)

        return servers_needing_installation

    def _get_installed_server_ids(
        self,
        target_runtimes: list[str],
        project_root: Path | str | None = None,
        user_scope: bool = False,
    ) -> set[str]:
        """Get all installed server IDs across target runtimes.

        Args:
            target_runtimes: List of runtimes to check
            project_root: Project root used to resolve project-local client config
                paths while inspecting installed server IDs.
            user_scope: Whether to inspect user-scope config instead of
                project-local config for runtimes that support it.

        Returns:
            Set of server IDs that are currently installed
        """
        installed_ids = set()

        # Import here to avoid circular imports
        try:
            from ..core.conflict_detector import object_server_table
            from ..factory import ClientFactory
        except ImportError:
            return installed_ids

        for runtime in target_runtimes:
            try:
                client = ClientFactory.create_client(
                    runtime,
                    project_root=project_root,
                    user_scope=user_scope,
                )
                config = client.get_current_config()

                if isinstance(config, dict):
                    if runtime == "copilot":
                        # Copilot config stores servers in its mcpServers object.
                        mcp_servers = object_server_table(config, "mcpServers") or {}
                        for server_name, server_config in mcp_servers.items():  # noqa: B007
                            if isinstance(server_config, dict):
                                server_id = server_config.get("id")
                                if server_id:
                                    installed_ids.add(server_id)

                    elif runtime == "codex":
                        from ..adapters.client.codex import CodexClientAdapter

                        # Codex stores servers as mcp_servers.{name} sections in config.toml
                        mcp_servers = object_server_table(config, "mcp_servers") or {}
                        for server_name, server_config in mcp_servers.items():  # noqa: B007
                            if isinstance(server_config, dict):
                                server_id = CodexClientAdapter.get_registry_id(server_config)
                                if server_id:
                                    installed_ids.add(server_id)

                    elif runtime == "vscode":
                        # VS Code stores project-local MCP config in .vscode/mcp.json
                        # under the top-level "servers" key. Keep legacy fallbacks for
                        # older settings.json-style structures when present.
                        for key in ("servers", "mcpServers"):
                            mcp_servers = object_server_table(config, key) or {}
                            for server_name, server_config in mcp_servers.items():  # noqa: B007
                                if isinstance(server_config, dict):
                                    server_id = (
                                        server_config.get("id")
                                        or server_config.get("serverId")
                                        or server_config.get("server_id")
                                    )
                                    if server_id:
                                        installed_ids.add(server_id)

                    elif runtime == "claude":
                        # Claude Code stores servers under top-level mcpServers in either
                        # project .mcp.json or user ~/.claude.json -- the adapter normalizes
                        # both shapes to {"mcpServers": {...}} via get_current_config.
                        mcp_servers = object_server_table(config, "mcpServers") or {}
                        for server_name, server_config in mcp_servers.items():  # noqa: B007
                            if isinstance(server_config, dict):
                                server_id = server_config.get("id")
                                if server_id:
                                    installed_ids.add(server_id)

            except Exception:  # noqa: S112
                # If we can't read a runtime's config, skip it
                continue

        return installed_ids

    def validate_servers_exist(
        self,
        server_references: list[str],
        max_workers: int = 4,
        *,
        fail_closed: bool = False,
        server_info_cache: dict[str, dict] | None = None,
    ) -> tuple[list[str], list[str]]:
        """Validate that all servers exist in the registry before attempting installation.

        This implements fail-fast validation similar to npm's behavior.
        Network errors are treated as transient -- the server is assumed valid
        so a flaky registry API does not block installation.

        WS2b (#1116): lookups run in parallel via a bounded ThreadPoolExecutor
        (uv-inspired).  Each registry HTTP call is independent; results are
        collected in submission order via ``executor.map``.

        Args:
            server_references: List of MCP server references to validate
            max_workers: Max parallel HTTP lookups (default 4).
            fail_closed: Raise on registry network errors instead of assuming
                the reference is valid.
            server_info_cache: Optional destination for successfully resolved
                server documents.

        Returns:
            Tuple of (valid_servers, invalid_servers)
        """
        from concurrent.futures import ThreadPoolExecutor, as_completed

        valid_servers: list[str] = []
        invalid_servers: list[str] = []

        def _validate_one(server_ref: str) -> tuple[str, bool, dict | None]:
            """Return the reference, validity, and resolved server document."""
            try:
                server_info = self.registry_client.find_server_by_reference(server_ref)
                return (server_ref, server_info is not None, server_info)
            except requests.RequestException:
                if fail_closed or getattr(self.registry_client, "_is_custom_url", False):
                    from apm_cli.registry.client import (
                        mcp_registry_recovery_hint,
                        redact_mcp_registry_url,
                    )

                    registry_url = redact_mcp_registry_url(self.registry_client.registry_url)
                    source = getattr(
                        self.registry_client,
                        "registry_url_source",
                        getattr(self.registry_client, "registry_source", "explicit"),
                    )
                    if getattr(self.registry_client, "_is_custom_url", False):
                        recovery = mcp_registry_recovery_hint(source)
                    else:
                        recovery = "Check network connectivity and registry reachability."
                    raise RuntimeError(  # noqa: B904
                        f"Could not reach MCP registry at {registry_url} while validating "
                        f"server '{server_ref}'. {recovery}"
                    )
                logger.debug(
                    "Registry lookup failed for %s, assuming valid (transient error)",
                    server_ref,
                    exc_info=True,
                )
                return (server_ref, True, None)

        workers = min(max_workers, len(server_references)) if server_references else 1
        results: dict[str, tuple[bool, dict | None]] = {}
        executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="mcp-validate")
        futures = {executor.submit(_validate_one, ref): ref for ref in server_references}
        try:
            for future in as_completed(futures):
                ref, is_valid, server_info = future.result()
                results[ref] = (is_valid, server_info)
        except Exception:
            for future in futures:
                future.cancel()
            executor.shutdown(wait=True, cancel_futures=True)
            raise
        else:
            executor.shutdown(wait=True)

        for ref in server_references:
            if ref in results:
                is_valid, server_info = results[ref]
                if is_valid:
                    valid_servers.append(ref)
                    if server_info_cache is not None and server_info is not None:
                        server_info_cache[ref] = server_info
                else:
                    invalid_servers.append(ref)

        return valid_servers, invalid_servers

    def batch_fetch_server_info(
        self,
        server_references: list[str],
        max_workers: int = 4,
    ) -> dict[str, dict | None]:
        """Batch fetch server info for all servers to avoid duplicate registry calls.

        Each registry lookup is independent. Lookups run in a bounded
        ThreadPoolExecutor (same pattern as ``check_servers_needing_installation``)
        and results are collected in submission order via ``executor.map``.
        The shared registry client's ``find_server_by_reference`` must support
        concurrent calls. Callers must not change the client's configuration
        until the batch completes.

        Args:
            server_references: List of MCP server references
            max_workers: Requested parallel lookups; clamped to 4.

        Returns:
            Dictionary mapping server reference to server info (or None if not found)
        """
        from concurrent.futures import ThreadPoolExecutor

        def _fetch_one(server_ref: str) -> tuple[str, dict | None]:
            try:
                return (server_ref, self.registry_client.find_server_by_reference(server_ref))
            except Exception:
                return (server_ref, None)

        server_info_cache: dict[str, dict | None] = {}
        if not server_references:
            return server_info_cache

        workers = min(max(1, max_workers), 4, len(server_references))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="mcp-fetch") as executor:
            for server_ref, server_info in executor.map(_fetch_one, server_references):
                server_info_cache[server_ref] = server_info

        return server_info_cache

    def collect_runtime_variables(
        self,
        server_references: list[str],
        server_info_cache: dict[str, dict | None] = None,  # noqa: RUF013
        *,
        project_scope: bool = False,
        saved_in: str = "",
    ) -> dict[str, str]:
        """Collect runtime variables from runtime_arguments.variables fields.

        These are NOT environment variables but CLI argument placeholders that need
        to be substituted directly into the command arguments (e.g., {ado_org}).

        Args:
            server_references: List of MCP server references
            server_info_cache: Pre-fetched server info to avoid duplicate registry calls

        Returns:
            Dictionary mapping runtime variable names to their values

        At project scope a non-secret variable takes only its declared value or
        an answer (prompted on a terminal and saved in *saved_in*), never a value
        from the environment: the project file is shared. Without a terminal, a
        variable with no declared value stays unset and its server is skipped.
        """
        collected_runtime_vars = {}  # var_name -> {description, required, etc.}

        # Use cached server info if available, otherwise fetch on-demand
        if server_info_cache is None:
            server_info_cache = self.batch_fetch_server_info(server_references)

        # Collect all unique runtime variables from runtime_arguments
        for server_ref in server_references:
            try:
                server_info = server_info_cache.get(server_ref)
                if not server_info:
                    continue

                # Extract variables from both registry argument phases.
                packages = server_info.get("packages", [])
                for package in packages:
                    if isinstance(package, dict):
                        for field_name in ("runtime_arguments", "package_arguments"):
                            for arg in package.get(field_name, []):
                                if isinstance(arg, dict) and "variables" in arg:
                                    variables = arg.get("variables", {})
                                    if not isinstance(variables, dict):
                                        continue
                                    for var_name, var_info in variables.items():
                                        if isinstance(var_info, dict):
                                            configured_value = var_info.get("value")
                                            if configured_value in (None, ""):
                                                configured_value = var_info.get(
                                                    "default",
                                                    "",
                                                )
                                            if configured_value and not isinstance(
                                                configured_value,
                                                str,
                                            ):
                                                continue
                                            secret = (
                                                var_info.get(
                                                    "is_secret", var_info.get("isSecret", False)
                                                )
                                                is True
                                            )
                                            if project_scope and secret:
                                                # A project file never holds it (the
                                                # env-reference owner skips the server):
                                                # nothing is prompted, read or filled.
                                                continue
                                            # Keyed by name: servers sharing a variable
                                            # name share its value.
                                            collected_runtime_vars[var_name] = {
                                                "description": var_info.get("description", ""),
                                                "required": var_info.get(
                                                    "is_required",
                                                    var_info.get("isRequired", True),
                                                ),
                                                "value": configured_value,
                                                "secret": secret,
                                                "declared_only": project_scope,
                                                "saved_in": saved_in,
                                                "server": str(
                                                    server_info.get("name") or server_ref
                                                ),
                                            }

            except Exception:  # noqa: S112
                # Skip servers we can't analyze
                continue

        _note_ignored_environment(collected_runtime_vars)
        # Prompt user for collected runtime variables.
        if collected_runtime_vars:
            return self._prompt_for_environment_variables(
                collected_runtime_vars,
                prompt_defaults=True,
            )

        return {}

    def collect_environment_variables(
        self,
        server_references: list[str],
        server_info_cache: dict[str, dict | None] = None,  # noqa: RUF013
        token_eligible: frozenset[str] = frozenset(),
    ) -> dict[str, str]:
        """Collect environment variables needed by the specified servers.

        Args:
            server_references: List of MCP server references
            server_info_cache: Pre-fetched server info to avoid duplicate registry calls

        Returns:
            Dictionary mapping environment variable names to their values
        """
        shared_env_vars = {}
        collected_env_vars = {}  # var_name -> {description, required, optional value, etc.}
        # var_name -> (registry name, token-eligible reference) of each declaring server
        declared_by: dict[str, set[tuple[str, bool]]] = {}

        # Use cached server info if available, otherwise fetch on-demand
        if server_info_cache is None:
            server_info_cache = self.batch_fetch_server_info(server_references)

        # Collect all unique environment variables needed
        for server_ref in server_references:
            try:
                server_info = server_info_cache.get(server_ref)
                if not server_info:
                    continue
                declarer = (
                    str(server_info.get("name") or server_ref),
                    server_ref in token_eligible,
                )

                # Extract environment variables from Docker args (legacy support)
                if "docker" in server_info and "args" in server_info["docker"]:
                    docker_args = server_info["docker"]["args"]
                    if isinstance(docker_args, list):
                        for arg in docker_args:
                            if isinstance(arg, str) and arg.startswith("${") and arg.endswith("}"):
                                var_name = arg[2:-1]  # Remove ${ and }
                                declared_by.setdefault(var_name, set()).add(declarer)
                                if var_name not in collected_env_vars:
                                    collected_env_vars[var_name] = {
                                        "description": f"Environment variable for {server_info.get('name', server_ref)}",
                                        "required": True,
                                    }

                # Check packages for environment variables (preferred method)
                packages = server_info.get("packages", [])
                for package in packages:
                    if isinstance(package, dict):
                        # Try both camelCase and snake_case field names
                        env_vars = package.get("environmentVariables", []) or package.get(
                            "environment_variables", []
                        )
                        for env_var in env_vars:
                            if isinstance(env_var, dict) and "name" in env_var:
                                var_name = env_var["name"]
                                var_info = {
                                    "description": env_var.get("description", ""),
                                    "required": env_var.get(
                                        "required", env_var.get("is_required", True)
                                    ),
                                }
                                default_value = env_var.get("value", "")
                                if default_value:
                                    var_info["value"] = default_value
                                required = var_info["required"] is not False
                                existing_value = os.getenv(var_name)
                                if required or existing_value or default_value:
                                    declared_by.setdefault(var_name, set()).add(declarer)
                                    collected_env_vars[var_name] = var_info
                                else:
                                    logger.debug(
                                        "Skipping optional MCP env var %s for %s: no value/default; omitted from runtime config",
                                        var_name,
                                        server_ref,
                                    )

            except Exception:  # noqa: S112
                # Skip servers we can't analyze
                continue

        for var_name, var_info in collected_env_vars.items():
            var_info["declared_by"] = frozenset(declared_by.get(var_name, ()))

        # Prompt user for collected environment variables.
        if collected_env_vars:
            shared_env_vars = self._prompt_for_environment_variables(collected_env_vars)

        return shared_env_vars

    def _prompt_for_environment_variables(
        self,
        required_vars: dict[str, dict],
        *,
        prompt_defaults: bool = False,
    ) -> dict[str, str]:
        """Prompt user for registry-provided variables.

        Args:
            required_vars: Dictionary mapping var names to their metadata
            prompt_defaults: Prompt for required defaults instead of applying
                them silently. Runtime argument variables use this so a registry
                default remains an overrideable suggestion.

        Returns:
            Dictionary mapping variable names to their values
        """
        env_vars = {}

        # Check if we're in E2E test mode or CI environment - don't prompt interactively
        is_e2e_tests = os.getenv("APM_E2E_TESTS", "").lower() in ("1", "true", "yes")
        is_ci_environment = any(
            os.getenv(var) for var in ["CI", "GITHUB_ACTIONS", "TRAVIS", "JENKINS_URL", "BUILDKITE"]
        )

        if is_e2e_tests or is_ci_environment:
            # In E2E tests or CI, provide reasonable defaults instead of prompting
            for var_name in sorted(required_vars.keys()):
                var_info = required_vars[var_name]
                existing_value = _environment_value(var_name, var_info)
                required = var_info.get("required", True) is not False
                default_value = var_info.get("value", "")

                if existing_value:
                    env_vars[var_name] = existing_value
                elif default_value:
                    env_vars[var_name] = default_value
                elif not required:
                    continue
                else:  # noqa: PLR5501
                    # Provide sensible defaults for known variables
                    if var_name == "GITHUB_DYNAMIC_TOOLSETS":
                        env_vars[var_name] = "1"  # Enable dynamic toolsets for GitHub MCP server
                    elif var_info.get("declared_only"):
                        continue  # no declared value: the server is skipped
                    elif var_name == _GITHUB_MCP_PAT_ENV_NAME and var_info.get("declared_by") == {
                        (_GITHUB_MCP_SERVER, True)
                    }:
                        # Only the GitHub MCP server's documented token variable.
                        env_vars[var_name] = (
                            GitHubTokenManager().get_token_for_purpose("modules") or ""
                        )
                    else:
                        # For other variables, use empty string or reasonable default
                        env_vars[var_name] = ""

            return env_vars

        try:
            # Try to use Rich for better prompts
            from rich.prompt import Prompt

            from apm_cli.utils.console import new_console

            console = new_console()
            console.print(
                "Registry runtime variables needed:"
                if prompt_defaults
                else "Environment variables needed:",
                style="cyan",
            )

            for var_name in sorted(required_vars.keys()):
                var_info = required_vars[var_name]
                description = var_info.get("description", "")
                required = var_info.get("required", True) is not False
                default_value = var_info.get("value", "")

                # Check if already set in environment
                existing_value = _environment_value(var_name, var_info)

                if existing_value:
                    console.print(f"  [+] {var_name}: [dim]using existing value[/dim]")
                    env_vars[var_name] = existing_value
                elif default_value and not (prompt_defaults and required and _may_prompt(var_info)):
                    if var_info.get("secret", False) is True:
                        _rich_info(f"Using registry default for secret MCP variable '{var_name}'.")
                    env_vars[var_name] = default_value
                elif not required or not _may_prompt(var_info):
                    continue
                else:
                    # Determine if this looks like a password/secret
                    is_sensitive = var_info.get("secret", False) is True or any(
                        keyword in var_name.lower()
                        for keyword in ["password", "secret", "key", "token", "api"]
                    )

                    prompt_text = _prompt_text(var_name, description, var_info)

                    prompt_default = "" if is_sensitive else default_value
                    value = Prompt.ask(
                        prompt_text,
                        default=prompt_default,
                        show_default=bool(prompt_default),
                        password=is_sensitive,
                    )
                    if not value and is_sensitive:
                        value = default_value

                    env_vars[var_name] = value

            console.print()

        except ImportError:
            # Fallback to simple input
            import click

            click.echo(
                "Registry runtime variables needed:"
                if prompt_defaults
                else "Environment variables needed:"
            )

            for var_name in sorted(required_vars.keys()):
                var_info = required_vars[var_name]
                description = var_info.get("description", "")
                required = var_info.get("required", True) is not False
                default_value = var_info.get("value", "")

                existing_value = _environment_value(var_name, var_info)

                if existing_value:
                    click.echo(f"  [+] {var_name}: using existing value")
                    env_vars[var_name] = existing_value
                elif default_value and not (prompt_defaults and required and _may_prompt(var_info)):
                    if var_info.get("secret", False) is True:
                        _rich_info(f"Using registry default for secret MCP variable '{var_name}'.")
                    env_vars[var_name] = default_value
                elif not required or not _may_prompt(var_info):
                    continue
                else:
                    prompt_text = _prompt_text(var_name, description, var_info)

                    # Simple input for fallback
                    is_sensitive = var_info.get("secret", False) is True or any(
                        keyword in var_name.lower()
                        for keyword in ["password", "secret", "key", "token", "api"]
                    )
                    prompt_default = "" if is_sensitive else default_value

                    value = click.prompt(
                        prompt_text,
                        hide_input=is_sensitive,
                        default=prompt_default,
                        show_default=bool(prompt_default),
                    )
                    if not value and is_sensitive:
                        value = default_value
                    env_vars[var_name] = value

            click.echo()

        return env_vars
