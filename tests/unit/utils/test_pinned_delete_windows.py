"""The Windows retirement deletes only the file it hashed (#6836 review FWc6S).

PROMISE: a personal file edited in place after its hash is read is kept, never
deleted, on the Windows branch too, as the POSIX stat-token check keeps it.
"""

from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

import pytest

from apm_cli.utils import pinned_delete

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I1")]


def _edit_after_the_hash(monkeypatch: pytest.MonkeyPatch, target: Path) -> None:
    """The file is rewritten in place right after its bytes are read (the read handle's
    close), at the I/O boundary: one shot, never through the owner's hashing."""
    real_open = open
    fired = []

    class _ReadThenEdit:
        def __init__(self, handle) -> None:
            self._handle = handle

        def __enter__(self):
            return self._handle.__enter__()

        def __exit__(self, *exc) -> bool | None:
            closed = self._handle.__exit__(*exc)
            target.write_bytes(target.read_bytes() + b"edited after the hash\n")
            return closed

    def _open(file, mode="r", *args, **kwargs):
        handle = real_open(file, mode, *args, **kwargs)
        if fired or Path(file) != target or "r" not in mode:
            return handle
        fired.append(file)
        return _ReadThenEdit(handle)

    monkeypatch.setattr(pinned_delete, "open", _open, raising=False)


def test_a_file_edited_after_its_hash_is_kept_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / ".agents" / "skills" / "review" / "SKILL.md"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"receipted bytes\n")
    expected = hashlib.sha256(b"receipted bytes\n").hexdigest()
    _edit_after_the_hash(monkeypatch, target)

    outcome = pinned_delete._retire_windows(target, expected)

    assert outcome == "edited"
    assert target.read_bytes() == b"receipted bytes\nedited after the hash\n"


def test_an_unchanged_file_is_deleted_on_windows(tmp_path: Path) -> None:
    """Control: the receipted bytes, untouched, are retired."""
    target = tmp_path / "SKILL.md"
    target.write_bytes(b"receipted bytes\n")

    outcome = pinned_delete._retire_windows(
        target, hashlib.sha256(b"receipted bytes\n").hexdigest()
    )

    assert outcome == "deleted"
    assert not target.exists()


@pytest.mark.parametrize("replacement", ["directory", "link"])
def test_a_receipted_file_replaced_by_another_entry_is_kept_on_windows(
    tmp_path: Path, replacement: str
) -> None:
    """#6836 FYurY: ``missing`` is reserved for an absent entry. A directory or link
    that took the receipted name is kept and named (``edited``), as on POSIX, so
    its receipt and exclude line stay and the path never becomes stageable."""
    target = tmp_path / ".github" / "instructions" / "mine.instructions.md"
    target.parent.mkdir(parents=True)
    if replacement == "directory":
        target.mkdir()
    else:
        (tmp_path / "elsewhere.md").write_bytes(b"receipted bytes\n")
        target.symlink_to(tmp_path / "elsewhere.md")

    outcome = pinned_delete._retire_windows(
        target, hashlib.sha256(b"receipted bytes\n").hexdigest()
    )

    assert outcome == "edited"
    assert target.is_symlink() or target.is_dir()


def test_an_absent_receipted_file_is_missing_on_windows(tmp_path: Path) -> None:
    """Control: nothing at the receipted name reads as ``missing``."""
    outcome = pinned_delete._retire_windows(tmp_path / "gone.md", "0" * 64)

    assert outcome == "missing"


