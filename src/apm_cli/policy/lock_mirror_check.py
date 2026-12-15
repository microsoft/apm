"""``apm audit --ci``: the legacy hash mirror agrees with the deployments ledger (#6609).

A lockfile with a ``deployments`` ledger also writes a one-cycle legacy mirror
of it: each dependency's ``deployed_file_hashes`` and the project's
``local_deployed_file_hashes``. Older readers, and some current ones, trust
that mirror, so a mirror edited away from the ledger must fail the audit, not
pass because only the ledger was verified. A lockfile without a ledger has no
mirror to compare: its hashes are the record.

``ci_checks.run_baseline_checks`` is the only caller; the expected mirror is
the projection ``DeploymentLedgerCodec.apply_to_lockfile`` writes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .models import CheckResult

if TYPE_CHECKING:
    from ..deps.lockfile import LockFile

CHECK_NAME = "lockfile-mirror-consistent"
_SELF = "."
_REMEDY = (
    "Restore apm.lock.yaml from version control, or run 'apm install' to rewrite "
    "the mirror from the deployments ledger."
)


def _expected_mirror(lock: LockFile) -> dict[str, dict[str, str]]:
    """Per owner, the ``path -> hash`` mirror the ledger projects (``"."`` = local)."""
    from ..core.deployment_ledger import DeploymentLedgerCodec

    expected: dict[str, dict[str, str]] = {_SELF: {}}
    expected.update({owner: {} for owner in lock.dependencies if owner != _SELF})
    for record in lock.deployment_ledger.records.values():
        locator = record.locator
        if record.content_hash is None or (locator.target in ("mcp", "lsp") and locator.runtime):
            continue
        path = DeploymentLedgerCodec.legacy_value(locator)
        for owner in record.owners:
            if owner in expected:
                expected[owner][path] = record.content_hash
    return expected


def _recorded_mirror(lock: LockFile) -> dict[str, dict[str, str]]:
    recorded = {
        owner: dict(dependency.deployed_file_hashes)
        for owner, dependency in lock.dependencies.items()
        if owner != _SELF
    }
    recorded[_SELF] = dict(lock.local_deployed_file_hashes)
    return recorded


def _disagreements(lock: LockFile) -> list[str]:
    expected, recorded = _expected_mirror(lock), _recorded_mirror(lock)
    details: list[str] = []
    for owner in sorted(expected):
        want, have = expected[owner], recorded.get(owner, {})
        field = "local_deployed_file_hashes" if owner == _SELF else f"{owner} deployed_file_hashes"
        for path in sorted(want.keys() | have.keys()):
            mirror, ledger = have.get(path, "(absent)"), want.get(path, "(absent)")
            if mirror != ledger:
                details.append(f"{path}: {field} has {mirror}, deployments has {ledger}")
    return details


def check_lock_mirror(lock: LockFile) -> CheckResult:
    """Fail when the legacy hash mirror disagrees with the deployments ledger."""
    details = _disagreements(lock) if getattr(lock, "_deployments_present", False) else []
    if not details:
        return CheckResult(
            name=CHECK_NAME,
            passed=True,
            message="Lockfile hash mirror agrees with deployments",
        )
    return CheckResult(
        name=CHECK_NAME,
        passed=False,
        message=f"lockfile mirror disagrees with deployments for {len(details)} file(s)",
        details=details,
        next_step=_REMEDY,
    )
