"""A local bundle's retiring note makes its uninstall record update resumable (#4987)."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest

from apm_cli.install.local_bundle_pending import (
    _sources_unreadable,
    drop_bundle_exec_type,
    mark_bundle_retiring,
    record_bundle_executables,
    recorded_sources,
    retiring_bundle_slugs,
)

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I7")]

_RECORD = Path("apm_modules") / ".local-bundle-pending.json"


def _bundles(root: Path) -> dict:
    path = root / _RECORD
    return json.loads(path.read_text(encoding="utf-8"))["bundles"] if path.is_file() else {}


def test_a_note_marks_only_a_recorded_type_and_the_drop_clears_it(tmp_path: Path) -> None:
    record_bundle_executables(tmp_path, "pkg", "pkg#1@sha256:aa", ["hooks", "mcp"])
    record_bundle_executables(tmp_path, "parked", "parked#1@sha256:bb", ["hooks"])

    mark_bundle_retiring(tmp_path, "pkg", "hooks")
    mark_bundle_retiring(tmp_path, "pkg", "lsp")

    assert retiring_bundle_slugs(tmp_path, "hooks") == {"pkg"}
    assert _bundles(tmp_path)["pkg"]["retiring"] == ["hooks"]

    drop_bundle_exec_type(tmp_path, "pkg", "hooks")

    assert _bundles(tmp_path) == {
        "parked": {"approval_key": "parked#1@sha256:bb", "exec_types": ["hooks"]},
        "pkg": {"approval_key": "pkg#1@sha256:aa", "exec_types": ["mcp"]},
    }
    assert retiring_bundle_slugs(tmp_path, "hooks") == set()
    assert '"retiring"' not in (tmp_path / _RECORD).read_text(encoding="utf-8")


def test_a_reinstall_replaces_the_note(tmp_path: Path) -> None:
    record_bundle_executables(tmp_path, "pkg", "pkg#1@sha256:aa", ["hooks"])
    mark_bundle_retiring(tmp_path, "pkg", "hooks")

    record_bundle_executables(tmp_path, "pkg", "pkg#1@sha256:aa", ["hooks"])

    assert retiring_bundle_slugs(tmp_path, "hooks") == set()
    assert '"retiring"' not in (tmp_path / _RECORD).read_text(encoding="utf-8")


def test_a_failed_update_leaves_the_previous_record_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A write that fails part-way never truncates the record (#4992 review)."""
    import errno
    import os

    record_bundle_executables(tmp_path, "pkg", "pkg#1@sha256:aa", ["hooks"])
    record_bundle_executables(tmp_path, "other", "other#1@sha256:bb", ["mcp"])
    mark_bundle_retiring(tmp_path, "pkg", "hooks")
    record = tmp_path / _RECORD
    before = record.read_bytes()
    write_text, replace = Path.write_text, os.replace

    def truncating(self, data, *args, **kwargs):
        if self == record:
            write_text(self, "", *args, **kwargs)
            raise OSError(errno.ENOSPC, "injected failed write", str(self))
        return write_text(self, data, *args, **kwargs)

    def refused(src, dst, *args, **kwargs):
        if Path(dst) == record:
            raise OSError(errno.EACCES, "injected locked record", str(dst))
        return replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", truncating)
    monkeypatch.setattr(os, "replace", refused)

    with pytest.raises(OSError, match="injected"):
        drop_bundle_exec_type(tmp_path, "pkg", "hooks")

    assert record.read_bytes() == before
    assert retiring_bundle_slugs(tmp_path, "hooks") == {"pkg"}


@pytest.mark.parametrize("update", ["mark", "drop"])
def test_an_unreadable_record_stops_the_update(tmp_path: Path, update: str) -> None:
    """Unreadable state is reported, never read as empty and skipped (#4992 review)."""
    record = tmp_path / _RECORD
    record.parent.mkdir(parents=True)
    record.write_text("{not json\n", encoding="utf-8")

    with pytest.raises(ValueError, match="cannot be read"):
        if update == "mark":
            mark_bundle_retiring(tmp_path, "pkg", "hooks")
        else:
            drop_bundle_exec_type(tmp_path, "pkg", "hooks")

    assert record.read_text(encoding="utf-8") == "{not json\n"


