"""The team lockfile records only the team's harnesses (#5955).

``apm.lock.yaml`` is shared through git, so the deployment records an install
writes into it are those of the team set (apm.yml ``targets:``), never a
developer's one-off ``--target``. This module is the single seam between the
lockfile phase and that rule: the phase hands it the run's records and it
applies the team's view to the lockfile.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.install.context import InstallContext


def team_records(ctx: InstallContext, records: dict, prior_ledger) -> dict:
    """Keep only the team's deployment records (declared mode)."""
    from apm_cli.core.target_detection import lock_records_for, split_declared_targets
    from apm_cli.models.apm_package import package_target_selection

    package = getattr(ctx, "apm_package", None)
    if package is None:
        return records
    from apm_cli.install import empty_team
    from apm_cli.install.overlay_state import in_git_checkout

    # Outside git there is no team/personal split: the lock records what was
    # deployed, as before team targets (legacy behaviour, #5955 record). A declared
    # empty team (``targets: []``) records no harness output anywhere (req-mf-030 (b)).
    if not in_git_checkout(ctx.project_root) and not empty_team.declared(ctx):
        return records
    from apm_cli.core.scope import InstallScope

    override = getattr(ctx, "target_override", None)
    user_scope = getattr(ctx, "scope", None) is InstallScope.USER
    split = split_declared_targets(
        package_target_selection(package), override, user_scope=user_scope
    )
    return lock_records_for(split, records, prior_ledger.records if prior_ledger else ())


def apply_team_records(
    ctx: InstallContext,
    lockfile: LockFile,
    records: dict,
    prior_ledger,
    authoritative_empty: bool,
) -> None:
    """Write the run's deployment records into *lockfile*, as the team sees them.

    *authoritative_empty* writes an empty record set (a package whose deploy
    completed with no files) instead of leaving the lockfile's rows untouched.
    """
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.core.deployment_state import DeploymentLedger
    from apm_cli.install.harness_overlay import route_personal_records

    # A developer's personal harness records go to the per-clone receipt (S4).
    records = route_personal_records(ctx, records, prior_ledger)

    records = team_records(ctx, records, prior_ledger)
    records = {**records, **_kept_promoted_records(ctx, records)}
    if records or authoritative_empty:
        DeploymentLedgerCodec.apply_to_lockfile(DeploymentLedger(records=records), lockfile)


def _kept_promoted_records(ctx: InstallContext, records: dict) -> dict:
    """Team records for a promoted harness's files the developer edited and the deploy
    kept (#6608 QL F-C): the lock records the team's render (this run's render, else the
    receipt's digest of what APM wrote), never the local edit, so a teammate's --frozen
    replays it (8eW4)."""
    kept = tuple(getattr(ctx, "promoted_kept", ()) or ())
    claims = getattr(ctx, "promoted_claims", None) or {}
    if not kept or not claims:
        return {}
    from posixpath import dirname

    from apm_cli.core.deployment_state import DeploymentLocator, DeploymentRecord, LocatorKind
    from apm_cli.core.target_detection import split_declared_targets
    from apm_cli.install.overlay_state import promoted_harness
    from apm_cli.models.apm_package import package_target_selection

    package = getattr(ctx, "apm_package", None)
    if package is None:
        return {}
    team = split_declared_targets(package_target_selection(package), None).team
    taken = {record.locator.value for record in records.values()}
    added: dict = {}
    for path in kept:
        claim = claims.get(path)
        harness = promoted_harness(ctx.project_root, path, team) if claim else None
        if not claim or not claim[0] or harness is None:
            continue
        owner = claim[0]
        digest = (getattr(ctx, "promoted_render", None) or {}).get(path, claim[1])
        entries = [(path, digest)]
        if path.endswith("/SKILL.md"):
            entries.append((dirname(path), None))
        for value, content_hash in entries:
            if value in taken:
                continue
            locator = DeploymentLocator(
                LocatorKind.PROJECT_RELATIVE, harness, value, None, "project"
            )
            added[locator.key] = DeploymentRecord(locator, (owner,), owner, content_hash)
            taken.add(value)
    return added
