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


@dataclass(frozen=True)
class CommitPoint:
    """A durable write a command makes outside any ``*Journal`` (no journal phase to
    name): the lockfile commit, an ``apm.yml`` write, the personal overlay record.
    Killed like a journal phase; the crash law is the same."""

    module: str
    qualname: str
    scenario: str

    @property
    def phase(self) -> str:
        return f"{self.module}:{self.qualname}"


_LOCK_AUTHORITY = "apm_cli.deps.lockfile_write_authority"

# G8 (R9): the commands that had no kill point. Each scenario is killed on both
# sides of the phases it reaches (measured with a phase tracer): targets remove of
# the last team harness and update with a personal overlay run DeployJournal
# phases; uninstall, approve and targets add --local journal nothing, so their
# commit write is the point. Keyed "<scenario>/<phase>".
COMMAND_KILL_POINTS: dict[str, KillPoint | CommitPoint] = {
    f"{point.scenario}/{point.phase}": point
    for point in (
        KillPoint(_DEPLOY, "DeployJournal.after_write", "targets-remove-last"),
        KillPoint(_DEPLOY, "DeployJournal.discard", "targets-remove-last"),
        KillPoint(_DEPLOY, "DeployJournal.record", "targets-remove-last"),
        KillPoint(_DEPLOY, "DeployJournal.after_write", "update-with-overlay"),
        KillPoint(_DEPLOY, "DeployJournal.mark_commit", "update-with-overlay"),
        KillPoint(_DEPLOY, "DeployJournal.record", "update-with-overlay"),
        CommitPoint(_LOCK_AUTHORITY, "_commit", "uninstall-with-overlay"),
        CommitPoint("apm_cli.utils.atomic_io", "atomic_write_text", "approve"),
        CommitPoint("apm_cli.install.overlay_state_file", "_write_state", "targets-add-local"),
    )
}
# The PR-smoke subset (lifecycle_smoke): one cell per journal or commit kind; the
# nightly runs every cell.
COMMAND_SMOKE = frozenset(
    {
        (f"targets-remove-last/{_DEPLOY}:DeployJournal.record", "before"),
        (f"update-with-overlay/{_DEPLOY}:DeployJournal.mark_commit", "after"),
        (f"uninstall-with-overlay/{_LOCK_AUTHORITY}:_commit", "before"),
        ("approve/apm_cli.utils.atomic_io:atomic_write_text", "after"),
    }
)

# Cells that break the law on a filed bug. Strict: a fix turns them green and
# the entry must go. Never credited. Growing this set needs QL's ruling, and
# tests/unit/test_kill_point_registry.py ratchets its size. The #6383 cells share
# one root cause: the commit marker is durable before apm.lock.yaml reaches
# disk; they flip green together, never one by one. The #6403 cells leave only
# empty target directories APM created.
# Every #6383 cell breaks the same clause of the law.
_SIGNATURE = r"neither the pre-state nor the converged state"
# #6403: the only difference from the pre-state is empty directories APM created.
# law_problems() classifies the FULL difference before truncating its diagnostics.
_EMPTY_DIRS = r"neither the pre-state nor the converged state \(vs pre: extra directories only, "
_REVIEW_BY = "2027-03-31"


KNOWN_RED: dict[tuple[str, str], tuple[KnownFailure, str]] = {
    (f"{_DEPLOY}:DeployJournal.restore", "before"): (
        KnownFailure("#6403", "deployed files without apm.lock.yaml before rollback", _SIGNATURE),
        _REVIEW_BY,
    ),
    (f"{_DEPLOY}:DeployJournal.record", "before"): (
        KnownFailure("#6403", "empty target directories left after the kill", _EMPTY_DIRS),
        _REVIEW_BY,
    ),
    (f"{_DEPLOY}:DeployJournal.record", "after"): (
        KnownFailure("#6403", "empty target directories left after the kill", _EMPTY_DIRS),
        _REVIEW_BY,
    ),
    (f"{_DEPLOY}:DeployJournal.after_write", "before"): (
        KnownFailure("#6403", "empty target directories left after the kill", _EMPTY_DIRS),
        _REVIEW_BY,
    ),
    (f"{_DEPLOY}:DeployJournal.after_write", "after"): (
        KnownFailure("#6403", "empty target directories left after the kill", _EMPTY_DIRS),
        _REVIEW_BY,
    ),
    (f"{_DEPLOY}:DeployJournal.restore", "after"): (
        KnownFailure("#6403", "empty target directories left after the rollback", _EMPTY_DIRS),
        _REVIEW_BY,
    ),
}
KNOWN_RED_CEILING = 6
# Every change of the ceiling, oldest first. It only shrinks, except the one
# raise QL ruled for residue the crash law could not see before (directories).
KNOWN_RED_CEILING_HISTORY: tuple[tuple[int, str], ...] = (
    (8, "#6383 commit-window cells, QL rulings R-O18-1 and R-O18-4"),
    (
        13,
        "one-time raise: newly measured pre-existing residue, not a new defect "
        "(directory capture, PRRT_kwDOPyZEpc7EK8aG, #6464)",
    ),
    (9, "#6398 closes the four mark_commit windows of #6383"),
    (6, "#6467 publishes apm.yml with the lockfile: the publish and seal cells of #6383"),
)


