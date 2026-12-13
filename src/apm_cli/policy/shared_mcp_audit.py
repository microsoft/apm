"""Project audit of claimed MCP entries in a shared user-wide config (#4864).

Some runtimes keep no workspace MCP config: a project install writes one
user-wide file every project of the user shares (Windsurf, Hermes, IntelliJ).
Another project's install can remove an entry there that this project's
lockfile still declares. ``apm audit --ci`` reports each declared entry missing
from such a file, and a file it cannot read as unusable, never as a config
without servers.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..core import remediation
from .models import CheckResult

if TYPE_CHECKING:
    from ..deps.lockfile import LockFile

CHECK_NAME = "shared-mcp-entries"


def _shared_config(client: Any, project_root: Path) -> Path | None:
    """The user-wide config *client* writes for this project, or None for a workspace one."""
    config = Path(client.get_config_path())
    try:
        inside = config.resolve().is_relative_to(Path(project_root).resolve())
    except OSError:
        inside = False
    return None if inside else config


def _declared_for(lock: LockFile, runtime: str) -> set[str]:
    """The lock's declared servers *runtime* receives (a declaration's ``targets:`` apply)."""
    from ..integration.mcp_integrator_install import mcp_servers_for_runtime
    from ..models.dependency.mcp import MCPDependency

    stored = lock.mcp_configs or {}
    dependencies: list[Any] = []
    for name in lock.mcp_servers or ():
        try:
            config = stored.get(name)
            dependencies.append(
                MCPDependency.from_dict(config) if isinstance(config, dict) else name
            )
        except (KeyError, TypeError, ValueError):
            dependencies.append(name)
    return mcp_servers_for_runtime(dependencies, runtime)


def _shared_entry_findings(
    project_root: Path, lock: LockFile, targets: Sequence[str]
) -> tuple[list[str], list[str]]:
    """``(missing, unusable)``: this project's servers absent from, or unverifiable in, a
    shared user-wide config. A server counts when the lock claims it there or declares
    it for that runtime (an identical entry another project wrote is never claimed);
    a deliberate omission never counts."""
    from ..core.receipt_root import profile_mcp_entries
    from ..factory import ClientFactory
    from ..install.mcp.ownership import _native_config_key

    stored = lock.mcp_configs or {}
    claims = lock.mcp_target_servers or {}
    omitted = set(lock.mcp_omissions or {})
    missing: list[str] = []
    unusable: list[str] = []
    for runtime in sorted(set(targets)):
        names = (set(claims.get(runtime, ())) | _declared_for(lock, runtime)) - omitted
        if not names:
            continue
        try:
            client = ClientFactory.create_client(runtime, project_root=project_root)
        except ValueError:
            continue
        config = _shared_config(client, project_root)
        if config is None:
            continue
        shown = config.as_posix()
        entries = profile_mcp_entries(client, config) if os.path.lexists(config) else {}
        if entries is None:
            unusable.append(
                f"{runtime} MCP config {shown} cannot be read, so the "
                f"{len(names)} MCP server(s) this project declares there cannot be verified"
            )
            continue
        missing.extend(
            f"MCP server {name!a} ({runtime}): this project declares it, but it is "
            f"missing from {shown}"
            for name in sorted(names)
            if _native_config_key(client, name, stored_config=stored.get(name)) not in entries
        )
    return missing, unusable


def check_shared_mcp_entries(
    project_root: Path, lock: LockFile, targets: Sequence[Any], user_scope: bool
) -> tuple[CheckResult, ...]:
    """Report claimed entries missing from, or unverifiable in, shared user-wide configs.

    *targets* are the audit's resolved target profiles. Empty when the project
    declares nothing for a shared user-wide config, so audit
    output is unchanged for every other project. A user-scope audit owns those
    files outright and is not judged here.
    """
    if user_scope:
        return ()
    names = [getattr(target, "name", target) for target in targets]
    missing, unusable = _shared_entry_findings(project_root, lock, names)
    results: list[CheckResult] = []
    if unusable:
        fix = remediation.SHARED_MCP_CONFIG_UNUSABLE
        results.append(
            CheckResult(
                name=CHECK_NAME,
                passed=False,
                message=(f"{len(unusable)} shared MCP config(s) cannot be read -- {fix.clause()}"),
                remediations=(fix,),
                details=unusable,
            )
        )
    if missing:
        fix = remediation.SHARED_MCP_ENTRY_MISSING
        results.append(
            CheckResult(
                name=CHECK_NAME,
                passed=False,
                message=(
                    f"{len(missing)} MCP entr(ies) this project declares are missing from a "
                    f"shared user-wide config -- {fix.clause()}"
                ),
                remediations=(fix,),
                details=missing,
            )
        )
    return tuple(results)
