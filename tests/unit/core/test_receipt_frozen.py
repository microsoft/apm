"""frozen_receipt_rows: a --frozen receipt row needs this command's own write (#7537)."""

from __future__ import annotations

import os
import sys
from types import SimpleNamespace

import pytest

from apm_cli.core.receipt_frozen import frozen_receipt_rows
from apm_cli.deps.lockfile import suppress_lockfile_writes
from apm_cli.integration.write_seam import atomic_write_text

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-lockfile.frozen_preserves_bytes"),
]


def _rows(tmp_path, deployed):
    """One new receipt row (no receipt on disk yet) for the file at *deployed*."""
    session = SimpleNamespace(state_path=tmp_path / "receipts" / "absent.json")
    record = SimpleNamespace(content_hash="sha256:" + "0" * 64)
    key = "claude||user|skills/s/SKILL.md"
    with suppress_lockfile_writes():
        return frozen_receipt_rows(
            session, {key: record}, {key: os.fspath(deployed)}, {key: ["a", "[]"]}, {}
        )


def test_a_file_the_command_wrote_in_the_same_second_is_persisted(tmp_path, monkeypatch):
    # Authorship is the write seam's record, never a timestamp: a write that lands
    # at or before any clock mark (coarse mtime, clock step) still counts.
    monkeypatch.setattr("apm_cli.core.receipt_frozen._STARTED_NS", 2**62, raising=False)
    deployed = tmp_path / "skills" / "s" / "SKILL.md"
    deployed.parent.mkdir(parents=True)
    atomic_write_text(deployed, "Written\n")

    rows = _rows(tmp_path, deployed)

    assert rows != (), "a file this command wrote must be persisted"
    assert list(rows[1].values()) == [os.fspath(deployed)]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX chmod changes ctime")
def test_an_adopted_file_touched_by_another_process_is_not_persisted(tmp_path):
    # A file APM did not write stays unrecorded even when something else changed
    # its metadata during the run.
    deployed = tmp_path / "skills" / "t" / "SKILL.md"
    deployed.parent.mkdir(parents=True)
    with open(deployed, "w", encoding="utf-8") as handle:  # not through the seam
        handle.write("Adopted\n")
    os.chmod(deployed, 0o600)
    os.utime(deployed)

    assert _rows(tmp_path, deployed) == ()
