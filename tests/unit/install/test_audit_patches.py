"""Patch replay verifies canonical deployment claims and rejects linked inputs."""

from __future__ import annotations

import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.core.deployment_state import DeploymentLocator, DeploymentRecord, LocatorKind
from apm_cli.deps.lockfile import LockFile
from apm_cli.install.audit_patches import (
    AuditPatchReplay,
    PatchReplayError,
    _verify_rendered_claims,
    check_unlinked_replay_path,
)
from apm_cli.utils.content_hash import compute_file_hash

pytestmark = pytest.mark.component("install")

_OWNER = "owner/repo"


def test_rendered_split_claim_uses_ledger_digest(tmp_path: Path) -> None:
    relative = ".github/instructions/rules.instructions.md"
    path = tmp_path / relative
    path.parent.mkdir(parents=True)
    path.write_bytes(b"recorded post-patch content\n")
    locator = DeploymentLocator(LocatorKind.PROJECT_RELATIVE, "copilot", relative, None, "project")
    record = DeploymentRecord(locator, (_OWNER,), _OWNER, compute_file_hash(path))

    _verify_rendered_claims([relative], [record], _OWNER, tmp_path, (), complete=True)
    path.write_bytes(b"wrong rendered content\n")
    with pytest.raises(ValueError, match="rendered deployed-file hash mismatch"):
        _verify_rendered_claims([relative], [record], _OWNER, tmp_path, (), complete=True)
    with pytest.raises(ValueError, match="missing hashed deployment claim"):
        _verify_rendered_claims([relative], [], _OWNER, tmp_path, (), complete=True)


def test_replay_rejects_reparse_point(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    linked = tmp_path / "linked"
    linked.mkdir()
    original = Path.lstat

    def lstat(self: Path) -> object:
        if self == linked:
            return SimpleNamespace(
                st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT
            )
        return original(self)

    monkeypatch.setattr(Path, "lstat", lstat)
    with pytest.raises(ValueError, match="linked or reparse"):
        check_unlinked_replay_path(tmp_path, linked / "source")


@pytest.mark.parametrize(
    ("target", "uri"),
    [
        ("cowork", "cowork://skills/example/SKILL.md"),
        ("copilot-cowork", "cowork://skills/example/SKILL.md"),
    ],
)
def test_live_replay_refuses_unverified_target_receipts(
    tmp_path: Path, target: str, uri: str
) -> None:
    replay = AuditPatchReplay(tmp_path, LockFile(), enabled=False)
    locator = DeploymentLocator(LocatorKind.URI, target, uri, None, "user")
    replay.claims[_OWNER].append(DeploymentRecord(locator, (_OWNER,), _OWNER, "a" * 64))

    with pytest.raises(PatchReplayError, match="missing hashed loose deployment evidence"):
        replay.verify_live_loose_claims(_OWNER, tmp_path, ())
