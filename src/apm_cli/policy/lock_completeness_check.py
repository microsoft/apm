"""``apm audit --ci``: apm.lock.yaml records every row ``apm install`` wrote (#7381).

An install records each deployed file and each dependency skill folder in
``deployed_files``, and hashes each file. A lockfile that hashes a dependency's file,
or a dependency skill's ``SKILL.md``, without recording the file or its folder makes
``apm install --frozen`` refuse; ``audit --ci`` reports it too, with the same remedy,
except for the limits below. The decision is the owner's:
``DeploymentLedgerCodec.unrecorded_claims`` over the rows the lockfile's hashes imply,
the set the install fast path declines on, less the project's own rows.
A recorded folder row ``X/`` counts as ``X``. The row is reported only when it fails.

Limit: audit does not report a missing row for the project's own ``.apm`` content or
for a local bundle (#7684): both share ``local_deployed_files`` and cannot be told
apart. For own content ``--frozen`` may still refuse, as on v1.0.0. A path a
dependency hashes too is still judged. A skill whose Markdown links were rewritten at
deploy, with only its folder row removed by hand, is reported by audit although
``--frozen`` accepts it.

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

from ..core.remediation import FROZEN_LOCKFILE_STILL_REPORTED, FROZEN_LOCKFILE_WITHHELD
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
    hashed = {p for o, d in lock.dependencies.items() if o != "." for p in d.deployed_file_hashes}
    # Own .apm and local bundle rows share one list; neither is judged (#7684).
    own = frozenset(lock.local_deployed_file_hashes).difference(hashed)
    missing = codec.unrecorded_claims(lock, codec.implied_deployed_rows(lock) - own) - claims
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
        next_step=f"{FROZEN_LOCKFILE_WITHHELD.sentence()} {FROZEN_LOCKFILE_STILL_REPORTED}",
        remediations=(FROZEN_LOCKFILE_WITHHELD,),
    )
