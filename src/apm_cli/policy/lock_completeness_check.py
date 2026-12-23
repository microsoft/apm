"""``apm audit --ci``: apm.lock.yaml records every row ``apm install`` wrote (#7381).

An install records each deployed file and each dependency skill folder in
``deployed_files``, and hashes each file. A lockfile that hashes a file, or a
dependency skill's ``SKILL.md``, without recording the file or its folder makes
``apm install --frozen`` refuse; ``audit --ci`` refuses the same lockfile with the
same remedy. The decision is the owner's: ``DeploymentLedgerCodec.unrecorded_claims``
over the rows the lockfile's hashes imply, the set the install fast path declines on.
A recorded folder row ``X/`` counts as ``X``. The row is reported only when it fails.

Limit: a missing folder row for a skill from the project's own ``.apm/skills`` is
not reported, though ``--frozen`` refuses it, as on v1.0.0. Local bundle skills
never have a folder row; both commands accept that.

A skill folder whose tree differs from the rows the lockfile records is the user's
(``skill_adoption.tree_differs_from_rows``, install's ``dircmp`` decision): install
keeps it as a local skill and writes no row for it, so audit does not report it
either. Only a path audit's ``_resolve_deployed_file_path`` accepts, and no symlink,
is walked; any other stays reported.

``ci_checks.run_baseline_checks`` is the only caller.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from ..core.remediation import FROZEN_LOCKFILE_WITHHELD
from .models import CheckResult

if TYPE_CHECKING:
    from ..deps.lockfile import LockFile
    from ..integration.targets import TargetProfile

CHECK_NAME = "lockfile-records-deployments"


def _is_users(
    path: str, root: Path, targets: Sequence[TargetProfile], rows: frozenset[str]
) -> bool:
    """Whether install would keep *path* as the user's local skill."""
    from ..integration.skill_adoption import tree_differs_from_rows
    from .ci_checks import _resolve_deployed_file_path

    top = _resolve_deployed_file_path(path, root, targets)
    if top is None or top.is_symlink() or not top.is_dir():
        return False
    return tree_differs_from_rows(top, path, rows)


def check_lock_records_deployments(
    lock: LockFile, deployment_root: Path, targets: Sequence[TargetProfile] = ()
) -> CheckResult:
    """Fail when *lock* hashes a deployed file, or a dependency skill, it does not record."""
    from ..core.deployment_ledger import DeploymentLedgerCodec as codec
    from ..install.frozen_selection import _outermost

    claims = frozenset(r.rstrip("/") for r in codec.legacy_deployed_file_claims(lock))
    missing = codec.unrecorded_claims(lock, codec.implied_deployed_rows(lock)) - claims
    rows = claims.union(codec.legacy_deployed_file_hash_paths(lock))
    users = [p for p in missing if _is_users(p, deployment_root, targets, rows)]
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
