"""The other scope's lock claims are read once per command and indexed (#5622 perf).

PROMISE: P-LAW-ownership.preserve_unowned -- cleanup never removes a file the
other scope sharing HOME still records, whether it is an exact file claim or
lies below a directory claim; an unreadable other lock keeps every file.
Cost: one lockfile read per command (not per package) and O(path depth) per
stale path (not O(claims)).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.core.invocation_memo import invocation_scope
from apm_cli.deps.lockfile import LockFile
from apm_cli.integration import hook_shared_scope

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-ownership.preserve_unowned")]

_LOCK = """\
version: 1
dependencies:
  - repo_url: acme/shared
    host: github.com
    resolved_commit: abc123
    depth: 1
    deployed_files:
      - .claude/hooks/shared/scripts/run.sh
      - .claude/skills/shared/
"""


@pytest.fixture
def shared_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    apm_home = home / ".apm"
    apm_home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("APM_HOME", str(apm_home))
    (apm_home / "apm.lock.yaml").write_text(_LOCK, encoding="utf-8")
    return home


_MANAGED = {
    ".claude/hooks/shared/scripts/run.sh",  # exact file claim: kept
    ".claude/skills/shared/SKILL.md",  # below a directory claim: kept
    ".claude/skills/shared-other/SKILL.md",  # a sibling, not below the claim: dropped
    ".claude/hooks/mine/scripts/run.sh",  # unclaimed: dropped
}


def test_claims_cover_exact_files_and_directory_descendants_only(shared_home: Path) -> None:
    left = hook_shared_scope.drop_other_scope_files(_MANAGED, shared_home, user_scope=False)

    assert left == {
        ".claude/skills/shared-other/SKILL.md",
        ".claude/hooks/mine/scripts/run.sh",
    }


def test_many_packages_read_the_other_lock_once(
    shared_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads: list[Path] = []
    real_read = LockFile.read.__func__

    def counting(cls, path, *args, **kwargs):
        reads.append(Path(path))
        return real_read(cls, path, *args, **kwargs)

    # Counted at the lockfile I/O seam; the claim index itself runs unpatched.
    monkeypatch.setattr(LockFile, "read", classmethod(counting))
    with invocation_scope():
        for _ in range(25):
            hook_shared_scope.drop_other_scope_files(_MANAGED, shared_home, user_scope=False)

    assert len(reads) == 1, reads


def test_an_unreadable_other_lock_keeps_every_file(shared_home: Path) -> None:
    (shared_home / ".apm" / "apm.lock.yaml").write_text("version: [broken\n", encoding="utf-8")

    with invocation_scope():
        first = hook_shared_scope.drop_other_scope_files(_MANAGED, shared_home, user_scope=False)
        again = hook_shared_scope.drop_other_scope_files(_MANAGED, shared_home, user_scope=False)

    assert first == again == set()
