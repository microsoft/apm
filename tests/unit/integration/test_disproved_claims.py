"""Install's carry-forward drops a stale claim only when the evidence disproves it (#5865).

The decision is ``DeploymentEvidence.drops``, active only on the explicit view
``dropping_disproved_claims()`` that install's cleanup loops pass. A claim is
dropped (file kept, one notice, not retained) only when the receipts were read
without error and none names the file, it is not a kept value, and the locked
render ran without it. Every other case keeps today's retention.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.integration.cleanup import DeploymentEvidence, remove_stale_deployed_files
from apm_cli.utils.content_hash import compute_file_hash
from apm_cli.utils.diagnostics import DiagnosticCollector

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-file-level-deploy-sync-cleanup")]

_PATH = ".github/instructions/notes.instructions.md"
_NOTICE = f"lock entry for {_PATH} not proven; dropped"


def _evidence(root: Path, render_dir: Path, case: str) -> DeploymentEvidence:
    user = root / _PATH
    receipts = {}
    if case == "receipt-differs":
        receipts = {user.resolve().as_posix(): "sha256:" + "0" * 64}
    return DeploymentEvidence(
        deploy_root=root,
        receipts=receipts,
        render=None if case == "render-unavailable" else (lambda _owner: render_dir),
        kept=(_PATH,) if case == "kept-value" else (),
        receipts_readable=case != "receipts-unreadable",
    )


@pytest.mark.parametrize(
    ("case", "view", "dropped"),
    [
        ("disproved", True, True),
        ("disproved", False, False),
        ("receipts-unreadable", True, False),
        ("render-unavailable", True, False),
        ("receipt-differs", True, False),
        ("kept-value", True, False),
    ],
)
def test_only_a_disproved_claim_leaves_the_lock(
    tmp_path: Path, case: str, view: bool, dropped: bool
) -> None:
    root = tmp_path / "project"
    user = root / _PATH
    user.parent.mkdir(parents=True)
    user.write_text("---\napplyTo: '**'\n---\n# My own notes\n", encoding="utf-8")
    before = user.read_bytes()
    render_dir = tmp_path / "render"
    (render_dir / ".github" / "instructions").mkdir(parents=True)
    evidence = _evidence(root, render_dir, case)
    diagnostics = DiagnosticCollector()

    result = remove_stale_deployed_files(
        [_PATH],
        root,
        dep_key="owner/pkg",
        targets=None,
        diagnostics=diagnostics,
        evidence=evidence.dropping_disproved_claims() if view else evidence,
        recorded_hashes={_PATH: compute_file_hash(user)},
        receipt_retirements=[],
    )

    messages = [d.message for d in diagnostics._diagnostics]
    assert user.read_bytes() == before
    assert result.deleted == []
    assert (result.disproved == [_PATH]) is dropped
    assert (_PATH in result.retained) is not dropped
    assert messages.count(_NOTICE) == (1 if dropped else 0), messages
    assert not evidence._drops_disproved_claims, "the view never switches the shared evidence"
