"""Frozen-install anchor recompute for local entries (OpenAPM req-mf-016 (h), #7048).

A frozen install recomputes each local lock entry's ``anchored_local_path`` from its
``local_path`` and its ``declaring_parent``'s source directory (the project root
without one) and refuses, before any write, an entry whose anchor differs or cannot
be recomputed; :class:`InstallService` raises it. The recompute itself is :func:`apm_cli.deps.path_anchoring.frozen_anchor_mismatches`.
Consumed by :meth:`apm_cli.install.service.InstallService.enforce_frozen`.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.install.errors import FrozenInstallError
    from apm_cli.install.request import InstallRequest


def frozen_anchor_refusal(
    request: InstallRequest, lockfile: LockFile, lockfile_path: Path
) -> FrozenInstallError | None:
    """The refusal naming each local entry whose anchor no longer recomputes, or ``None``."""
    from apm_cli.deps.path_anchoring import frozen_anchor_mismatches
    from apm_cli.install.errors import FrozenInstallError

    package = request.apm_package
    # The consumer root local entries were anchored on, as the content verdict reads it.
    root = getattr(package, "source_path", None) or getattr(package, "package_path", None)
    reasons = frozen_anchor_mismatches(lockfile, Path(root or lockfile_path.parent))
    if not reasons:
        return None
    return FrozenInstallError(
        "--frozen: local dependency anchors differ from apm.lock.yaml.",
        reasons=[f"  - {reason}" for reason in reasons],
    )
