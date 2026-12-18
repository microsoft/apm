"""``apm audit --ci``'s ``kept-mcp-entries`` check (#4737, #4864).

Two sources feed it. The lockfile's claims the manifest no longer selects
come from the one claim verdict ``install --frozen`` also refuses on
(:mod:`apm_cli.install.mcp.kept_verdict`); that finding never reads this
machine's write receipts. Entries an install kept without a lockfile, and a
refused deselection's dropped claims, come from those receipts and are
reported only where they exist.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..core import remediation
from .models import CheckResult

if TYPE_CHECKING:
    from ..deps.lockfile import LockFile
    from ..install.mcp.kept_verdict import ClaimVerdict


def audit_claims(
    manifest: Any,
    lock: LockFile,
    project_root: Path,
    *,
    user_scope: bool,
    prepared_replay: Any = None,
    no_policy: bool = False,
) -> ClaimVerdict:
    """The claim verdict for the declarations audit judges (the same view config-consistency reads)."""
    from ..install.mcp.kept_verdict import ClaimVerdict, claim_verdict, undecided_servers
    from .ci_checks import audit_mcp_view

    if not lock.mcp_target_servers:
        return ClaimVerdict()
    modules_root = prepared_replay.modules_root if prepared_replay is not None else None
    view, _ = audit_mcp_view(
        manifest,
        lock,
        modules_root=modules_root,
        no_policy=no_policy,
        effective_sources=prepared_replay.service_sources if prepared_replay is not None else None,
    )
    return claim_verdict(
        lock,
        view.configs,
        project_root=project_root,
        user_scope=user_scope,
        undecided=undecided_servers(view, lock),
    )


def kept_mcp_entries(
    project_root: Path,
    lock: LockFile,
    *,
    user_scope: bool,
    lockless: bool = False,
    claims: ClaimVerdict | None = None,
) -> tuple[CheckResult, ...]:
    """Report MCP entries APM kept and no longer deploys.

    Empty when nothing was kept, so audit output is unchanged for every other project.
    """
    from ..install.mcp.kept_verdict import kept_fix, kept_remedy
    from ..install.mcp.unowned_writes import unclaimed_mcp_writes
    from ..install.mcp.write_receipts import kept_mcp_writes, unusable_mcp_evidence

    kept = kept_mcp_writes(
        project_root, user_scope=user_scope, managed=lock.mcp_servers, configs=lock.mcp_configs
    )
    details = [f"MCP server {write.name!a} in {config} ({write.runtime})" for write, config in kept]
    if not lockless:
        # A refused deselection's dropped claim this machine's evidence still lists (#4864).
        claimed = {runtime: set(names) for runtime, names in lock.mcp_target_servers.items()}
        details.extend(
            f"MCP server {write.name!a} in {config} ({write.runtime}): APM no longer deploys "
            + (
                "it there and wrote it as it stands; the next install removes it"
                if retirable
                else "it there and cannot confirm it is the entry APM wrote"
            )
            for write, config, retirable in unclaimed_mcp_writes(
                project_root, user_scope=user_scope, claimed=claimed, configs=lock.mcp_configs
            )
        )
    # Without a lockfile, unusable evidence keeps every entry it lists, so it is
    # reported; with one, only evidence an earlier lockless install met (and
    # kept every entry for) is still reported.
    unusable = unusable_mcp_evidence(project_root, user_scope=user_scope, noted_only=not lockless)
    if unusable is not None:
        details.append(unusable)
    claimed_kept = claims.kept if claims is not None else []
    if not details and not claimed_kept:
        return ()
    if claimed_kept:
        # The lockfile's kept claims: the remedy frozen install prints, byte for byte;
        # findings from this machine's records get their own sentence.
        message = kept_remedy(len(claimed_kept), user_scope=user_scope)
        if details:
            message += (
                f"; {len(details)} more MCP finding(s) from this machine's records -- "
                f"{remediation.KEPT_MCP_ENTRIES.clause()}"
            )
        fix = kept_fix(user_scope=user_scope)
    else:
        message = (
            f"{len(details)} MCP finding(s): APM kept entries it wrote and no longer deploys -- "
            f"{remediation.KEPT_MCP_ENTRIES.clause()}"
        )
        fix = remediation.KEPT_MCP_ENTRIES
    check = CheckResult(
        name="kept-mcp-entries",
        passed=False,
        message=message,
        remediations=(fix,),
        details=[entry.detail() for entry in claimed_kept] + details,
    )
    return (check,)