# G8 cells that break the law on a triaged bug (QL triage deputy, 2026-12-17):
# A update+overlay leaves only empty directories (#6403); B the rerun of an update
# killed at its deploy commit never records the personal overlay receipt (#6982);
# C targets remove and D uninstall publish apm.yml before their lockfile commit, and
# D's rerun refuses (#6966). Strict, never credited; the ceiling only shrinks.
_NEITHER = r"neither the pre-state nor the converged state"
_B_SIGNATURE = (
    rf"{_NEITHER}|one rerun does not converge: \['differs: project/\.git/apm/harness-overlay\.json'\]"
    r"|the next install's stdout differs from the control's: .*1 personal file -> "
    r"\.cursor/rules/rules\.mdc"
)
_C_SIGNATURE = rf"{_NEITHER}|one rerun does not converge: \['extra: project/\.claude/rules@dir'"
_D_SIGNATURE = (
    rf"{_NEITHER}|the rerun exits 1: \[x\] fixture-org/pkg was not found in apm\.yml"
    r"|Uninstall aborted: 1 requested package could not be selected"
    r"|one rerun does not converge"
    r"|the next install's stdout differs from the control's: .*Removed \.gitattributes"
    r"|the next install leaves other bytes than the control's: "
    r"\['differs: project/\.git/apm/harness-overlay\.json'"
)
# A on the next-install oracle (#6988): the kill also leaves a resolution staging
# folder the rerun never reclaims, so the next install warns (SUSPECT E, in triage).
_A_SIGNATURE = (
    _EMPTY_DIRS + r"|the next install's stdout differs from the control's: "
    r".*Install recovery or staging cleanup is incomplete"
)
_UPDATE = f"update-with-overlay/{_DEPLOY}:DeployJournal"
_REMOVE = f"targets-remove-last/{_DEPLOY}:DeployJournal"
_UNINSTALL = f"uninstall-with-overlay/{_LOCK_AUTHORITY}:_commit"
_EMPTY_A = KnownFailure(
    "#6403", "empty target directories and a staging folder left after the kill", _A_SIGNATURE
)
_RECEIPT_B = KnownFailure(
    "#6982", "a rerun never records the personal overlay receipt", _B_SIGNATURE
)
_REMOVE_C = KnownFailure(
    "#6966", "targets remove publishes apm.yml before its lockfile commit", _C_SIGNATURE
)
_UNINSTALL_D = KnownFailure(
    "#6966", "uninstall publishes apm.yml before its lockfile commit", _D_SIGNATURE
)
COMMAND_KNOWN_RED: dict[tuple[str, str], tuple[KnownFailure, str]] = {
    **{
        (f"{_UPDATE}.{phase}", side): (_EMPTY_A, _REVIEW_BY)
        for phase in ("after_write", "record")
        for side in SIDES
    },
    **{(f"{_UPDATE}.mark_commit", side): (_RECEIPT_B, _REVIEW_BY) for side in SIDES},
    **{
        (f"{_REMOVE}.{phase}", side): (_REMOVE_C, _REVIEW_BY)
        for phase in ("after_write", "record")
        for side in SIDES
    },
    **{(_UNINSTALL, side): (_UNINSTALL_D, _REVIEW_BY) for side in SIDES},
}
COMMAND_KNOWN_RED_CEILING = 12
