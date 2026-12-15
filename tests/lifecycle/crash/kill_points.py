"""Kill points: one deterministic crash seam per journaled phase (#5515 O18).

A journal phase is a public method of a ``*Journal`` class under
``src/apm_cli``. Each one is registered here with the scenario that reaches it;
the architecture rule ``contracts-tests-journal-kill-points`` fails when a phase
has no entry or an entry names a phase that is gone. A kill point SIGKILLs the
``apm`` process right before or right after the first call of its phase
(:mod:`tests.lifecycle.crash.seam`); no timing is involved.

The law (``P-LAW-transaction.failed_command_preserves_state``, extended): after
the kill the durable state equals the state before the command or the state the
command converges to, and one rerun converges.
"""

from __future__ import annotations

from dataclasses import dataclass

from tests.lifecycle.known import KnownFailure


@dataclass(frozen=True)
class KillPoint:
    module: str
    qualname: str
    scenario: str

    @property
    def phase(self) -> str:
        return f"{self.module}:{self.qualname}"


_DEPLOY = "apm_cli.install.deploy_snapshot"
_MANIFEST = "apm_cli.install.manifest_journal"

KILL_POINTS: dict[str, KillPoint] = {
    point.phase: point
    for point in (
        KillPoint(_DEPLOY, "DeployJournal.after_write", "install"),
        KillPoint(_DEPLOY, "DeployJournal.discard", "install"),
        KillPoint(_DEPLOY, "DeployJournal.mark_commit", "install"),
        KillPoint(_DEPLOY, "DeployJournal.record", "install"),
        KillPoint(_DEPLOY, "DeployJournal.restore", "install-fails-after-deploy"),
        KillPoint(_MANIFEST, "ManifestJournal.discard", "install-package"),
        KillPoint(_MANIFEST, "ManifestJournal.expect", "install-package"),
        KillPoint(_MANIFEST, "ManifestJournal.mark_commit", "update-revision-pin"),
        KillPoint(_MANIFEST, "ManifestJournal.publish", "install-package"),
        KillPoint(_MANIFEST, "ManifestJournal.seal", "install-package"),
    )
}

SIDES = ("before", "after")

# Cells that break the law on a filed bug. Strict: a fix turns them green and
# the entry must go. Never credited. Growing this set needs QL's ruling, and
# tests/lifecycle/crash/test_kill_points.py ratchets its size. All eight share
# one root cause (#6383): the commit marker is durable before apm.lock.yaml
# reaches disk; they flip green together, never one by one.
# Every known-red cell breaks the same clause of the law on #6383.
_SIGNATURE = r"neither the pre-state nor the converged state"
_REVIEW_BY = "2027-03-31"


KNOWN_RED: dict[tuple[str, str], tuple[KnownFailure, str]] = {
    (f"{_DEPLOY}:DeployJournal.mark_commit", "before"): (
        KnownFailure("#6383", "deployed files without apm.lock.yaml", _SIGNATURE),
        _REVIEW_BY,
    ),
    (f"{_DEPLOY}:DeployJournal.mark_commit", "after"): (
        KnownFailure("#6383", "deployed files without apm.lock.yaml", _SIGNATURE),
        _REVIEW_BY,
    ),
    (f"{_DEPLOY}:DeployJournal.restore", "before"): (
        KnownFailure("#6383", "deployed files without apm.lock.yaml before rollback", _SIGNATURE),
        _REVIEW_BY,
    ),
    (f"{_MANIFEST}:ManifestJournal.mark_commit", "before"): (
        KnownFailure("#6383", "new pin and bytes, old lock", _SIGNATURE),
        _REVIEW_BY,
    ),
    (f"{_MANIFEST}:ManifestJournal.mark_commit", "after"): (
        KnownFailure("#6383", "new pin and bytes, old lock", _SIGNATURE),
        _REVIEW_BY,
    ),
    (f"{_MANIFEST}:ManifestJournal.publish", "after"): (
        KnownFailure("#6383", "apm.yml names the package, nothing deployed", _SIGNATURE),
        _REVIEW_BY,
    ),
    (f"{_MANIFEST}:ManifestJournal.seal", "before"): (
        KnownFailure("#6383", "apm.yml names the package, nothing deployed", _SIGNATURE),
        _REVIEW_BY,
    ),
    (f"{_MANIFEST}:ManifestJournal.seal", "after"): (
        KnownFailure("#6383", "apm.yml names the package, nothing deployed", _SIGNATURE),
        _REVIEW_BY,
    ),
}
KNOWN_RED_CEILING = 8
