"""Project audit of claimed MCP entries in a shared user-wide config (#4864).

Some runtimes keep no workspace MCP config: a project install writes one
user-wide file every project of the user shares (Windsurf, Hermes, IntelliJ).
Another project's install can remove an entry there that this project's
lockfile still declares. ``apm audit --ci`` reports each declared entry this
machine's install of the project wrote that is missing from such a file, and a
file it cannot read as unusable, never as a config without servers. The check
only warns: it never fails the audit or changes its exit code. Without that
local write evidence (a fresh clone, a cold CI runner) or with the file absent,
nothing is judged.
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
    from ..install.audit_replay import PreparedCiAuditReplay

CHECK_NAME = "shared-mcp-entries"


def _shared_config(client: Any, project_root: Path) -> Path | None:
    """The user-wide config *client* writes for this project, or None for a workspace one.

    Resolved read-only: audit never creates a runtime's config directory.
    """
    config = Path(client.peek_config_path())
    try:
        inside = config.resolve().is_relative_to(Path(project_root).resolve())
    except OSError:
        inside = False
    return None if inside else config


def _written_here(project_root: Path) -> dict[str, set[str]]:
    """Servers this machine's install of the project recorded writing, by runtime.

    Unusable evidence proves nothing here; ``kept-mcp-entries`` reports it.
    """
    from ..install.mcp.write_receipts import McpWriteReceipts

    try:
        store = McpWriteReceipts.open(project_root, user_scope=False)
    except (OSError, ValueError):
        return {}
    written: dict[str, set[str]] = {}
    for write in store.writes.values():
        written.setdefault(write.runtime, set()).add(write.name)
    return written


def _deployed_for(view: Any, project_root: Path, runtime: str) -> set[str]:
    """Servers install writes for *runtime* from audit's MCP view (consent applied).

    A pair the env-reference owner refuses (a dependency's ``!`` value, a
    reference the harness cannot hold) is never written, so never missing.
    """
    from ..integration.mcp_integrator_install import mcp_servers_for_runtime
    from ..mcp_env_reference import refused_pairs

    admitted = [dep for dep in view.dependencies if dep.name in view.configs]
    refused = {name for name, _ in refused_pairs(view, [runtime], project_root, False)}
    return mcp_servers_for_runtime(admitted, runtime) - refused


def _shared_entry_findings(
    project_root: Path, view: Any, lock: LockFile, targets: Sequence[str]
) -> tuple[list[str], list[str]]:
    """``(missing, unusable)``: this project's servers absent from, or unverifiable in, a
    shared user-wide config. A server counts when the lock claims it there or install
    writes it for that runtime (an identical entry another project wrote is never
    claimed), and this machine recorded this project's install writing it there; a
    deliberate omission never counts, and an absent file is never judged."""
    from ..core.receipt_root import profile_mcp_entries
    from ..factory import ClientFactory
    from ..install.mcp.ownership import _native_config_key

    stored = lock.mcp_configs or {}
    claims = lock.mcp_target_servers or {}
    omitted = set(lock.mcp_omissions or {})
    written = _written_here(project_root)
    missing: list[str] = []
    unusable: list[str] = []
    # An MCP-only runtime (IntelliJ) resolves to another target's profile, so the
    # runtimes the lock claims servers for are judged alongside the profiles; only
    # runtimes this machine recorded writing to are resolved at all.
    claimed = {runtime for runtime, servers in claims.items() if servers}
    for runtime in sorted((set(targets) | claimed) & set(written)):
        try:
            client = ClientFactory.create_client(runtime, project_root=project_root)
        except ValueError:
            continue
        config = _shared_config(client, project_root)
        if config is None or not os.path.lexists(config):
            continue
        names = set(claims.get(runtime, ())) | _deployed_for(view, project_root, runtime)
        names = (names & written.get(runtime, set())) - omitted
        if not names:
            continue
        shown = config.as_posix()
        entries = profile_mcp_entries(client, config)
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
    manifest: Any,
    lock: LockFile,
    targets: Sequence[Any],
    user_scope: bool,
    no_policy: bool,
    prepared_replay: PreparedCiAuditReplay | None = None,
) -> tuple[CheckResult, ...]:
    """Warn about claimed entries missing from, or unverifiable in, shared user-wide configs.

    Warn-only: each result passes (``warned``), so the audit verdict is unchanged.

    *targets* are the audit's resolved target profiles; *manifest* and *no_policy*
    select the same MCP view config-consistency judges, read from
    *prepared_replay*'s modules when audit prepared one. Empty when the project
    declares nothing for a shared user-wide config, so audit
    output is unchanged for every other project. A user-scope audit owns those
    files outright and is not judged here.
    """
    if user_scope:
        return ()
    from .ci_checks import audit_mcp_view

    names = [getattr(target, "name", target) for target in targets]
    project_root = Path(manifest.package_path or Path.cwd())
    modules_root = prepared_replay.modules_root if prepared_replay is not None else None
    view, _ = audit_mcp_view(manifest, lock, modules_root=modules_root, no_policy=no_policy)
    missing, unusable = _shared_entry_findings(project_root, view, lock, names)
    results: list[CheckResult] = []
    if unusable:
        fix = remediation.SHARED_MCP_CONFIG_UNUSABLE
        results.append(
            CheckResult(
                name=CHECK_NAME,
                passed=True,
                warned=True,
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
                passed=True,
                warned=True,
                message=(
                    f"{len(missing)} MCP entr(ies) this project declares are missing from a "
                    f"shared user-wide config -- {fix.clause()}"
                ),
                remediations=(fix,),
                details=missing,
            )
        )
    return tuple(results)
