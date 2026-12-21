"""frozen_receipt_rows: a --frozen run replaces a receipt row only for its own write (#7537)."""

from __future__ import annotations

import json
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

_KEY = "claude||user|skills/s/SKILL.md"
_VERIFIED = "sha256:" + "0" * 64
_RECEIPTED = "sha256:" + "1" * 64


def _rows(tmp_path, deployed, receipted=None):
    """The frozen rows for one verified record of *deployed*; *receipted* is the
    hash the on-disk receipt already holds for that file (``None``: no row yet)."""
    state = tmp_path / "receipts" / "state.json"
    if receipted is not None:
        state.parent.mkdir(parents=True)
        row = {
            "kind": "target-relative",
            "target": "claude",
            "value": "skills/s/SKILL.md",
            "runtime": None,
            "scope": "user",
            "owners": ["a"],
            "active_owner": "a",
            "content_hash": receipted,
        }
        payload = {
            "records": [row],
            "destinations": {_KEY: os.fspath(deployed)},
            "bindings": {_KEY: ["a", "[]"]},
        }
        state.write_text(json.dumps(payload), encoding="utf-8")
    session = SimpleNamespace(state_path=state)
    record = SimpleNamespace(content_hash=_VERIFIED)
    with suppress_lockfile_writes():
        return frozen_receipt_rows(
            session, {_KEY: record}, {_KEY: os.fspath(deployed)}, {_KEY: ["a", "[]"]}, {}
        )


def _deployed(tmp_path):
    deployed = tmp_path / "skills" / "s" / "SKILL.md"
    deployed.parent.mkdir(parents=True)
    return deployed


def test_a_receipted_file_the_command_rewrote_with_an_old_timestamp_is_persisted(
    tmp_path, monkeypatch
):
    # Authorship is the write seam's record, never a timestamp: a write whose
    # times read as older than the command (coarse mtime, clock step) still counts.
    monkeypatch.setattr("apm_cli.core.receipt_frozen._STARTED_NS", 2**62, raising=False)
    deployed = _deployed(tmp_path)
    atomic_write_text(deployed, "Written\n")
    os.utime(deployed, (0, 0))

    rows = _rows(tmp_path, deployed, receipted=_RECEIPTED)

    assert rows != (), "a file this command wrote must be persisted"
    assert rows[0][_KEY].content_hash == _VERIFIED
    assert list(rows[1].values()) == [os.fspath(deployed)]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX chmod changes ctime")
def test_a_receipted_file_changed_by_another_process_is_not_re_blessed(tmp_path):
    # A file APM did not write keeps its receipt row even when something else
    # changed its bytes and metadata during the run.
    deployed = _deployed(tmp_path)
    with open(deployed, "w", encoding="utf-8") as handle:  # not through the seam
        handle.write("Changed elsewhere\n")
    os.chmod(deployed, 0o600)
    os.utime(deployed)

    assert _rows(tmp_path, deployed, receipted=_RECEIPTED) == ()


def test_a_verified_file_with_no_receipt_row_is_recorded(tmp_path):
    # A fresh clone's committed deployment: frozen verifies it against the lock
    # and records it, so the install that follows rewrites nothing (journey J02).
    deployed = _deployed(tmp_path)
    with open(deployed, "w", encoding="utf-8") as handle:  # committed, not written
        handle.write("Committed\n")

    rows = _rows(tmp_path, deployed)

    assert rows != (), "a verified file with no receipt row must be recorded"
    assert rows[0][_KEY].content_hash == _VERIFIED
