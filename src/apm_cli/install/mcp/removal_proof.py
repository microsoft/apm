"""The removal proof every MCP native-entry removal reads (#4792).

Split from :mod:`apm_cli.install.mcp.ownership`, which keeps the baseline
comparator and the refusing wrapper ``require_removable_mcp_connections``.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any


def mcp_removal_conflicts(
    client: Any,
    names: set[str],
    stored_configs: dict[str, dict],
    native_hashes: dict[str, str] | None = None,
    *,
    text: str | None = None,
) -> list[str]:
    """The *names* whose native entry does not prove APM's unchanged content (sorted).

    The one ownership check every MCP removal reads (#4792). Masked adapters are
    compared in masked space through the recorded fingerprint. Callers that keep
    and report instead of refusing read this directly; removal paths that refuse
    use :func:`require_removable_mcp_connections`. *text* is the config a
    cleaner already read: the check reads the same bytes it will rewrite,
    so proof costs no extra I/O.
    """
    from apm_cli.install.mcp.ownership import (
        NativeMcpConnectionState,
        compare_native_mcp_connection,
    )

    existing = _existing_servers(client, text) if names else {}
    return [
        name
        for name in sorted(names)
        if compare_native_mcp_connection(
            client,
            name,
            requested_info=None,
            stored_config=stored_configs.get(name),
            managed=True,
            existing_configs=existing,
            native_hash=(native_hashes or {}).get(name),
            removal=True,
        )
        is NativeMcpConnectionState.CONFLICT
    ]


def render_lock_baseline(
    client: Any, info: dict, native: object, native_hash: str | None, *, lock_only: bool
) -> dict:
    """Render *info* as the baseline of *native*, proving an unrenderable one by fingerprint.

    A locked declaration carries no root grant to read the host environment, so
    a root server's launcher-argument reference cannot render from it (#5881).
    On a lock-only comparison (no requested render) the entry is then APM's only
    when the recorded fingerprint proves it; otherwise the refusal stands, and
    the entry is kept and reported.
    """
    from apm_cli.mcp_env_reference import UnresolvedArgumentReference

    try:
        return client.render_server_config(info)
    except UnresolvedArgumentReference:
        if (
            lock_only
            and isinstance(native, dict)
            and client.proves_managed_fingerprint(native, native_hash)
        ):
            return client.managed_server_config(native)
        raise


def _existing_servers(client: Any, text: str | None) -> dict:
    """The server table of *client*'s config: *text* when a cleaner read it, else the file."""
    from apm_cli.core.conflict_detector import MCPConflictDetector

    if text is None:
        return MCPConflictDetector(client).get_existing_server_configs()
    from apm_cli.integration.user_config_reader import config_view_from_text

    view = config_view_from_text(client, text, Path(client.peek_config_path()))
    return MCPConflictDetector(client).server_table(view) or {}


def _declares_self_defined(stored_config: object) -> bool:
    """Whether a locked declaration re-renders the entry APM wrote (a baseline)."""
    from apm_cli.models.dependency.mcp import MCPDependency

    if not isinstance(stored_config, dict):
        return False
    try:
        return MCPDependency.from_dict(stored_config).is_self_defined
    except (KeyError, TypeError, ValueError):
        return False


def unrecorded_mcp_claims(
    runtime: str,
    client: Any,
    names: set[str],
    stored_configs: dict[str, dict],
    native_hashes: dict[str, str] | None,
) -> set[str]:
    """The claims in *names* that carry no baseline of any kind (#4792, ruling A).

    APM 0.25.0 to 0.34.x recorded a registry server's claim without a native
    fingerprint, and a registry declaration cannot re-render the entry offline,
    so nothing proves the entry is APM's unchanged write. Such a claim is kept
    and reported, never removed. Runtimes whose cleanup already ran this owner
    in v0.40.2 refused this shape and keep refusing it: Claude Code, Codex,
    project Copilot (which shares Claude's ``.mcp.json``) and every registry
    ``mcp_json`` target (Pi).
    """
    from apm_cli.integration.targets import KNOWN_TARGETS

    profile = KNOWN_TARGETS.get(runtime)
    if (
        runtime in ("claude", "codex")
        or (runtime == "copilot" and not getattr(client, "user_scope", False))
        or (profile is not None and profile.mcp_json is not None)
    ):
        return set()
    hashes = native_hashes or {}
    return {
        name
        for name in names
        if not hashes.get(name) and not _declares_self_defined(stored_configs.get(name))
    }


def keep_unrecorded_mcp_claims(
    runtime: str,
    client: Any,
    names: set[str],
    stored_configs: dict[str, dict],
    native_hashes: dict[str, str] | None,
    *,
    text: str | None = None,
    path: str | None = None,
) -> set[str]:
    """Report each unrecorded claim whose entry is still configured; return them all.

    The caller removes none of the returned names and retires their claims, so
    the next run is silent. The warning names the server and file only, never
    the entry's contents.
    """
    from apm_cli.adapters.client._remote_shapes import harness_label
    from apm_cli.core.remediation import kept_note
    from apm_cli.install.mcp.ownership import _native_config_key
    from apm_cli.utils.console import _rich_warning
    from apm_cli.utils.diagnostics import printable_ascii_text

    kept = unrecorded_mcp_claims(runtime, client, names, stored_configs, native_hashes)
    if not kept:
        return kept
    existing = _existing_servers(client, text)
    path = printable_ascii_text(path or str(client.peek_config_path()))
    for name in sorted(kept):
        if _native_config_key(client, name, stored_config=stored_configs.get(name)) in existing:
            _rich_warning(
                kept_note(
                    f"MCP server '{printable_ascii_text(name)}' in {path}",
                    f"it is still configured for {harness_label(runtime)}, but this "
                    "lockfile predates the record APM needs to prove it wrote that "
                    "entry unchanged",
                    f"Remove it from {path} by hand if you no longer want it.",
                ),
                symbol="warning",
            )
    return kept


def proves_recorded_mcp_write(
    client: Any, entries: Mapping[str, Any] | None, key: str | None, recorded: str | None
) -> bool:
    """Whether the entry at the exact native *key* is the one APM recorded writing.

    The removal proof for a machine-local write receipt (#4737, #4864), which
    holds no declaration for :func:`mcp_removal_conflicts` to compare: the
    entry still matches the fingerprint recorded when APM wrote it, under the
    key it wrote. Masked adapters compare in masked space through that
    fingerprint. *entries* is the config's server table the caller read.
    """
    native = (entries or {}).get(key) if key else None
    return (
        client is not None
        and isinstance(native, dict)
        and client.proves_managed_fingerprint(native, recorded)
    )
