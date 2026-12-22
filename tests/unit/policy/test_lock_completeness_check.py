"""``audit --ci`` refuses a lockfile missing a row ``apm install`` writes (#7381)."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
from apm_cli.core.remediation import FROZEN_LOCKFILE_WITHHELD
from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.policy.lock_completeness_check import CHECK_NAME, check_lock_records_deployments

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I3")]

_HASH = "sha256:" + "a" * 64
_FOLDER = ".agents/skills/a"
_SKILL = f"{_FOLDER}/SKILL.md"
_NESTED = ".agents/skills/bundle/inner/SKILL.md"


def _lock(rows: list[str], hashed: list[str]) -> LockFile:
    lock = LockFile(lockfile_version="1", generated_at="2025-01-01T00:00:00+00:00")
    lock.add_dependency(
        LockedDependency(
            repo_url="https://github.com/o/r",
            resolved_commit="a" * 40,
            deployed_files=rows,
            deployed_file_hashes=dict.fromkeys(hashed, _HASH),
        )
    )
    return lock


@pytest.mark.parametrize(
    ("rows", "hashed", "implied"),
    [
        ([_FOLDER, _SKILL], [_SKILL], {_FOLDER, _SKILL}),
        ([_SKILL], [_SKILL], {_FOLDER, _SKILL}),
        ([_FOLDER], [_SKILL], {_FOLDER, _SKILL}),
        ([".agents/skills/bundle", _NESTED], [_NESTED], {_NESTED}),
    ],
    ids=["complete", "folder-row-missing", "file-row-missing", "nested-in-recorded-bundle"],
)
def test_the_rows_a_lock_implies_are_its_hashes_and_their_skill_folders(
    rows: list[str], hashed: list[str], implied: set[str]
) -> None:
    lock = _lock(rows, hashed)

    assert DeploymentLedgerCodec.implied_deployed_rows(lock) == frozenset(implied)


def test_a_complete_lock_passes(tmp_path: Path) -> None:
    result = check_lock_records_deployments(_lock([_FOLDER, _SKILL], [_SKILL]), tmp_path)

    assert (result.name, result.passed, result.details) == (CHECK_NAME, True, [])


@pytest.mark.parametrize(
    ("rows", "missing"),
    [([_SKILL], _FOLDER), ([_FOLDER], _SKILL)],
    ids=["folder-row", "file-row"],
)
def test_a_lock_missing_a_row_fails_with_the_frozen_remedy(
    tmp_path: Path, rows: list[str], missing: str
) -> None:
    (tmp_path / _SKILL).parent.mkdir(parents=True)
    (tmp_path / _SKILL).write_text("skill\n", encoding="ascii")

    result = check_lock_records_deployments(_lock(rows, [_SKILL]), tmp_path)

    assert (result.name, result.passed) == (CHECK_NAME, False)
    assert result.details == [
        f"{missing} is deployed by apm install but not recorded in apm.lock.yaml"
    ]
    assert result.next_step == FROZEN_LOCKFILE_WITHHELD.sentence()
    assert "apm install --no-frozen" in result.next_step


@pytest.mark.parametrize(
    "own", ["notes.md", "sub/notes.md"], ids=["file-beside-skill", "file-in-subfolder"]
)
def test_a_missing_folder_row_is_not_reported_when_the_folder_holds_your_own_file(
    tmp_path: Path, own: str
) -> None:
    for rel in (_SKILL, f"{_FOLDER}/{own}"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("x\n", encoding="ascii")

    result = check_lock_records_deployments(_lock([_SKILL], [_SKILL]), tmp_path)

    assert (result.passed, result.details) == (True, [])
