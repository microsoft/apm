"""The dynamic read set proves only what a run read, and refuses what it cannot key."""

from __future__ import annotations

import os
import subprocess
import sys
import time

import pytest

from apm_cli.install import local_repass_record, read_set

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-PERF-count-budgets"),
    pytest.mark.skipif(os.name != "posix", reason="the read set is POSIX only"),
]


def _captured(action):
    reads = read_set.start()
    try:
        action()
    finally:
        read_set.stop(reads)
    return reads


def test_a_run_that_spawns_a_process_makes_no_snapshot(tmp_path) -> None:
    reads = _captured(lambda: subprocess.run([sys.executable, "-c", "pass"], check=True))

    with pytest.raises(ValueError, match=r"subprocess\.Popen"):
        read_set.snapshot(reads, time.time_ns())


def test_absent_probes_and_listings_are_keyed(tmp_path) -> None:
    (tmp_path / "a.md").write_text("x", encoding="utf-8")
    reads = _captured(
        lambda: (
            os.path.exists(tmp_path / "missing"),
            os.listdir(tmp_path),
            (tmp_path / "a.md").read_text(),
        )
    )
    shot = read_set.snapshot(reads, time.time_ns())
    issued = max(os.lstat(tmp_path / "a.md").st_mtime_ns, 0) + read_set.RACY_GRAIN_NS + 1

    assert shot["paths"][str(tmp_path / "missing")] == {"kind": "absent"}
    assert read_set.unchanged(shot, issued) == ""
    (tmp_path / "missing").write_text("now here", encoding="utf-8")
    assert read_set.unchanged(shot, issued) == str(tmp_path)


def test_a_no_op_mkdir_and_remove_are_probes_not_writes(tmp_path) -> None:
    reads = _captured(
        lambda: (os.makedirs(tmp_path, exist_ok=True), os.path.exists(tmp_path / "x") or None)
    )
    with pytest.raises(FileNotFoundError):
        _captured(lambda: os.remove(tmp_path / "absent"))

    assert str(tmp_path) in read_set.snapshot(reads, time.time_ns())["paths"]
    assert (tmp_path).is_dir()


def test_a_real_write_outside_the_journals_makes_no_snapshot(tmp_path) -> None:
    reads = _captured(lambda: (tmp_path / "new.md").write_text("x", encoding="utf-8"))

    assert (tmp_path / "new.md").is_file()
    with pytest.raises(ValueError, match=r"(wrote|open)"):
        read_set.snapshot(reads, time.time_ns())


def test_windows_takes_the_full_path(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(os, "name", "nt")

    assert local_repass_record.parse(["install", "-g", str(tmp_path)]) is None
    assert local_repass_record.replay(["install", "-g", str(tmp_path)]) is False
    assert read_set.start() is None


def test_a_settled_file_is_keyed_by_stat_and_a_racy_one_by_bytes(tmp_path) -> None:
    path = tmp_path / "skill.md"
    path.write_text("a", encoding="utf-8")
    reads = _captured(path.read_text)
    later = time.time_ns() + 10 * read_set.RACY_GRAIN_NS  # issued well after the write

    settled = read_set.snapshot(reads, later)
    racy = read_set.snapshot(reads, time.time_ns())

    assert "sha256" not in settled["paths"][str(path)]
    assert "sha256" in racy["paths"][str(path)]
    path.write_text("a", encoding="utf-8")  # same bytes, but its stat moved
    assert read_set.unchanged(settled, later) == str(path)
    assert read_set.unchanged(racy, time.time_ns()) == ""


def test_only_the_named_status_files_are_excluded_from_the_read_set() -> None:
    assert {
        "/proc/self/status": "umask",
        "/proc/thread-self/status": "umask",
        f"/proc/{os.getpid()}/status": "umask",
    } == read_set.PROCESS_FILES


@pytest.mark.skipif(not os.path.isdir("/proc/self/cwd"), reason="needs /proc")
def test_a_read_through_proc_self_cwd_makes_no_snapshot(tmp_path, monkeypatch) -> None:
    (tmp_path / "keyed.md").write_text("x", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    reads = _captured(lambda: open("/proc/self/cwd/keyed.md", encoding="utf-8").close())

    assert (tmp_path / "keyed.md").read_text(encoding="utf-8") == "x"
    with pytest.raises(ValueError, match=r"read /proc/self/cwd/keyed\.md"):
        read_set.snapshot(reads, time.time_ns())