def test_an_unchanged_file_is_deleted_when_the_path_stat_lags_the_handle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6868 (t4a Windows red): on NTFS a path stat may come from a lazily updated
    directory entry. The recheck compares a handle stat with the handle stat the
    token came from, so an unchanged file is retired, never kept as 'edited'."""
    import os

    target = tmp_path / "SKILL.md"
    target.write_bytes(b"receipted bytes\n")
    real_lstat = os.lstat

    class _Stale:
        def __init__(self, status: os.stat_result) -> None:
            self._status = status

        def __getattr__(self, name: str):
            if name == "st_mtime_ns":
                return self._status.st_mtime_ns - 1_000_000_000  # the lagging entry
            return getattr(self._status, name)

    def lagging_lstat(path, *args, **kwargs):
        status = real_lstat(path, *args, **kwargs)
        return _Stale(status) if os.fspath(path) == os.fspath(target) else status

    monkeypatch.setattr(os, "lstat", lagging_lstat)

    outcome = pinned_delete._retire_windows(
        target, hashlib.sha256(b"receipted bytes\n").hexdigest()
    )

    assert outcome == "deleted"
    assert not target.exists()


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs POSIX modes, not root")
def test_a_file_whose_metadata_cannot_be_read_is_kept_and_named_on_windows(
    tmp_path: Path,
) -> None:
    """#6912 review: an access error on the name is not "missing" (that drops the
    receipt). Only ENOENT is missing; any other error keeps the file and names it."""
    target = tmp_path / "rules" / "a.mdc"
    target.parent.mkdir()
    target.write_bytes(b"receipted bytes\n")
    target.parent.chmod(0)  # the folder itself still lstats; the name inside does not
    try:
        outcome = pinned_delete._retire_windows(
            target, hashlib.sha256(b"receipted bytes\n").hexdigest()
        )
    finally:
        target.parent.chmod(0o755)

    assert outcome == "edited"
    assert target.read_bytes() == b"receipted bytes\n"


def _retire(branch: str, root: Path, relative: str, expected: str) -> str:
    if branch == "windows":
        return pinned_delete._retire_windows(root / relative, expected)
    if os.name == "nt":
        pytest.skip("the held-folder branch is POSIX only")
    return pinned_delete.retire_file(root, relative, expected)


@pytest.mark.parametrize("branch", ["held", "windows"])
def test_a_crlf_split_across_a_read_chunk_still_matches_its_lf_receipt(
    tmp_path: Path, branch: str
) -> None:
    """#6859 review: the digest streams in chunks, so the CR that ends one chunk and the
    LF that starts the next still collapse to one LF, as the receipt recorded."""
    head = b"a" * (pinned_delete._CHUNK - 1)
    target = tmp_path / "SKILL.md"
    target.write_bytes(head + b"\r\ntail\r\n")

    outcome = _retire(branch, tmp_path, "SKILL.md", hashlib.sha256(head + b"\ntail\n").hexdigest())

    assert outcome == "deleted"
    assert not target.exists()


@pytest.mark.parametrize("branch", ["held", "windows"])
def test_a_bare_cr_at_a_read_chunk_boundary_stays_hash_visible(tmp_path: Path, branch: str) -> None:
    """Control: only CRLF collapses; a lone CR ending a chunk is kept in the digest, so a
    file that differs from its receipt only by that CR is kept as edited."""
    head = b"a" * (pinned_delete._CHUNK - 1)
    target = tmp_path / "SKILL.md"
    target.write_bytes(head + b"\rtail\n")

    outcome = _retire(branch, tmp_path, "SKILL.md", hashlib.sha256(head + b"tail\n").hexdigest())

    assert outcome == "edited"
    assert target.read_bytes() == head + b"\rtail\n"


@pytest.mark.skipif(os.name != "nt" and os.geteuid() == 0, reason="root deletes anyway")
def test_a_file_the_os_refuses_to_delete_is_kept_as_denied(tmp_path: Path) -> None:
    """FU-6865a (#6865 review, pinned_delete:142): a delete the OS refuses raised out of
    the Windows retirement. On Windows another process holds the file open (a sharing
    violation); elsewhere its folder is not writable. It is kept as denied."""
    target = tmp_path / "rules" / "SKILL.md"
    target.parent.mkdir()
    target.write_bytes(b"receipted bytes\n")
    expected = hashlib.sha256(b"receipted bytes\n").hexdigest()
    if os.name == "nt":
        with target.open("rb"):  # held without delete sharing, as an editor might
            outcome = pinned_delete._retire_windows(target, expected)
    else:
        target.parent.chmod(0o500)
        try:
            outcome = pinned_delete._retire_windows(target, expected)
        finally:
            target.parent.chmod(0o755)

    assert outcome == "denied"
    assert target.read_bytes() == b"receipted bytes\n"


def _swap_on_the_recheck_open(monkeypatch: pytest.MonkeyPatch, target: Path, aside: Path) -> None:
    """At the I/O boundary: the open that follows the hashed read finds the file moved
    aside and a link back to it at the name (the race between a check and an open)."""
    import builtins
    import os

    opens = {"count": 0}

    def swap_before(path) -> None:
        if os.fspath(path) == os.fspath(target):
            opens["count"] += 1
            if opens["count"] == 2:
                os.rename(target, aside)
                os.symlink(aside, target)

    real_open, real_os_open = builtins.open, os.open

    def tracking_open(file, *args, **kwargs):
        swap_before(file)
        return real_open(file, *args, **kwargs)

    def tracking_os_open(path, *args, **kwargs):
        swap_before(path)
        return real_os_open(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", tracking_open)
    monkeypatch.setattr(os, "open", tracking_os_open)


@pytest.mark.skipif(
    sys.platform == "win32", reason="the swap is injected at os.open; Windows opens via CreateFileW"
)
def test_a_link_swapped_in_after_the_hash_is_kept_as_moved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6890 review: the recheck opens the name without following a link, so a file
    moved aside with a link put at its name is reported 'moved'; the link and the
    moved bytes both stay."""
    target = tmp_path / "SKILL.md"
    aside = tmp_path / "aside.md"
    target.write_bytes(b"receipted bytes\n")
    _swap_on_the_recheck_open(monkeypatch, target, aside)

    outcome = pinned_delete._retire_windows(
        target, hashlib.sha256(b"receipted bytes\n").hexdigest()
    )

    assert outcome == "moved"
    assert target.is_symlink()
    assert aside.read_bytes() == b"receipted bytes\n"


def test_a_link_at_the_name_is_never_followed_by_the_recheck(tmp_path: Path) -> None:
    """The recheck's own open refuses a link at the name (the Windows branch rejects a
    reparse point on the opened handle): it is 'moved', never compared through."""
    import os

    real = tmp_path / "real.md"
    real.write_bytes(b"receipted bytes\n")
    with open(real, "rb") as handle:
        token = pinned_delete.stamp_of(os.fstat(handle.fileno()))
    link = tmp_path / "SKILL.md"
    link.symlink_to(real)

    assert pinned_delete._changed_since(link, token) == "moved"
    assert link.is_symlink() and real.read_bytes() == b"receipted bytes\n"


@pytest.mark.parametrize(
    ("tag", "refused"),
    [
        (0xA000000C, True),  # IO_REPARSE_TAG_SYMLINK
        (0xA0000003, True),  # IO_REPARSE_TAG_MOUNT_POINT (junction)
        (0x9000001A, False),  # IO_REPARSE_TAG_CLOUD_6 (a OneDrive placeholder)
        (0x80000013, False),  # IO_REPARSE_TAG_DEDUP
    ],
    ids=["symlink", "mount-point", "cloud-file", "dedup"],
)
def test_only_a_name_surrogate_reparse_point_is_refused(tag: int, refused: bool) -> None:
    """#6911 review (QL): the recheck's handle refuses a link (symlink, junction), so a
    swapped-in link stays 'moved'; a OneDrive cloud file or a deduplicated file is the
    receipted file itself and still retires. 0x400 is FILE_ATTRIBUTE_REPARSE_POINT."""
    assert pinned_delete._name_surrogate(0x400 | 0x20, tag) is refused
    assert pinned_delete._name_surrogate(0x20, tag) is False  # not a reparse point at all


def test_a_recheck_whose_metadata_query_fails_keeps_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6911 review: the recheck's handle opened but its stat failed. The file is kept
    ('edited'), never an error that aborts the whole retirement."""
    import os

    target = tmp_path / "SKILL.md"
    target.write_bytes(b"receipted bytes\n")
    with open(target, "rb") as handle:
        token = pinned_delete.stamp_of(os.fstat(handle.fileno()))

    def failing_fstat(descriptor):
        raise OSError(5, "I/O error")

    monkeypatch.setattr(os, "fstat", failing_fstat)
    outcome = pinned_delete._changed_since(target, token)
    monkeypatch.undo()

    assert outcome == "edited"
    assert target.read_bytes() == b"receipted bytes\n"


@pytest.mark.skipif(sys.platform != "win32", reason="the native handle exists on Windows only")
def test_a_failed_handle_conversion_closes_the_native_handle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6911 review: when the CreateFileW handle cannot become a descriptor, it is
    closed, not leaked, and the file is kept ('edited')."""
    import ctypes
    import msvcrt
    import os

    target = tmp_path / "SKILL.md"
    target.write_bytes(b"receipted bytes\n")
    with open(target, "rb") as handle:
        token = pinned_delete.stamp_of(os.fstat(handle.fileno()))
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.GetProcessHandleCount.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]

    def handles() -> int:
        count = ctypes.c_ulong()
        kernel32.GetProcessHandleCount(kernel32.GetCurrentProcess(), ctypes.byref(count))
        return count.value

    def failing_conversion(handle, flags):
        raise OSError(24, "too many open files")

    monkeypatch.setattr(msvcrt, "open_osfhandle", failing_conversion)
    before = handles()
    outcome = pinned_delete._changed_since(target, token)
    after = handles()
    monkeypatch.undo()

    assert outcome == "edited"
    assert after <= before, (before, after)
    assert target.read_bytes() == b"receipted bytes\n"