def test_skipped_bundle_file_lines_read_the_lock_once_per_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#5602 review: naming N differing files reads apm.lock.yaml once per command."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.deps import lockfile as lockfile_module
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.install import local_bundle_paths

    monkeypatch.chdir(tmp_path)
    lock = LockFile()
    lock.local_deployed_files = [f".claude/skills/s{index}/SKILL.md" for index in range(5)]
    lock.local_deployed_file_hashes = {".claude/skills/s0/SKILL.md": "sha256:" + "a" * 64}
    lock.write(tmp_path / "apm.lock.yaml")
    lock_bytes = (tmp_path / "apm.lock.yaml").read_bytes()
    reads = []
    real_read = LockFile.read.__func__
    monkeypatch.setattr(
        lockfile_module.LockFile,
        "read",
        classmethod(lambda cls, path: reads.append(path) or real_read(cls, path)),
    )
    with invocation_scope():
        lines = [
            local_bundle_paths.skipped_bundle_file_message(path, tmp_path, None)
            for path in lock.local_deployed_files
        ]

    assert len(reads) == 1, reads
    assert (tmp_path / "apm.lock.yaml").read_bytes() == lock_bytes  # naming never writes
    # The memo is per command: a later command reads the lock again.
    with invocation_scope():
        local_bundle_paths.skipped_bundle_file_message(lock.local_deployed_files[1], tmp_path, None)
    assert len(reads) == 2, reads
    assert lines[0].startswith("Skipped "), lines
    assert all("APM has no record of the bytes" in line for line in lines[1:]), lines


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX named pipes")
def test_a_kept_sources_file_that_is_a_fifo_reads_as_empty_without_waiting(
    tmp_path: Path,
) -> None:
    """A FIFO where the keyless sources file goes selects nothing and is never
    waited on: the read returns at once, and the FIFO is left in place."""
    fifo = tmp_path / ".apm-local" / "local-bundle-sources.json"
    fifo.parent.mkdir()
    os.mkfifo(fifo)
    found: list[dict] = []
    reader = threading.Thread(
        target=lambda: found.append(recorded_sources(tmp_path, tmp_path)), daemon=True
    )

    reader.start()
    reader.join(timeout=10)
    blocked = reader.is_alive()
    if blocked:  # release the reader so the run can end
        os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
        reader.join(timeout=10)

    assert not blocked, "the read waited on the FIFO"
    assert found == [{}]
    assert fifo.exists() and not fifo.is_file()


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ("missing", None),
        ("not-a-folder", None),
        ("readable", None),
        ("unsearchable", "Permission denied"),
    ],
)
def test_only_a_missing_kept_sources_file_reads_as_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str, expected: str | None
) -> None:
    """A folder that cannot be searched hides the kept-source file without removing it:
    its status error refuses like a read error; only a missing file, or a state folder
    that is a file, reads as no record (#7277 review 5054967516)."""
    import errno

    sources = tmp_path / ".apm-local" / "local-bundle-sources.json"
    if state == "not-a-folder":
        sources.parent.write_text("", encoding="utf-8")
    elif state != "missing":
        sources.parent.mkdir()
        sources.write_text('{"workspaces": {}}', encoding="utf-8")
    if state == "unsearchable":
        lstat = os.lstat
        path_lstat = Path.lstat

        def denied(path, *args, **kwargs):
            if Path(path) == sources:
                raise PermissionError(errno.EACCES, "Permission denied", str(path))
            return lstat(path, *args, **kwargs)

        def denied_path_lstat(self, *args, **kwargs):
            if self == sources:
                raise PermissionError(errno.EACCES, "Permission denied", str(self))
            return path_lstat(self, *args, **kwargs)

        monkeypatch.setattr(os, "lstat", denied)
        monkeypatch.setattr(Path, "lstat", denied_path_lstat)

    assert _sources_unreadable(tmp_path) == expected
    # The status check never rewrites or removes the record.
    if state == "missing":
        assert not sources.exists()
    elif state == "not-a-folder":
        assert sources.parent.read_text(encoding="utf-8") == ""
    else:
        assert sources.read_text(encoding="utf-8") == '{"workspaces": {}}'


@pytest.mark.skipif(os.name == "nt", reason="needs an unprivileged symlink")
@pytest.mark.parametrize("shape", ["moved-dir", "dangling-dir", "leaf-file", "dangling-leaf"])
def test_a_linked_apm_local_reads_as_unreadable(tmp_path: Path, shape: str) -> None:
    """A symlinked .apm-local directory or leaf sources file reads as 'linked path'
    instead of following the link or hiding a kept source (#8050)."""
    import shutil

    state = tmp_path / ".apm-local"
    sources = state / "local-bundle-sources.json"
    aside = tmp_path / "apm-local-aside"
    target_file = tmp_path / "outside-sources.json"
    payload = '{"workspaces": {".": {"nb-inst": {"source": "/old"}}}}'
    if shape == "moved-dir":
        state.mkdir()
        sources.write_text(payload, encoding="utf-8")
        shutil.move(str(state), str(aside))
        state.symlink_to(aside, target_is_directory=True)
    elif shape == "dangling-dir":
        state.symlink_to(aside, target_is_directory=True)
    elif shape == "leaf-file":
        state.mkdir()
        target_file.write_text(payload, encoding="utf-8")
        sources.symlink_to(target_file)
    else:
        state.mkdir()
        sources.symlink_to(target_file)

    assert _sources_unreadable(tmp_path) == "linked path"
    if shape == "moved-dir":
        assert (aside / "local-bundle-sources.json").read_text(encoding="utf-8") == payload
    elif shape == "leaf-file":
        assert target_file.read_text(encoding="utf-8") == payload
