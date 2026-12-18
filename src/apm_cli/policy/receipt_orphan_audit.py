"""``apm audit --ci``'s receipt-orphan findings (#3188).

Read-only: what this machine's write receipts hold that no lockfile entry claims.
``policy/ci_checks`` adds these findings to its drift check, and names leftovers
under a scope that has no lockfile.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .models import CheckResult

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path
    from typing import Any

    from ..deps.lockfile import LockFile
    from ..install.drift import DriftFinding


def _receipt_orphan_findings(
    deployment_root: Path,
    lockfile: LockFile,
    reported: Sequence[DriftFinding],
    user_scope: bool,
    targets: Sequence[Any],
) -> list[DriftFinding]:
    """Read-only: receipted files no lock entry claims that install or prune would remove (#3188)."""
    from ..core.receipt_orphans import held_orphan_paths
    from ..install.drift import DriftFinding

    seen = {finding.path for finding in reported}
    return [
        DriftFinding(path=path, kind="orphaned", package="")
        for path in held_orphan_paths(deployment_root, user_scope, lockfile, targets)
        if path not in seen
    ]


def _lockless_receipt_drift(
    apm_yml_path: Path, deployment_root: Path, *, user_scope: bool, targets: Sequence[Any]
) -> list[CheckResult]:
    """Named, never failed: leftovers no lockfile proves APM owns (#3188), as --frozen keeps them."""
    from ..core.receipt_orphans import lockless_leftovers
    from ..core.scope import InstallScope
    from ..models.apm_package import APMPackage
    from ..utils.diagnostics import printable_ascii_text

    scope = InstallScope.USER if user_scope else InstallScope.PROJECT
    try:
        package = APMPackage.from_apm_yml(apm_yml_path)
        leftovers = lockless_leftovers(deployment_root, scope, package, targets)
    except Exception:
        return []
    if not leftovers:
        return []
    return [
        CheckResult(
            name="unowned-leftovers",
            passed=True,
            message=(
                f"{len(leftovers)} file(s) APM deployed here are no longer declared, and no "
                "apm.lock.yaml proves APM still owns them: delete them if you no longer need them"
            ),
            details=[printable_ascii_text(leftover.path) for leftover in leftovers],
        )
    ]
