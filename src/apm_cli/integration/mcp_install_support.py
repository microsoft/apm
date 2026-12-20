"""Leaf helpers for MCP install: registry validation, remote-transport skips and native-entry edits.

Moved verbatim from ``mcp_integrator_install.py`` for file-length headroom; ``mcp_integrator_install``
re-exports every name, so callers keep importing from there.
"""

from __future__ import annotations

import builtins
from pathlib import Path
from typing import TYPE_CHECKING, Any

from apm_cli.install.errors import (
    InstallFailureAlreadyRendered,
)
from apm_cli.integration.mcp_registry_hints import (
    CHOOSING_MCP_REGISTRY_DOCS_URL,  # noqa: F401 -- re-exported for tests
    _emit_registry_choice_hint,
    _registry_choice_hint_is_safe,
)

if TYPE_CHECKING:
    pass


# Precedence layers a direct ``apm install --mcp NAME`` can resolve from. The
# manifest-only ``explicit`` layer (an apm.yml ``registry:`` URL) keeps its
# existing guidance.
_DIRECT_INSTALL_REGISTRY_SOURCES = frozenset({"default", "flag", "env", "config"})


def _validate_registry_servers(
    operations: Any,
    server_names: list[str],
    *,
    dependency_count: int,
    verbose: bool,
    logger: Any,
    fail_closed: bool = False,
    suggest_registry_choice: bool = False,
    server_info_cache: dict[str, dict] | None = None,
    retry_args: tuple[str, ...] = (),
) -> list[str]:
    """Validate registry identities and raise before any target write."""
    # Name the registry: one install can look up servers in several (#4244).
    registry_url = getattr(getattr(operations, "registry_client", None), "registry_url", None)
    if isinstance(registry_url, str):
        from apm_cli.registry.client import redact_mcp_registry_url

        logger.mcp_lookup_heartbeat(
            len(server_names), registry=redact_mcp_registry_url(registry_url)
        )
    else:
        logger.mcp_lookup_heartbeat(len(server_names))
    if verbose:
        logger.verbose_detail(f"Validating {dependency_count} registry servers...")
    if fail_closed:
        valid_servers, invalid_servers = operations.validate_servers_exist(
            server_names,
            fail_closed=True,
            server_info_cache=server_info_cache,
        )
    else:
        valid_servers, invalid_servers = operations.validate_servers_exist(
            server_names,
            server_info_cache=server_info_cache,
        )
    if invalid_servers:
        from apm_cli.registry import client as registry_api

        registry_client = operations.registry_client
        registry_url = registry_api.redact_mcp_registry_url(registry_client.registry_url)
        logger.error(
            f"Server(s) not found in registry {registry_url}: {', '.join(invalid_servers)}"
        )
        registry_source = getattr(registry_client, "registry_url_source", None)
        if (
            suggest_registry_choice
            and registry_source in _DIRECT_INSTALL_REGISTRY_SOURCES
            and _registry_choice_hint_is_safe(invalid_servers, retry_args)
        ):
            _emit_registry_choice_hint(
                logger,
                invalid_servers,
                registry_url=registry_url,
                registry_source=registry_source,
                retry_args=retry_args,
            )
        elif registry_source == "explicit":
            logger.progress(
                "Set MCP_REGISTRY_URL to this endpoint, then run "
                "'apm mcp search <query>' to find available servers"
            )
        else:
            logger.progress("Run 'apm mcp search <query>' to find available servers")
        raise RuntimeError(f"Cannot install {len(invalid_servers)} missing server(s)")
    return valid_servers


# Server names skipped for at least one runtime in this install run (reported
# in the summary as skipped, never as configured).
SKIPPED_SERVERS: builtins.set[str] = builtins.set()


def render_skipped(
    client: Any,
    name: str,
    server_info: dict,
    warn: Any,
    runtime_vars: dict | None = None,
    declaration: object = None,
) -> bool:
    """Warn once and return True when the writer skips *server_info* for *client*.

    The one admission the MCP stage applies per runtime before it writes: a
    value the harness refuses, then a remote transport it cannot load. An
    install and its dry run both ask it, so a dry run lists only what is written.
    """
    from apm_cli.adapters.client._remote_shapes import (
        skip_unsupported_remote,
        unsupported_remote_transport,
    )
    from apm_cli.mcp_env_reference import refuses_render

    if refuses_render(client, server_info, warn, runtime_vars, declaration):
        return True
    transport = unsupported_remote_transport(client, server_info)
    if transport is None:
        return False
    skip_unsupported_remote(client, name, transport, warn=warn)
    return True


