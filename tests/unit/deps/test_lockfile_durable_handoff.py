"""A SIGTERM at the handoff from a published lockfile to a durable commit (#6457)."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from apm_cli.deps.lockfile_write_authority import (
    LockfileWriter,
    flush_lockfile_writes,
    lockfile_write_scope,
    stage_lockfile,
    unless_lockfile_commits,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-transaction.committed_command_finishes"),
]

_DOC = "lockfile_version: '4'\ndependencies: []\n"


def test_a_sigterm_delivered_at_the_durable_handoff_neither_abandons_nor_rolls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Delivered between the last check and the durable mark, a SIGTERM is deferred: the
    lockfile stays, nothing is abandoned, and the command finishes as interrupted."""
    termination = importlib.import_module("apm_cli.core.termination")
    mark_durable = termination.note_durable_commit

    def deliver_at_the_handoff() -> None:
        termination.request_termination()
        mark_durable()

    monkeypatch.setattr(termination, "note_durable_commit", deliver_at_the_handoff)
    lock, abandoned, interrupted = tmp_path / "apm.lock.yaml", [], False
    try:
        with lockfile_write_scope(LockfileWriter.INSTALL):
            stage_lockfile(lock, _DOC)
            unless_lockfile_commits(lambda: abandoned.append("abandoned"))
    except KeyboardInterrupt:
        interrupted = True

    assert not interrupted
    assert lock.read_text(encoding="utf-8") == _DOC
    assert abandoned == []
    assert termination.termination_deferred()


def test_a_sigterm_deferred_by_one_scope_stops_the_next_before_it_publishes(
    tmp_path: Path,
) -> None:
    """A SIGTERM after one writer scope committed is deferred; a second writer scope in the
    same process must not publish under it, and the first scope's lockfile stays (#6457)."""
    termination = importlib.import_module("apm_cli.core.termination")
    first, second = tmp_path / "a" / "apm.lock.yaml", tmp_path / "b" / "apm.lock.yaml"
    first.parent.mkdir()
    second.parent.mkdir()
    with lockfile_write_scope(LockfileWriter.INSTALL):
        stage_lockfile(first, _DOC)
        flush_lockfile_writes()
        termination.request_termination()  # deferred: the first lockfile is durable
    assert termination.termination_deferred()

    interrupted = False
    try:
        with lockfile_write_scope(LockfileWriter.INSTALL):
            stage_lockfile(second, _DOC)
    except KeyboardInterrupt:
        interrupted = True

    assert interrupted
    assert not second.exists()
    assert first.read_text(encoding="utf-8") == _DOC
