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


def test_a_replay_with_no_record_reads_no_lockfile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """QL (2a): with nothing pending, the entry replay returns before it reads the
    lockfile; counted at the I/O boundary (every file open the process audits)."""
    import sys

    from apm_cli.install.manifest_journal import replay_abandoned_manifest

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    workspace = tmp_path / "project"
    workspace.mkdir()
    (workspace / "apm.yml").write_text("name: p\nversion: 1.0.0\n", encoding="utf-8")
    (workspace / "apm.lock.yaml").write_text("lockfile_version: '4'\n", encoding="utf-8")
    opened: list[str] = []
    _OPENS.append(opened)
    if not _HOOKED:
        sys.addaudithook(_record_open)
        _HOOKED.append(True)
    try:
        replay_abandoned_manifest(workspace, None, workspace / "apm.yml")
    finally:
        _OPENS.remove(opened)

    assert (workspace / "apm.lock.yaml").read_text(encoding="utf-8") == "lockfile_version: '4'\n"
    assert [path for path in opened if path.endswith("apm.lock.yaml")] == [], opened


# An audit hook cannot be removed, so one process-wide hook records opens only while a
# cell listens (each cell appends its own list).
_OPENS: list[list[str]] = []
_HOOKED: list[bool] = []


def _record_open(event: str, args: tuple) -> None:
    if event == "open" and _OPENS and isinstance(args[0], (str, bytes)):
        _OPENS[-1].append(args[0] if isinstance(args[0], str) else args[0].decode())
