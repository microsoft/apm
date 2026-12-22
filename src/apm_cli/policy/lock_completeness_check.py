"""``apm audit --ci``: apm.lock.yaml records every row ``apm install`` wrote (#7381).

An install records each deployed file and each skill folder in ``deployed_files``,
and hashes each file. A lockfile that hashes a file, or a skill's ``SKILL.md``,
without recording the file or its folder makes ``apm install --frozen`` refuse;
``audit --ci`` refuses the same lockfile with the same remedy. The decision is the
owner's: ``DeploymentLedgerCodec.unrecorded_claims`` over the rows the lockfile's
hashes imply, the set the install fast path declines on.

A skill folder that also holds a file the lockfile does not record is the user's:
install keeps it as a local skill and writes no row for it, so audit does not
report it either (an audit-only disk read).

``ci_checks.run_baseline_checks`` is the only caller.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

from ..core.remediation import FROZEN_LOCKFILE_WITHHELD
from .models import CheckResult

if TYPE_CHECKING:
    from ..deps.lockfile import LockFile

CHECK_NAME = "lockfile-records-deployments"


def _holds_unrecorded_file(root: Path, folder: str, recorded: frozenset[str]) -> bool:
    """Whether *folder* under *root* holds a file the lockfile records neither as
    itself nor through a recorded folder inside *folder*."""
    for dirpath, dirs, files in os.walk(root / folder):
        rel = Path(dirpath).relative_to(root).as_posix()
        if rel != folder and rel in recorded:
            dirs.clear()
            continue
        links = [d for d in dirs if os.path.islink(os.path.join(dirpath, d))]
        if any(f"{rel}/{name}" not in recorded for name in [*files, *links]):
            return True
    return False


def check_lock_records_deployments(lock: LockFile, deployment_root: Path) -> CheckResult:
    """Fail when *lock* hashes a deployed file, or a skill, it does not record."""
    from ..core.deployment_ledger import DeploymentLedgerCodec as codec
    from ..install.frozen_selection import _outermost

    missing = codec.unrecorded_claims(lock, codec.implied_deployed_rows(lock))
    recorded = frozenset(codec.legacy_deployed_file_claims(lock)).union(
        codec.legacy_deployed_file_hash_paths(lock)
    )
    users = [p for p in missing if _holds_unrecorded_file(deployment_root, p, recorded)]
    unrecorded = _outermost(
        {p for p in missing if not any(p == u or p.startswith(f"{u}/") for u in users)}
    )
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
