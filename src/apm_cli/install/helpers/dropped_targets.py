"""The dropped-target predicate and the team edits a dropped harness releases."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING

from .. import target_governance as governance
from ..target_governance import install_governance, is_governed_by_install
from .reconciliation_scope import _scoped_known_targets_for_reconciliation

if TYPE_CHECKING:
    from apm_cli.integration.cleanup import CleanupResult
    from apm_cli.integration.targets import TargetProfile


def released_team_edits(
    cleanup: CleanupResult,
    active_targets: list[TargetProfile],
    declared_targets: list[TargetProfile] | None,
    desired_owners: frozenset[str] | None,
) -> frozenset[str]:
    """The edited files (and their skill folders) a project keeps for a harness the team
    dropped from ``targets:``.

    The edit is kept and named once, but the lock no longer records it: the team deploys
    nothing there, so a fresh clone's ``--frozen`` and ``audit --ci`` never verify the
    edited bytes against a stale row (#6979). A selected-owner removal, a failed or
    refused delete and an undeclared universe keep today's retained row.
    """
    if declared_targets is None or desired_owners is not None:
        return frozenset()
    dropped = dropped_target_of(
        active_targets=active_targets, declared_targets=declared_targets, user_scope=False
    )
    # Only a filesystem path a dropped harness reads is released: a URI row (a
    # cowork:// skill) keeps its existing provenance, as every other URI cleanup outcome
    # does (the '://' -> LocatorKind.URI rule of manifest_reconcile).
    edits = {
        path
        for path in cleanup.skipped_user_edit
        if "://" not in path and dropped(path) is not None
    }
    # The skill folder holding a released edit is released with it.
    folders = {
        path
        for path in cleanup.retained
        if "://" not in path
        and dropped(path) is not None
        and any(e.startswith(path.rstrip("/") + "/") for e in edits)
    }
    return frozenset(edits | folders)


def dropped_target_of(
    *,
    active_targets: Iterable[TargetProfile],
    declared_targets: Iterable[TargetProfile] | None,
    user_scope: bool,
) -> Callable[[str], str | None]:
    """Return a classifier naming the undeclared known target that governs a path.

    The single dropped-target predicate: contraction deletes these rows, and
    ``--frozen`` refuses before any write when the lock still records one (#4517).
    """
    allowed = [*active_targets, *(declared_targets or [])]
    allowed_prefixes, allowed_schemes = install_governance(allowed)
    dropped = [
        (profile.name, *install_governance([profile]))
        for profile in _scoped_known_targets_for_reconciliation(
            user_scope=user_scope, active_targets=active_targets, declared_targets=declared_targets
        ).values()
        if governance.target_retired(profile.name, active_targets=(), declared_targets=allowed)
    ]

    def classify(path: str) -> str | None:
        if is_governed_by_install(path, allowed_prefixes, allowed_schemes):
            return None
        for name, prefixes, schemes in dropped:
            if is_governed_by_install(path, prefixes, schemes):
                return name
        return None

    return classify
