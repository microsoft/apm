"""``apm audit --ci``: the legacy hash mirror agrees with the deployments ledger (#6609).

A lockfile with a ``deployments`` ledger also writes a one-cycle legacy mirror
of it: each dependency's ``deployed_file_hashes`` and the project's
``local_deployed_file_hashes``. Older readers, and some current ones, trust
that mirror, so a mirror edited away from the ledger must fail the audit, not
pass because only the ledger was verified. A lockfile without a ledger has no
mirror to compare: its hashes are the record.

``ci_checks.run_baseline_checks`` is the only caller. The expected mirror is
computed by the owner itself: ``DeploymentLedgerCodec.apply_to_lockfile`` runs
on a copy of the lock, so the projection rules have one spelling.
"""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING

from ..core.remediation import (
    LOCK_MIRROR_REWRITE,
    LOCK_MIRROR_REWRITE_FROZEN,
    LOCK_MIRROR_REWRITE_FROZEN_GLOBAL,
    LOCK_MIRROR_REWRITE_GLOBAL,
)
from .models import CheckResult

if TYPE_CHECKING:
    from ..deps.lockfile import LockFile

CHECK_NAME = "lockfile-mirror-consistent"
_SELF = "."


def _mirror(lock: LockFile) -> dict[str, dict[str, str]]:
    """Per owner, the ``path -> hash`` mirror *lock* holds (``"."`` = local)."""
    mirror = {
        owner: dict(dependency.deployed_file_hashes)
        for owner, dependency in lock.dependencies.items()
        if owner != _SELF
    }
    mirror[_SELF] = dict(lock.local_deployed_file_hashes)
    return mirror


def _expected_mirror(lock: LockFile) -> dict[str, dict[str, str]]:
    """The mirror the owner projects from the ledger, on a copy so *lock* is untouched."""
    from ..core.deployment_ledger import DeploymentLedgerCodec

    projected = copy.deepcopy(lock)
    DeploymentLedgerCodec.apply_to_lockfile(projected.deployment_ledger, projected)
    return _mirror(projected)


def _disagreements(lock: LockFile) -> list[str]:
    expected, recorded = _expected_mirror(lock), _mirror(lock)
    details: list[str] = []
    for owner in sorted(expected.keys() | recorded.keys()):
        want, have = expected.get(owner, {}), recorded.get(owner, {})
        field = "local_deployed_file_hashes" if owner == _SELF else f"{owner} deployed_file_hashes"
        for path in sorted(want.keys() | have.keys()):
            if path in want and path in have and want[path] == have[path]:
                continue
            mirror = have.get(path, "(absent)")
            ledger = want.get(path, "(absent)")
            details.append(f"{path}: {field} has {mirror}, deployments has {ledger}")
    return details


def check_lock_mirror(lock: LockFile, *, user_scope: bool = False) -> CheckResult:
    """Fail when the legacy hash mirror disagrees with the deployments ledger.

    *user_scope* is the audit's resolved scope (an audit run in APM_HOME): the remedy
    then rewrites the user installation (``--global``), never a project there.
    """
    details = _disagreements(lock) if getattr(lock, "_deployments_present", False) else []
    if not details:
        return CheckResult(
            name=CHECK_NAME,
            passed=True,
            message="Lockfile hash mirror agrees with deployments",
        )
    from ..install.service import ci_selects_frozen

    # Under CI a plain install resolves frozen and leaves the mirror as it is, so
    # the frozen context names --no-frozen and the commit (the install owner's rule).
    if user_scope:  # the user lockfile is never committed: no commit step
        remedy = (
            LOCK_MIRROR_REWRITE_FROZEN_GLOBAL if ci_selects_frozen() else LOCK_MIRROR_REWRITE_GLOBAL
        )
    else:
        remedy = LOCK_MIRROR_REWRITE_FROZEN if ci_selects_frozen() else LOCK_MIRROR_REWRITE
    return CheckResult(
        name=CHECK_NAME,
        passed=False,
        message=f"lockfile mirror disagrees with deployments for {len(details)} file(s)",
        details=details,
        next_step=remedy.sentence(),
        remediations=(remedy,),
    )
