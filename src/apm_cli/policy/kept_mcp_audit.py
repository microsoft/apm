"""``apm audit --ci``'s ``kept-mcp-entries`` check (#4737, #4864).

Two sources feed it. The lockfile's claims the manifest no longer selects
come from the one claim verdict ``install --frozen`` also refuses on
(:mod:`apm_cli.install.mcp.kept_verdict`); that finding never reads this
machine's write receipts. Entries an install kept without a lockfile, and a
refused deselection's dropped claims, come from those receipts and are
reported only where they exist.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from dataclasses import replace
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
    from ..install.mcp.pending_retirement import pending_mcp_verdicts
    from .ci_checks import audit_mcp_view

    modules_root = prepared_replay.modules_root if prepared_replay is not None else None
    view, _ = audit_mcp_view(manifest, lock, modules_root=modules_root, no_policy=no_policy)
    from ..install.mcp.mcp_destinations import (
        UNRESOLVED_RUNTIMES,
        held_everywhere,
        mcp_runtime_selection,
    )

    # The runtimes install selects, from the one source both read (#6655); with MCP
    # declared and no target that takes it, install refuses: nothing is promised (#7092).
    # "Declared" is the dependency list install's MCP stage collects (view.dependencies),
    # never the config baseline: bundle-owned baselines and only-apm omissions differ.
    from ..integration.mcp_integrator_install import declares_runtime_mcp

    declares_mcp = bool(view.dependencies) and declares_runtime_mcp(view.dependencies)
    selected_runtimes = mcp_runtime_selection(
        project_root, user_scope=user_scope, manifest=manifest, declares_mcp=declares_mcp
    )
    # A pending row's config that cannot be read is reported, never read as absence;
    # an entry a current declaration selects is held, as the next install holds it.
    unreadable: list[tuple[str, str, str, str]] = []
    pending = pending_mcp_verdicts(
        lock,
        project_root,
        user_scope=user_scope,
        unreadable=unreadable,
        selected_runtimes=selected_runtimes,
        declared_configs=view.configs,
    )
    from functools import partial

    from ..install.mcp.mcp_destinations import held_destinations

    held = partial(
        held_destinations,
        lock.mcp_target_servers,
        lock.mcp_configs,
        project_root,
        user_scope=user_scope,
        selected_runtimes=selected_runtimes,
        manifest_targets=lock.manifest_targets,
        declared_configs=view.configs,
    )
    if selected_runtimes is UNRESOLVED_RUNTIMES:
        held = held_everywhere  # that install refuses before any cleanup (#6655)
    if not lock.mcp_target_servers:
        return ClaimVerdict(
            user_scope=user_scope, pending=pending, unreadable=unreadable, held=held
        )
    verdict = claim_verdict(
        lock,
        view.configs,
        project_root=project_root,
        user_scope=user_scope,
        undecided=undecided_servers(view, lock),
    )
    verdict.pending = pending
    verdict.held = held
    verdict.unreadable.extend(unreadable)
    return verdict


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
        # The lockfile's own pending row judges its entry first, as install does.
        for runtime, name, config, proven in claims.pending if claims is not None else ():
            claimed.setdefault(runtime, set()).add(name)
            if not proven:
                details.append(
                    f"MCP server {name!a} in {config} ({runtime}): APM no longer deploys it "
                    "there and cannot confirm it is the entry APM wrote"
                )
        details.extend(
            f"MCP server {write.name!a} in {config} ({write.runtime}): APM no longer deploys "
            + (
                "it there and wrote it as it stands; the next install removes it"
                if retirable
                else "it there and cannot confirm it is the entry APM wrote"
            )
            for write, config, retirable in unclaimed_mcp_writes(
                project_root,
                user_scope=user_scope,
                claimed=claimed,
                configs=lock.mcp_configs,
                held=claims.held if claims is not None else None,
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
    # The audited scope's form: a user-scope audit never prints a project command.
    kept_entries = remediation.KEPT_MCP_ENTRIES.for_scope(user_scope=user_scope)
    if claimed_kept:
        # The lockfile's kept claims: the remedy frozen install prints, byte for byte;
        # findings from this machine's records get their own sentence.
        message = kept_remedy(len(claimed_kept), user_scope=user_scope)
        if details:
            message += (
                f"; {len(details)} more MCP finding(s) from this machine's records -- "
                f"{kept_entries.clause()}"
            )
        fix = kept_fix(user_scope=user_scope)
    else:
        message = (
            f"{len(details)} MCP finding(s): APM kept entries it wrote and no longer deploys -- "
            f"{kept_entries.clause()}"
        )
        fix = kept_entries
    check = CheckResult(
        name="kept-mcp-entries",
        passed=False,
        message=message,
        remediations=(fix,),
        details=[entry.detail() for entry in claimed_kept] + details,
    )
    return (check,)


def pending_mcp_retirements(check: Callable[..., CheckResult]) -> Callable[..., CheckResult]:
    """config-consistency reads the lockfile's pending-retirement MCP rows (#4864).

    Each pending row (a refused deselection's fingerprint, kept outside
    ``mcp_target_servers``) whose entry still matches is one informational note
    and never fails the check (an entry that differs is a kept-mcp-entries
    finding); any other MCP row outside the claims fails it.
    """

    @functools.wraps(check)
    def checked(manifest: Any, lock: LockFile, **kwargs: Any) -> CheckResult:
        from ..core._deployment_legacy import pending_mcp_rows

        # The audit's scope binds the stray-row remedy even when no claims were judged.
        user_scope = bool(kwargs.pop("user_scope", False))
        result = check(manifest, lock, **kwargs)
        claims = kwargs.get("claims")
        notes = tuple(
            f"MCP server {name!a} in {config} ({runtime}): pending retirement -- "
            "apm.lock.yaml keeps the fingerprint APM last wrote there and the entry "
            "still matches it; the next install removes it"
            for runtime, name, config, proven in (claims.pending if claims is not None else ())
            if proven
        )
        strays = [
            f"MCP server {name!a} ({runtime}): apm.lock.yaml records a deployment that no "
            "claim and no pending retirement covers"
            for runtime, names in sorted(pending_mcp_rows(lock, fingerprinted=False).items())
            for name in sorted(names)
        ]
        if strays:
            # Install reconciles the user lockfile only at user scope (-g).
            fix = remediation.MCP_ROW_UNCLAIMED.for_scope(
                user_scope=user_scope or (claims is not None and claims.user_scope)
            )
            result = replace(
                result,
                passed=False,
                message=result.message
                if not result.passed
                else f"{len(strays)} MCP config inconsistenc(ies) -- {fix.clause()}",
                details=[*result.details, *strays],
                remediations=(*result.remediations, fix),
            )
        return replace(result, notes=(*result.notes, *notes)) if notes else result

    return checked
