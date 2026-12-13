"""Car D: the local re-pass record on Windows (#5838; AUD W1-W5, W3', W-C1..W-C3).

The volume, drive-type and allowlist decisions are tested on every platform with
a kernel32 double; the NTFS ChangeTime and the home DACL cells need Windows.
"""

from __future__ import annotations

import os
import time
from types import SimpleNamespace

import pytest

from apm_cli.install import read_set, windows_volume

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-PERF-count-budgets")]

_FIXED, _REMOTE, _REMOVABLE = 3, 4, 2


class _Kernel:
    """A kernel32 double: one volume, its drive type and its file-system name."""

    def __init__(self, volume: str, drive: int, fs: str) -> None:
        self.volume, self.drive, self.fs = volume, drive, fs

    def GetVolumePathNameW(self, path, buffer, size):
        buffer.value = self.volume
        return True

    def GetDriveTypeW(self, root):
        return self.drive

    def GetVolumeInformationW(self, root, *args):
        args[5].value = self.fs
        return True


@pytest.mark.parametrize(
    ("volume", "drive", "fs", "expected"),
    [
        ("C:\\", _FIXED, "NTFS", "NTFS"),
        ("D:\\", _FIXED, "ReFS", "ReFS"),
        ("Z:\\", _REMOTE, "NTFS", None),
        ("E:\\", _REMOVABLE, "FAT32", None),
        ("\\\\server\\share\\", _FIXED, "NTFS", None),
    ],
    ids=["ntfs-fixed", "refs-fixed", "ntfs-remote", "fat32-removable", "unc-volume"],
)
def test_the_final_volume_is_trusted_only_as_a_fixed_ntfs_or_refs_drive(
    tmp_path, volume, drive, fs, expected
) -> None:
    """AUD W3'/W-C2: the type is judged on the FINAL path's volume, and only a fixed
    local drive answers; a mapped share, a removable drive or a UNC volume never do."""
    answer = windows_volume.local_fs_type(str(tmp_path), kernel=_Kernel(volume, drive, fs))

    assert answer == expected


@pytest.mark.parametrize(
    ("fs", "records"),
    [("NTFS", True), ("ReFS", True), ("FAT32", False), ("exFAT", False), (None, False)],
)
def test_only_ntfs_and_refs_engage_on_windows(tmp_path, fs, records) -> None:
    """AUD W3' on Windows: the allowlist is exactly NTFS and ReFS; an unknown type
    (None) or any other fails closed."""
    check = read_set._network_check(lambda path: fs, windows_volume.LOCAL_FILESYSTEMS)
    info = SimpleNamespace(st_dev=1)
    try:
        check(str(tmp_path / "SKILL.md"), info)
        engaged = True
    except ValueError as exc:
        assert "not on a local filesystem" in str(exc)
        engaged = False

    assert engaged is records


@pytest.mark.parametrize(
    ("attributes", "remote"),
    [
        (0x20, False),  # ARCHIVE
        (0x1000, True),  # OFFLINE
        (0x40000, True),  # RECALL_ON_OPEN
        (0x400000, True),  # RECALL_ON_DATA_ACCESS
        (0x80000, True),  # PINNED (OneDrive)
        (0x100000, True),  # UNPINNED (OneDrive)
    ],
)
def test_a_cloud_or_offline_file_is_remote_content(attributes, remote) -> None:
    """AUD W-C3: content and times of these come from another machine."""
    assert windows_volume.remote_content(SimpleNamespace(st_file_attributes=attributes)) is remote


_windows = pytest.mark.skipif(os.name != "nt", reason="the NTFS ChangeTime and DACLs need Windows")


@_windows
def test_an_in_place_overwrite_that_restores_mtime_misses_on_replay(tmp_path) -> None:
    """AUD W-C1: a same-size rewrite keeping the file ID with mtime restored moves only
    the NTFS ChangeTime; the replay key holds it, so the record no longer applies."""
    source = tmp_path / "SKILL.md"
    source.write_bytes(b"aaaa")
    before = os.stat(source)
    time.sleep(0.05)
    reads = read_set.start()
    try:
        source.read_bytes()
    finally:
        read_set.stop(reads)
    later = time.time_ns() + 10 * read_set.RACY_GRAIN_NS
    shot = read_set.snapshot(reads, later)
    assert read_set.unchanged(shot, later) == ""

    with open(source, "r+b") as handle:  # in place: the same file ID
        handle.write(b"bbbb")
    os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))

    assert os.stat(source).st_mtime_ns == before.st_mtime_ns
    assert read_set.unchanged(shot, later) == str(source)


@_windows
def test_an_in_place_overwrite_during_the_run_makes_no_snapshot(tmp_path) -> None:
    """AUD W-C1: the same overwrite between the read and the settle is refused there."""
    source = tmp_path / "SKILL.md"
    source.write_bytes(b"aaaa")
    before = os.stat(source)
    time.sleep(0.1)
    reads = read_set.start()
    try:
        source.read_bytes()
    finally:
        read_set.stop(reads)
    with open(source, "r+b") as handle:
        handle.write(b"bbbb")
    os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))

    with pytest.raises(ValueError, match=r"changed during the run"):
        read_set.snapshot(
            reads,
            time.time_ns(),
            (),
            frozenset(),  # Windows proves no listing device: the volume's tick applies
            reads.started_ns,
            fs_type=lambda path: "NTFS",
        )
    assert source.read_bytes() == b"bbbb"


