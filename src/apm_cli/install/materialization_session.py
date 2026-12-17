"""Open the install's materialization session: the deployment receipts it trusts.

Extracted verbatim from ``install/pipeline.py`` (``_run_integration_phase``) to keep
that module within its line budget (#6846). One owner opens the session for a live
install: its locked skill sources, the frozen-replay mode, proven owner renames,
receipts that follow a moved package, legacy user-root receipts, and the retirement
of receipts whose project is gone.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..core.deployment_ledger import DeploymentMaterializationSession
    from .context import InstallContext


def open_materialization_session(
    ctx: InstallContext,
) -> tuple[DeploymentMaterializationSession | None, Any]:
    """``(session, locked skill sources)``, both ``None`` for a lockfile-only or dry run."""
    from apm_cli.core.deployment_ledger import (
        DeploymentMaterializationSession,
        retire_receipts_of_missing_projects,
    )
    from apm_cli.core.deployment_rebind import rebind_moved_owners
    from apm_cli.integration.skill_adoption import locked_skill_sources

    from .service import InstallService

    session = (
        None
        if ctx.lockfile_only or ctx.dry_run
        else DeploymentMaterializationSession(ctx.project_root, ctx.scope, ctx.existing_lockfile)
    )
    locked = locked_skill_sources(ctx) if session is not None else None
    if session is not None:
        session.locked_sources = locked
        session.verify_only = InstallService.frozen_disposition(ctx).replay
        session.admit_proven_renames()
        rebind_moved_owners(session)  # a package moved: unchanged bytes follow the lock
        ctx.old_local_deployed = session.adopt_root_receipts(ctx.old_local_deployed, ctx.targets)
        retire_receipts_of_missing_projects()
    return session, locked
