"""The lock baseline APM records for an MCP entry it wrote, derived from the entry itself.

Stale-removal tests seed a native config and expect APM to remove its entry. Since
#4792 every removal goes through the ownership check, so a test supplies what a
real lock carries for an entry APM wrote: the declaration and the recorded
fingerprint of the native entry. Edited or foreign entries are never proven here;
build those baselines by hand.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any


def _client_user_scope(runtime: str, user_scope: bool, scope: Any) -> bool:
    """The scope ``MCPIntegrator.remove_stale`` opens *runtime*'s client at."""
    from apm_cli.core.scope import InstallScope

    if runtime == "intellij":
        return True
    if runtime == "vscode":
        return False
    if runtime == "copilot":
        return scope is not InstallScope.PROJECT
    if runtime == "codex":
        return user_scope
    return user_scope or scope is InstallScope.USER


def owned_baseline(
    runtimes: str | Iterable[str],
    names: Iterable[str],
    *,
    project_root: Path | str | None = None,
    user_scope: bool = False,
    scope: Any = None,
) -> dict[str, Any]:
    """``stored_configs`` and ``native_hashes`` proving each seeded entry is APM's.

    Call it after seeding the config and inside the same patches the
    ``remove_stale`` call runs under; pass its result as keyword arguments.
    """
    from apm_cli.core.conflict_detector import MCPConflictDetector
    from apm_cli.factory import ClientFactory
    from apm_cli.install.mcp.fingerprint import managed_fingerprint_of
    from apm_cli.install.mcp.ownership import _native_config_key

    stored = {name: {"name": name} for name in names}
    hashes: dict[str, dict[str, str]] = {}
    for runtime in [runtimes] if isinstance(runtimes, str) else runtimes:
        client = ClientFactory.create_client(
            runtime,
            project_root=project_root,
            user_scope=_client_user_scope(runtime, user_scope, scope),
        )
        existing = MCPConflictDetector(client).get_existing_server_configs()
        recorded: dict[str, str] = {}
        for name, declaration in stored.items():
            native = existing.get(_native_config_key(client, name, stored_config=declaration))
            if isinstance(native, dict):
                recorded[name] = managed_fingerprint_of(
                    client, client.managed_server_config(native)
                )
        hashes[runtime] = recorded
    return {"stored_configs": stored, "native_hashes": hashes}
