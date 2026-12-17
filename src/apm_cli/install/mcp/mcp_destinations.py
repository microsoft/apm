"""Where an active MCP claim sits: its resolved config file and native key (#6655).

Two claims are one native entry when they resolve to the same file and key,
whichever runtime wrote it and whatever name declares it. A pending retirement
at such a destination is settled, never removed.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any


def mcp_destination_file(path: str) -> str:
    """The canonical form of an MCP config file path: resolved, normcased (#6655)."""
    return os.path.normcase(os.path.realpath(path))


def active_mcp_destinations(
    target_servers: Mapping[str, Iterable[str]],
    configs: Mapping[str, Any],
    project_root: Path,
    *,
    user_scope: bool,
    declared_on: Iterable[str] = (),
) -> set[tuple[str, str]]:
    """``(config file, native key)`` of every active MCP claim, on every runtime.

    Two claims are the same native entry when they resolve to one file and one
    key, whichever runtime wrote it and whatever name declares it: a pending
    retirement there is settled, never removed (#6655). A declaration that
    selects a runtime in *declared_on* counts as a claim there too, before the
    install records it (an identical entry it found is up to date, not new).
    """
    from apm_cli.install.mcp.kept_verdict import declares_runtime

    claims = {runtime: set(names) for runtime, names in target_servers.items()}
    for runtime in declared_on:
        claims.setdefault(runtime, set()).update(
            name for name, declaration in configs.items() if declares_runtime(declaration, runtime)
        )
    return _destinations(claims, configs, project_root, user_scope=user_scope)


def _destinations(
    claims: Mapping[str, Iterable[str]],
    configs: Mapping[str, Any],
    project_root: Path,
    *,
    user_scope: bool,
) -> set[tuple[str, str]]:
    from apm_cli.factory import ClientFactory
    from apm_cli.install.mcp.ownership import _native_config_key as native_config_key

    destinations: set[tuple[str, str]] = set()
    for runtime, names in sorted(claims.items()):
        try:
            client = ClientFactory.create_client(
                runtime, project_root=project_root, user_scope=user_scope
            )
            path = client.peek_config_path()
        except (ValueError, OSError):
            continue
        if not path:
            continue
        config = mcp_destination_file(path)
        for name in names:
            stored = configs.get(name) if isinstance(configs, Mapping) else None
            destinations.add((config, native_config_key(client, name, stored_config=stored)))
    return destinations
