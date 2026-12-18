"""Project audit receipts: one fsync'd writer, read by apm audit (#6989)."""

from __future__ import annotations

import json
import os

import pytest

from apm_cli.core.deployment_audit_receipts import (
    audit_receipts_path,
    read_audit_receipts,
    record_audit_receipt,
    render_audit_receipts,
)
from apm_cli.integration.write_seam import previewing

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-SPEC-oci-install-pipeline")]

DIGEST = "sha256:" + "a" * 64
OVERRIDE = {
    "kind": "override",
    "code": "withdrawn",
    "digest": DIGEST,
    "ref": "nvcr.io/nvidia/skills/x",
    "who": "alice",
    "when": "2026-12-14T01:00:00Z",
    "why": "reproduce run\n42",
}


class _Logger:
    def __init__(self):
        self.lines: list[str] = []

    def info(self, message, symbol="info"):
        self.lines.append("[i] " + message)

    def warning(self, message, symbol="warning"):
        self.lines.append("[!] " + message)


def test_receipts_append_one_line_each_and_keep_the_state_dir_ignored(tmp_path):
    record_audit_receipt(tmp_path, OVERRIDE)
    record_audit_receipt(tmp_path, {"kind": "mirror-fetch", "digest": DIGEST})

    path = audit_receipts_path(tmp_path)
    lines = path.read_text(encoding="ascii").splitlines()
    assert [json.loads(line)["kind"] for line in lines] == ["override", "mirror-fetch"]
    assert (path.parent / ".gitignore").read_text() == "*\n"
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600


def test_an_unknown_kind_is_refused_and_nothing_is_written(tmp_path):
    with pytest.raises(ValueError, match="unknown audit receipt kind"):
        record_audit_receipt(tmp_path, {"kind": "note"})

    assert not audit_receipts_path(tmp_path).parent.exists()


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs privileges on Windows")
def test_a_linked_state_dir_is_refused(tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    (project / ".apm-local").symlink_to(elsewhere, target_is_directory=True)

    with pytest.raises(OSError):
        record_audit_receipt(project, OVERRIDE)

    assert list(elsewhere.iterdir()) == []


def test_a_dry_run_writes_no_receipt(tmp_path):
    with previewing():
        record_audit_receipt(tmp_path, OVERRIDE)

    assert not audit_receipts_path(tmp_path).exists()


def test_audit_lists_receipts_and_counts_unreadable_lines(tmp_path):
    record_audit_receipt(tmp_path, OVERRIDE)
    with open(audit_receipts_path(tmp_path), "a", encoding="ascii") as fh:
        fh.write("not json\n")
    logger = _Logger()

    render_audit_receipts(tmp_path, logger)

    receipts, skipped = read_audit_receipts(tmp_path)
    assert (len(receipts), skipped) == (1, 1)
    assert logger.lines == [
        "[i] 1 audit receipt(s) in .apm-local/audit-receipts.jsonl:",
        f"[i]   override withdrawn {DIGEST} by alice at 2026-12-14T01:00:00Z: "
        "reproduce run 42 (nvcr.io/nvidia/skills/x)",
        "[!] 1 unreadable line(s) in .apm-local/audit-receipts.jsonl",
    ]
