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
# tests/unit/test_kill_point_registry.py ratchets its size. The #6383 cells share
# one root cause: the commit marker is durable before apm.lock.yaml reaches
# disk; they flip green together, never one by one. The #6464 cells leave only
# empty target directories APM created.
# Every #6383 cell breaks the same clause of the law.
_SIGNATURE = r"neither the pre-state nor the converged state"
# #6464: the only difference from the pre-state is empty directories APM created.
# law_problems() classifies the FULL difference before truncating its diagnostics.
_EMPTY_DIRS = r"neither the pre-state nor the converged state \(vs pre: extra directories only, "
# The same #6383 cells in the manifest journal also leave apm.yml's permission
# bits different from an uninterrupted run after the rerun (QL ruling: #6383's
# ManifestJournal owner fix restores the mode). A cell still fails on nothing else.
_MODE_RESIDUE = r"one rerun does not converge: \['differs: project/apm\.yml@mode'\]"
_SIGNATURE_OR_MODE = rf"{_SIGNATURE}|{_MODE_RESIDUE}"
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
        KnownFailure(
            "#6383", "new pin and bytes, old lock; apm.yml mode after the rerun", _SIGNATURE_OR_MODE
        ),
        _REVIEW_BY,
    ),
    (f"{_MANIFEST}:ManifestJournal.mark_commit", "after"): (
        KnownFailure(
            "#6383", "new pin and bytes, old lock; apm.yml mode after the rerun", _SIGNATURE_OR_MODE
        ),
        _REVIEW_BY,
    ),
    (f"{_MANIFEST}:ManifestJournal.publish", "after"): (
        KnownFailure(
            "#6383",
            "apm.yml names the package, nothing deployed; apm.yml mode after the rerun",
            _SIGNATURE_OR_MODE,
        ),
        _REVIEW_BY,
    ),
    (f"{_MANIFEST}:ManifestJournal.seal", "before"): (
        KnownFailure(
            "#6383",
            "apm.yml names the package, nothing deployed; apm.yml mode after the rerun",
            _SIGNATURE_OR_MODE,
        ),
        _REVIEW_BY,
    ),
    (f"{_MANIFEST}:ManifestJournal.seal", "after"): (
        KnownFailure(
            "#6383",
            "apm.yml names the package, nothing deployed; apm.yml mode after the rerun",
            _SIGNATURE_OR_MODE,
        ),
        _REVIEW_BY,
    ),
    (f"{_DEPLOY}:DeployJournal.record", "before"): (
        KnownFailure("#6464", "empty target directories left after the kill", _EMPTY_DIRS),
        _REVIEW_BY,
    ),
    (f"{_DEPLOY}:DeployJournal.record", "after"): (
        KnownFailure("#6464", "empty target directories left after the kill", _EMPTY_DIRS),
        _REVIEW_BY,
    ),
    (f"{_DEPLOY}:DeployJournal.after_write", "before"): (
        KnownFailure("#6464", "empty target directories left after the kill", _EMPTY_DIRS),
        _REVIEW_BY,
    ),
    (f"{_DEPLOY}:DeployJournal.after_write", "after"): (
        KnownFailure("#6464", "empty target directories left after the kill", _EMPTY_DIRS),
        _REVIEW_BY,
    ),
    (f"{_DEPLOY}:DeployJournal.restore", "after"): (
        KnownFailure("#6464", "empty target directories left after the rollback", _EMPTY_DIRS),
        _REVIEW_BY,
    ),
}
KNOWN_RED_CEILING = 13
# Every change of the ceiling, oldest first. It only shrinks, except the one
# raise QL ruled for residue the crash law could not see before (directories).
KNOWN_RED_CEILING_HISTORY: tuple[tuple[int, str], ...] = (
    (8, "#6383 commit-window cells, QL rulings R-O18-1 and R-O18-4"),
    (
        13,
        "one-time raise: newly measured pre-existing residue, not a new defect "
        "(directory capture, PRRT_kwDOPyZEpc7EK8aG, #6464)",
    ),
)
