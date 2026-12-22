"""``apm audit --ci``: apm.lock.yaml records every row ``apm install`` wrote (#7381).

An install records each deployed file and each skill folder in ``deployed_files``,
and hashes each file. A lockfile that hashes a file, or a skill's ``SKILL.md``,
without recording the file or its folder makes ``apm install --frozen`` refuse;
``audit --ci`` refuses the same lockfile with the same remedy. The decision is the
owner's: ``DeploymentLedgerCodec.unrecorded_claims`` over the rows the lockfile's
hashes imply, the set the install fast path declines on.

``ci_checks.run_baseline_checks`` is the only caller.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..core.remediation import FROZEN_LOCKFILE_WITHHELD
from .models import CheckResult

if TYPE_CHECKING:
    from ..deps.lockfile import LockFile

CHECK_NAME = "lockfile-records-deployments"


def check_lock_records_deployments(lock: LockFile) -> CheckResult:
    """Fail when *lock* hashes a deployed file, or a skill, it does not record."""
    from ..core.deployment_ledger import DeploymentLedgerCodec as codec
    from ..install.frozen_selection import _outermost

    unrecorded = _outermost(set(codec.unrecorded_claims(lock, codec.implied_deployed_rows(lock))))
    if not unrecorded:
        return CheckResult(
            name=CHECK_NAME,
            passed=True,
            message="Lockfile records every deployed file",
        )
    return CheckResult(
        name=CHECK_NAME,
        passed=False,
        message=f"apm.lock.yaml does not record {len(unrecorded)} deployed path(s)",
        details=[
            f"{path} is deployed by apm install but not recorded in apm.lock.yaml"
            for path in unrecorded
        ],
        next_step=FROZEN_LOCKFILE_WITHHELD.sentence(),
        remediations=(FROZEN_LOCKFILE_WITHHELD,),
    )
