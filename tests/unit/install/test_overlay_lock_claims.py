"""The lock-claim match the apm list personal layer uses (#6608 FK1wk, #6846).

A path the team lock claims, by the file or a folder above it, in any letter case
and any spelling of the same path (``./``, repeated or trailing ``/``), is the
team's: the lock wins over a stale personal receipt.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.install import overlay_lock_claims

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I1")]

_RECEIPT = ".agents/skills/review/SKILL.md"


def _write_lock(root: Path, *claims: str) -> None:
    """A real apm.lock.yaml recording *claims* verbatim, read back by the owner."""
    lock = LockFile(
        lockfile_version="1", generated_at="2025-01-01T00:00:00+00:00", apm_version="0.0.0"
    )
    lock.add_dependency(
        LockedDependency(
            repo_url="https://github.com/o/r",
            resolved_ref="main",
            resolved_commit="a" * 40,
            depth=1,
            deployed_files=list(claims),
        )
    )
    (root / "apm.lock.yaml").write_text(lock.to_yaml(), encoding="utf-8")


@pytest.mark.parametrize(
    "claim",
    [
        ".agents/skills/review/SKILL.md",
        ".agents/skills/review",
        ".agents/skills/review/",
        "./.agents/skills/review/",
        ".agents//skills/review",
        ".Agents/Skills/Review",
    ],
)
def test_a_lock_claim_in_any_spelling_claims_the_receipt_path(claim: str, tmp_path: Path) -> None:
    _write_lock(tmp_path, claim)

    claimed = overlay_lock_claims.lock_claimed(
        tmp_path, [_RECEIPT, ".agents/skills/other/SKILL.md"]
    )

    assert claimed == frozenset({_RECEIPT}), claimed


def test_a_claim_on_a_sibling_folder_never_claims_the_receipt_path(tmp_path: Path) -> None:
    _write_lock(tmp_path, ".agents/skills/review-2", ".")

    assert overlay_lock_claims.lock_claimed(tmp_path, [_RECEIPT]) == frozenset()
