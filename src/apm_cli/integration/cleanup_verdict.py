"""The one kept-file line, real or predicted, and the preview's read-only verdict.

Cleanup keeps a stale file whose deployment evidence does not authorize its
deletion (#3701): it was edited since APM deployed it, no receipt or render
proves APM wrote it, or its content could not be read. :func:`kept_file_line`
is the single wording for that keep: ``Kept <path>: <reason>. <next step>``
on a real run, and the same line with ``Would keep`` in ``apm install
--dry-run`` (R132c). :func:`predicted_keeps` is the preview's verdict: the
same :class:`~apm_cli.integration.cleanup.DeploymentEvidence` decision the
real cleanup takes, read-only.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

# Non-destructive first (R143): the user's bytes are the point of the keep.
KEPT_FILE_NEXT_STEP = "Move it aside or restore it, or delete it if you no longer need it."

_REASONS = {
    "edited": "edited since APM deployed it",
    "unreadable": "APM could not verify its content",
}


def kept_file_line(
    path: str,
    verdict: str,
    *,
    predicted: bool = False,
    owner: str | None = None,
    claim_kept: bool = False,
) -> str:
    """Render the kept line for *path* refused with *verdict*; *predicted* for a dry run.

    *owner* names who deployed it (a local bundle); *claim_kept* is a keep whose
    lock claim stays (R134), so the next install finishes the cleanup.
    """
    from apm_cli.core.remediation import (
        KEPT_CLAIM_NEXT_STEP,
        KEPT_UNPROVEN_REASON,
        kept_note,
        would_keep_note,
    )

    reason = _REASONS.get(verdict, KEPT_UNPROVEN_REASON)
    if owner:
        reason = f"{reason} ({owner})"
    render = would_keep_note if predicted else kept_note
    return render(path, reason, KEPT_CLAIM_NEXT_STEP if claim_kept else KEPT_FILE_NEXT_STEP)


def predicted_keeps(
    lockfile,
    claims: Iterable[str],
    deploy_root: Path,
    lockfile_root: Path,
    *,
    user_scope: bool,
    diagnostics,
) -> dict[str, str]:
    """Map each regular-file *claim* the real cleanup would keep to its verdict.

    The evidence is collected as the real install collects it (local
    receipts, then a private-scratch render of the locked versions), and
    nothing in the project is written. A missing file, a link or a non-file
    is left out: the real cleanup reports those separately.
    """
    from apm_cli.integration.cleanup import AUTHORIZED, DeploymentEvidence

    present = []
    for claim in sorted(set(claims)):
        physical = deploy_root / claim
        if "://" not in claim and not physical.is_symlink() and physical.is_file():
            present.append(claim)
    if not present:
        return {}
    evidence = DeploymentEvidence.collect(
        deploy_root,
        user_scope=user_scope,
        lockfile=lockfile,
        lockfile_root=lockfile_root,
        diagnostics=diagnostics,
        kept=(),
    )
    verdicts = {claim: evidence.verdict(claim, deploy_root / claim) for claim in present}
    return {claim: verdict for claim, verdict in verdicts.items() if verdict != AUTHORIZED}