@_windows
def test_a_file_written_just_before_the_run_settles_on_a_fixed_ntfs_volume(tmp_path) -> None:
    """Car D: an install that ends a moment before the re-pass starts (well inside the
    2 s grain of an unproven device) still records: a fixed NTFS/ReFS volume stamps
    times from this machine's clock at its tick."""
    source = tmp_path / "SKILL.md"
    source.write_bytes(b"aaaa")
    time.sleep(0.3)
    reads = read_set.start()
    try:
        source.read_bytes()
    finally:
        read_set.stop(reads)

    shot = read_set.snapshot(
        reads, time.time_ns(), (), frozenset(), reads.started_ns, fs_type=lambda path: "NTFS"
    )
    assert str(source) in shot["paths"]
    assert source.read_bytes() == b"aaaa"


@_windows
def test_a_write_through_a_handle_still_open_at_settle_is_refused(tmp_path) -> None:
    """AUD WL1: settle stats each path itself (never a listing's lazily updated
    directory-entry times), so a writer whose handle is still open is seen."""
    source = tmp_path / "SKILL.md"
    source.write_bytes(b"aaaa")
    time.sleep(0.3)
    with open(source, "r+b") as writer:  # opened before the run: no event in it
        reads = read_set.start()
        try:
            source.read_bytes()
            os.listdir(tmp_path)
        finally:
            read_set.stop(reads)
        writer.write(b"bbbb")
        writer.flush()

        with pytest.raises(ValueError, match=r"changed during the run \((mtime|ctime)"):
            read_set.snapshot(
                reads, time.time_ns(), (), frozenset(), reads.started_ns, lambda p: "NTFS"
            )
    assert source.read_bytes() == b"bbbb"


@_windows
def test_a_change_stamped_a_coarse_tick_before_the_precise_start_is_refused(tmp_path) -> None:
    """AUD WL2(c): NTFS stamps the coarse system time, up to a tick behind the precise
    clock the run starts from; the tick lag absorbs it."""
    source = tmp_path / "SKILL.md"
    source.write_bytes(b"aaaa")
    info = os.lstat(source)
    reads = read_set.start()
    read_set.stop(reads)
    stamped = max(info.st_mtime_ns, read_set._changed_ns(str(source), info))

    with pytest.raises(ValueError, match=r"changed during the run"):
        read_set._require_settled(
            reads, str(source), info, stamped + 15_000_000, frozenset(), False
        )
    read_set._require_settled(
        reads, str(source), info, stamped + 2 * read_set.TICK_LAG_NS, frozenset(), False
    )
    assert source.read_bytes() == b"aaaa"


@_windows
def test_a_same_size_twin_renamed_over_with_mtime_restored_misses_by_file_id(tmp_path) -> None:
    """Car D: read-time stat keys carry the NTFS file ID (st_ino), so a twin with the same
    size and mtime renamed over the source is a different file, and the record misses."""
    source = tmp_path / "SKILL.md"
    source.write_bytes(b"aaaa")
    before = os.stat(source)
    time.sleep(0.05)
    reads = read_set.start()
    try:
        source.read_bytes()
    finally:
        read_set.stop(reads)
    later = time.time_ns() + 10 * read_set.RACY_GRAIN_NS
    shot = read_set.snapshot(reads, later)
    assert shot["paths"][str(source)]["stat"][1] == before.st_ino != 0

    twin = tmp_path / "twin.md"
    twin.write_bytes(b"aaaa")
    os.utime(twin, ns=(before.st_atime_ns, before.st_mtime_ns))
    os.replace(twin, source)

    assert os.stat(source).st_ino != before.st_ino
    assert read_set.unchanged(shot, later) == str(source)


_NOOP = "No changes -- install state already up to date in 0.4s.\n"


@pytest.mark.parametrize(
    "warning",
    [
        "[!] a plugin skill was skipped\n",  # legacy conhost: colorama strips the styling
        "\x1b[33m[!] a plugin skill was skipped\x1b[0m\n",  # ANSI/VT console: SGR styled
        "\x1b[1;31m[x] could not integrate a plugin\x1b[0m\n",
        "\x1b]0;apm\x07[!] a plugin skill was skipped\n",  # any other escape: not understood
    ],
    ids=["legacy-conhost", "vt-styled", "vt-error", "osc-escape"],
)
def test_a_warned_run_never_records_on_any_windows_console(warning) -> None:
    """Car D / #6053 A2: a run that printed a warning or error is never recorded as a
    no-op, whether the console showed it styled (VT) or plain (legacy conhost)."""
    from apm_cli.install import local_repass_record

    refusal = local_repass_record._output_refusal(_NOOP + warning, "")
    stderr_refusal = local_repass_record._output_refusal(_NOOP, warning)

    assert refusal.startswith("a warning or error line")
    assert stderr_refusal.startswith("a warning or error line")
    assert local_repass_record._output_refusal(_NOOP, "") == ""
