"""One notice when a project install writes a user-wide MCP config (#7323).

Hermes (``~/.hermes/config.yaml``) and Windsurf (``~/.codeium/windsurf/mcp_config.json``)
have no workspace MCP config: every workspace reads the one file in the home
directory, so a project install that writes there reaches all of them. The
adapter flag ``user_wide_config_display`` names such a runtime; this module turns
the writes an install journaled into the one warning, and names the same files
in a dry run.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any


def _user_wide_clients(runtimes: Iterable[str], project_root: Path) -> dict[str, tuple[Any, str]]:
    """``runtime -> (client, absolute config path)`` for each user-wide *runtime*.

    The path is the file the adapter resolves (``$HERMES_HOME`` honoured), never the
    adapter's display spelling.
    """
    from apm_cli.factory import ClientFactory

    found: dict[str, tuple[Any, str]] = {}
    for runtime in dict.fromkeys(runtimes):
        if not ClientFactory.user_wide_config_display(runtime):
            continue
        try:
            client = ClientFactory.create_client(
                runtime, project_root=project_root, user_scope=False
            )
            path = Path(client.peek_config_path()).absolute().as_posix()
        except (ValueError, OSError, TypeError):
            continue
        found[runtime] = (client, path)
    return found


def user_wide_configs(runtimes: Iterable[str], project_root: Path) -> dict[str, tuple[str, str]]:
    """``runtime -> (absolute config path, servers key)`` for each user-wide *runtime*."""
    return {
        runtime: (path, str(getattr(client, "mcp_servers_key", "mcpServers")))
        for runtime, (client, path) in _user_wide_clients(runtimes, project_root).items()
    }


def user_wide_display(runtime: str, project_root: Path) -> str | None:
    """The user-wide config *runtime* writes, ``~/``-relative under HOME, else absolute."""
    found = _user_wide_clients([runtime], project_root).get(runtime)
    if found is None:
        return None
    path = Path(found[1])
    try:
        return "~/" + path.relative_to(Path.home().absolute()).as_posix()
    except ValueError:
        return path.as_posix()


def user_wide_notice(
    written: Iterable[tuple[str, str, dict | None]], project_root: Path, *, bundle: bool
) -> str | None:
    """The one warning naming the user-wide configs *written* ``(runtime, server, info)`` reached.

    Each server is named by the native key the adapter wrote it under (a registry
    ``owner/name`` is keyed ``name``). For a local bundle it adds that uninstalling
    it leaves those entries and how to remove them by hand. ``None`` when no write
    went to a user-wide config.
    """
    from apm_cli.install.mcp.ownership import _native_config_key

    writes = list(written)
    clients = _user_wide_clients((runtime for runtime, _name, _info in writes), project_root)
    keys: dict[str, list[str]] = {}
    for runtime, name, info in writes:
        if runtime not in clients:
            continue
        native = _native_config_key(clients[runtime][0], name, requested_info=info)
        names = keys.setdefault(runtime, [])
        if native not in names:
            names.append(native)
    if not keys:
        return None
    named = "; ".join(
        f"{clients[runtime][1]} "
        f"({getattr(clients[runtime][0], 'mcp_servers_key', 'mcpServers')}: {', '.join(names)})"
        for runtime, names in keys.items()
    )
    message = (
        "Project install wrote MCP servers to a user-wide config that every workspace "
        f"reads, not only this project: {named}."
    )
    if bundle:
        message += (
            " Uninstalling the bundle does not remove them; to remove one, delete its entry "
            "under that key in the file."
        )
    return message


def preview_user_wide_mcp(
    logger: Any, mcp_deps: Iterable[Any], runtimes: Iterable[Any], project_root: Path
) -> None:
    """Name in a dry run each user-wide MCP config *mcp_deps* would be written to."""
    from apm_cli.install.config_writes import writing_runtimes

    deps = list(mcp_deps)
    if not deps:
        return
    reached = writing_runtimes([getattr(rt, "name", rt) for rt in runtimes], deps, None)
    for path, _key in user_wide_configs(reached, project_root).values():
        logger.tree_item(f"{path} (user-wide MCP config: every workspace reads it)")