def _skip_unsupported_remote_transport(
    runtime: str,
    name: str,
    server_info: dict | None,
    logger: Any,
    *,
    project_root: Any,
    user_scope: bool,
    stored_config: dict | None = None,
    managed_target_servers: dict[str, set[str]] | None = None,
    native_hashes: dict[str, dict[str, str]] | None = None,
    registry_info: bool = False,
    runtime_vars: dict | None = None,
    declaration: object = None,
) -> bool:
    """Warn and skip a remote whose transport *runtime* cannot load (never claimed).

    Under ``--frozen`` a pair deferred because the lockfile never claimed it
    (``is_frozen_unrecorded_mcp_pair``) is refused here when its transport turns
    out to be supported, so a frozen install never writes a new claim.

    Runs before any native comparison or write, so the server is not rendered
    or recorded for that runtime and the install continues. An entry an earlier
    APM release wrote for it (proven by fingerprint or an earlier render) is
    removed and its claim dropped; any other same-name entry is left alone.
    """
    if not isinstance(server_info, dict):
        return False
    from apm_cli.factory import ClientFactory
    from apm_cli.install.mcp.native_runtimes import retire_runtime_claim
    from apm_cli.install.mcp.ownership import is_frozen_unrecorded_mcp_pair

    try:
        client = ClientFactory.create_client(
            runtime, project_root=project_root, user_scope=user_scope
        )
    except ValueError:
        return False
    if not render_skipped(client, name, server_info, logger.warning, runtime_vars, declaration):
        if is_frozen_unrecorded_mcp_pair(name, runtime):
            from apm_cli.install.errors import frozen_unrecorded_reason
            from apm_cli.install.service import frozen_services_error

            raise frozen_services_error([frozen_unrecorded_reason("MCP", name, runtime)])
        return False
    SKIPPED_SERVERS.add(name)
    retire_runtime_claim(
        client,
        runtime,
        name,
        server_info if registry_info else None,
        logger,
        stored_config=stored_config,
        managed_target_servers=managed_target_servers,
        native_hashes=native_hashes,
    )
    return True


def _remove_native_entry(client: Any, key: str, logger: Any) -> None:
    """Remove exactly *key* from *client*'s native MCP config, failing loudly."""
    from apm_cli.adapters.client._remote_shapes import remote_shape_of
    from apm_cli.adapters.client.hermes import HermesClientAdapter
    from apm_cli.adapters.client.opencode import V2_MCP_SETTINGS, OpenCodeClientAdapter
    from apm_cli.integration.mcp_integrator import (
        _clean_hermes_mcp_config,
        _clean_json_mcp_config,
        _clean_toml_mcp_config,
    )

    path = Path(client.get_config_path())
    label = f"{remote_shape_of(client).label} MCP config"
    if isinstance(client, HermesClientAdapter):
        _clean_hermes_mcp_config(path, {key}, logger, fail_on_write_error=True)
        return
    if path.suffix == ".toml":
        _clean_toml_mcp_config(
            path, {key}, label, logger=logger, use_rich=False, fail_on_write_error=True
        )
        return
    nested: dict[str, Any] = {}
    if isinstance(client, OpenCodeClientAdapter):
        # OpenCode v2 keeps servers under mcp.servers beside the v1 entries.
        nested = {
            "nested_servers": OpenCodeClientAdapter.native_v2_servers,
            "nested_settings": V2_MCP_SETTINGS,
        }
    _clean_json_mcp_config(
        path,
        {key},
        logger,
        label,
        servers_key=client.mcp_servers_key,
        trailing_newline=client.json_config_trailing_newline,
        fail_on_write_error=True,
        **nested,
    )


def _migrate_intellij_managed_config(
    target_runtimes: list[str],
    managed_target_servers: dict[str, set[str]] | None,
    *,
    project_root,
    user_scope: bool,
    logger,
    stored_configs: dict | None = None,
    native_hashes: dict[str, dict[str, str]] | None = None,
) -> None:
    """Route provenance-owned IntelliJ path migration through its adapter.

    Each obsolete copy is proven by the ownership owner before it moves (#4792).
    """
    if "intellij" not in target_runtimes or managed_target_servers is None:
        return
    from apm_cli.factory import ClientFactory

    client = ClientFactory.create_client(
        "intellij",
        project_root=project_root,
        user_scope=user_scope,
    )
    from apm_cli.adapters.client.intellij import IntelliJConfigError
    from apm_cli.install.mcp.removal_proof import migration_owner_check

    owned = builtins.set(managed_target_servers.get("intellij", set()))
    try:
        migrated = client.migrate_legacy_managed_servers(
            owned,
            verify=migration_owner_check(
                "intellij",
                client,
                owned,
                stored_configs or {},
                (native_hashes or {}).get("intellij"),
            ),
        )
    except IntelliJConfigError as exc:
        logger.error(str(exc))
        raise InstallFailureAlreadyRendered(str(exc)) from exc
    if migrated:
        count = len(migrated)
        logger.success(
            f"Migrated {count} IntelliJ MCP server{'s' if count != 1 else ''} "
            f"to {client.get_config_path()}",
            symbol="check",
        )
