"""Where a workspace's manifest record lives is hashed once per process (#7003 perf)."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from apm_cli.install.manifest_journal import manifest_record_path

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
]


def test_a_workspace_record_path_is_hashed_once_per_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Replay, settle and the journal each ask where a workspace's record lives; the
    name is a pure function of the path, so one sha256 answers them all, and another
    workspace still gets its own record."""
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    workspace = tmp_path / "project"
    real = hashlib.sha256
    calls: list[bytes] = []

    def counted(data: bytes = b"", **kwargs):
        calls.append(data)
        return real(data, **kwargs)

    monkeypatch.setattr("hashlib.sha256", counted)
    first = manifest_record_path(workspace)

    again = [manifest_record_path(workspace) for _ in range(3)]
    other = manifest_record_path(tmp_path / "other")

    assert again == [first] * 3
    assert other != first and other.parent == first.parent
    assert len(calls) == 2, calls
