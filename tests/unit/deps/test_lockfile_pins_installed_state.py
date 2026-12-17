"""A lock that records staged local files has had an install (#6658 review, #6550)."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockFile
from apm_cli.deps.lockfile_pins import holds_only_pins

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-DOC-gitattributes-generated-marking")]

_PIN = (
    "lockfile_version: '4'\n"
    "dependencies:\n"
    "- repo_url: _local/review\n"
    "  source: local\n"
    "  local_path: ./.claude/skills/review\n"
    f"  content_hash: sha256:{'a' * 64}\n"
    "  content_hash_framed: true\n"
)
_STAGED = (
    "local_staged_files:\n"
    "- .apm-local/staged/AGENTS.md\n"
    "local_staged_file_hashes:\n"
    f"  .apm-local/staged/AGENTS.md: sha256:{'b' * 64}\n"
)


@pytest.mark.parametrize(("staged", "only_pins"), [(False, True), (True, False)])
def test_a_lock_with_staged_local_files_is_not_pins_only(
    tmp_path: Path, staged: bool, only_pins: bool
) -> None:
    """QL on #6658 (red at 6e30c3a8 for staged): an instructions-only local bundle
    records only staged files, which is installed state, so the next install is not
    a first install and writes no .gitattributes block unasked."""
    path = tmp_path / "apm.lock.yaml"
    path.write_text(_PIN + (_STAGED if staged else ""), encoding="utf-8")
    lock = LockFile.read(path)

    assert lock is not None and bool(lock.local_staged_files) is staged
    assert holds_only_pins(lock) is only_pins
