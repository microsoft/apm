"""#7891 (5049167851): while another live process owns an install record, neither a read
nor the locked replay's clean rewrites or removes it. Spawns that owner, so it sits here."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from apm_cli.install.locking import release_record_owner
from apm_cli.install.manifest_journal import ManifestJournal, _load
from apm_cli.install.manifest_restore import clean_record

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-LAW-auth.credentials_isolated"),
]

_SECRET = "FAKE0secret"
_PRIOR = b"name: proj\nversion: 1.0.0\n"


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    root = tmp_path / "project"
    root.mkdir()
    (root / "apm.yml").write_bytes(_PRIOR)
    return root


def _old_record(workspace: Path) -> ManifestJournal:
    """A killed install's record as an earlier version kept it: the argument as typed."""
    journal = ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, ["./x"])
    journal.expect((_PRIOR + b"dependencies:\n  apm: [o/r]\n").decode())
    record = json.loads(journal.path.read_text(encoding="utf-8"))
    record["packages"] = [f"https://x-access-token:{_SECRET}@github.com/o/r"]
    journal.path.write_text(json.dumps(record), encoding="utf-8")
    release_record_owner(journal.path)  # its install died
    return journal


@pytest.mark.skipif(os.name == "nt", reason="the owner lock is a POSIX flock here")
def test_a_record_a_live_install_owns_is_never_rewritten_or_removed(workspace: Path) -> None:
    """5049167851: while another live process holds the record's owner lock, neither a
    read nor the replay's clean changes it."""
    journal = _old_record(workspace)
    before = journal.path.read_bytes()
    owner = subprocess.Popen(
        [sys.executable, "-c", _HOLD_OWNER, str(journal.path)],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert owner.stdout is not None and owner.stdout.readline().strip() == "held"
        _load(journal.path, workspace)
        clean_record(workspace)
        assert journal.path.read_bytes() == before
    finally:
        owner.kill()
        owner.wait()


_HOLD_OWNER = """
import sys, time
from pathlib import Path
from apm_cli.install.locking import hold_record_owner
hold_record_owner(Path(sys.argv[1]))
print("held", flush=True)
time.sleep(60)
"""
