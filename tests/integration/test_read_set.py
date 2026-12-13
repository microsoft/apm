"""The dynamic read set proves only what a run read, and refuses what it cannot key."""

from __future__ import annotations

import contextlib
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from apm_cli.install import listing_capability, local_repass_record, read_set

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


@pytest.mark.skipif(not os.path.isdir("/proc/self/cwd"), reason="needs /proc")
def test_a_read_through_proc_self_cwd_makes_no_snapshot(tmp_path, monkeypatch) -> None:
    (tmp_path / "keyed.md").write_text("x", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    reads = _captured(lambda: open("/proc/self/cwd/keyed.md", encoding="utf-8").close())

    assert (tmp_path / "keyed.md").read_text(encoding="utf-8") == "x"
    with pytest.raises(ValueError, match=r"read /proc/self/cwd/keyed\.md"):
        read_set.snapshot(reads, time.time_ns())


def _ipv6_probe() -> None:
    sock = socket.socket(socket.AF_INET6)
    sock.bind(("::1", 0))
    sock.close()


def _connect(family: int, address: tuple) -> None:
    sock = socket.socket(family)
    with contextlib.suppress(OSError):
        sock.connect(address)
    sock.close()


@pytest.mark.skipif(not socket.has_ipv6, reason="needs IPv6 loopback")
def test_only_the_exact_ipv6_capability_probe_is_a_replayable_socket(tmp_path) -> None:
    probe = _captured(_ipv6_probe)
    v6 = _captured(lambda: _connect(socket.AF_INET6, ("::1", 9)))
    v4 = _captured(lambda: _connect(socket.AF_INET, ("127.0.0.1", 9)))
    other_bind = _captured(lambda: socket.socket(socket.AF_INET).bind(("127.0.0.1", 0)))

    assert read_set.snapshot(probe, time.time_ns())["paths"] is not None
    for reads in (v6, v4, other_bind):
        with pytest.raises(ValueError, match=r"socket"):
            read_set.snapshot(reads, time.time_ns())


def test_a_retargeted_alias_misses(tmp_path) -> None:
    (tmp_path / "real1").mkdir()
    (tmp_path / "real2").mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to("real1")
    reads = _captured(lambda: os.path.realpath(alias / "x"))
    later = time.time_ns() + 10 * read_set.RACY_GRAIN_NS

    shot = read_set.snapshot(reads, later)
    assert read_set.unchanged(shot, later) == ""
    alias.unlink()
    alias.symlink_to("real2")

    assert os.readlink(alias) == "real2"
    assert shot["paths"][str(alias)] == {"kind": "link", "link_to": "real1"}
    assert read_set.unchanged(shot, later) == str(alias)


def test_a_two_hop_chain_with_its_inner_hop_retargeted_misses(tmp_path) -> None:
    (tmp_path / "real1").mkdir()
    (tmp_path / "real2").mkdir()
    (tmp_path / "inner").symlink_to("real1")
    (tmp_path / "outer").symlink_to("inner")
    reads = _captured(lambda: os.lstat(tmp_path / "outer"))
    later = time.time_ns() + 10 * read_set.RACY_GRAIN_NS

    shot = read_set.snapshot(reads, later)
    (tmp_path / "inner").unlink()
    (tmp_path / "inner").symlink_to("real2")

    assert (tmp_path / "outer").is_symlink()
    assert shot["paths"][str(tmp_path / "inner")]["link_to"] == "real1"
    assert read_set.unchanged(shot, later) == str(tmp_path / "inner")


def _record_world(tmp_path, monkeypatch):
    """An APM home and one plugin source in which every other record condition holds."""
    home = tmp_path / "apm-home"
    home.mkdir(mode=0o700)
    source = tmp_path / "plugin"
    source.mkdir()
    monkeypatch.setenv("APM_HOME", str(home))
    user = tmp_path / "user"
    (user / ".cache" / "apm").mkdir(parents=True)
    (user / ".cache" / "apm" / "last_version_check").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("HOME", str(user))
    return home, source


def _settle(source, reads) -> None:
    stdout = "[i] No changes -- install state already up to date in 0.4s.\n"
    argv = ["install", "-g", str(source)]
    local_repass_record._settle(argv, (dict(os.environ), b"p"), reads, time.time(), stdout, "", 0)


def test_an_empty_read_set_never_records(tmp_path, monkeypatch) -> None:
    home, source = _record_world(tmp_path, monkeypatch)

    _settle(source, read_set.ReadSet())

    # Every other record condition holds: only the declared-input check refuses it.
    assert list(home.glob("verdicts/repass-*.rec")) == []


def test_a_recording_run_that_opens_by_dir_fd_writes_no_record(tmp_path, monkeypatch) -> None:
    home, source = _record_world(tmp_path, monkeypatch)
    real, decoy = tmp_path / "real", tmp_path / "cwd"
    for directory, text in ((real, "read"), (decoy, "decoy")):
        directory.mkdir()
        (directory / "skill.md").write_text(text, encoding="utf-8")
    monkeypatch.chdir(decoy)  # the open event names "skill.md": cwd would key the decoy
    parent = os.open(real, os.O_RDONLY)

    def run(name: str, **kwargs) -> read_set.ReadSet:
        def action() -> None:
            os.path.exists(home / "apm.lock.yaml")
            os.lstat(source)
            os.close(os.open(name, os.O_RDONLY, **kwargs))

        return _captured(action)

    try:
        _settle(source, run("skill.md", dir_fd=parent))
        refused = list(home.glob("verdicts/repass-*.rec"))
        _settle(source, run(str(real / "skill.md")))
    finally:
        os.close(parent)

    assert refused == []
    assert len(list(home.glob("verdicts/repass-*.rec"))) == 1  # the same read, by path


def _listed(directory, *, devices=None, issued=None):
    """A snapshot of one listed directory, keyed by stat on its device by default."""
    reads = _captured(lambda: os.listdir(directory))
    device = os.lstat(directory).st_dev
    issued = time.time_ns() + 10 * read_set.RACY_GRAIN_NS if issued is None else issued
    devices = frozenset({device}) if devices is None else devices
    return read_set.snapshot(reads, issued, (), devices), issued


def test_a_listing_keyed_by_stat_misses_a_change_hidden_by_utime(tmp_path) -> None:
    keyed, outside = tmp_path / "keyed", tmp_path / "outside"
    keyed.mkdir()
    outside.mkdir()
    (keyed / "skill.md").write_text("a", encoding="utf-8")
    (outside / "skill.md").write_text("b", encoding="utf-8")
    shot, issued = _listed(keyed)
    before = os.lstat(keyed)
    os.replace(outside / "skill.md", keyed / "skill.md")  # same names, same size
    os.utime(keyed, ns=(before.st_atime_ns, before.st_mtime_ns))  # mtime restored

    assert "entries" not in shot["paths"][str(keyed)]
    assert os.lstat(keyed).st_mtime_ns == before.st_mtime_ns
    assert os.lstat(keyed).st_size == before.st_size
    assert read_set.unchanged(shot, issued) == str(keyed)  # only ctime moved


def test_a_listing_keyed_by_stat_misses_a_rename_over_an_entry(tmp_path) -> None:
    keyed, outside = tmp_path / "keyed", tmp_path / "outside"
    keyed.mkdir()
    outside.mkdir()
    (keyed / "skill.md").write_text("a", encoding="utf-8")
    (outside / "skill.md").write_text("b", encoding="utf-8")
    shot, issued = _listed(keyed)
    os.replace(outside / "skill.md", keyed / "skill.md")

    assert sorted(os.listdir(keyed)) == ["skill.md"]  # the same names
    assert read_set.unchanged(shot, issued) == str(keyed)


def test_a_racy_directory_keeps_its_names_and_misses_an_add(tmp_path) -> None:
    keyed = tmp_path / "keyed"
    keyed.mkdir()
    shot, issued = _listed(keyed, issued=time.time_ns())
    (keyed / "late.md").write_text("x", encoding="utf-8")

    assert (keyed / "late.md").is_file()
    assert shot["paths"][str(keyed)]["entries"] == ""
    assert read_set.unchanged(shot, issued) == str(keyed)


def test_a_device_without_the_proven_capability_keeps_name_lists(tmp_path) -> None:
    keyed = tmp_path / "keyed"
    keyed.mkdir()
    (keyed / "a.md").write_text("x", encoding="utf-8")

    shot, _issued = _listed(keyed, devices=frozenset())

    assert (keyed / "a.md").is_file()
    assert shot["paths"][str(keyed)]["entries"] == "fa.md"


def test_the_capability_probe_fails_closed(tmp_path, monkeypatch) -> None:
    proven = listing_capability.probe_device(tmp_path / "ok")
    foreign = listing_capability.probe_device(tmp_path / "nfs", filesystems=frozenset())
    monkeypatch.setattr(Path, "write_bytes", lambda *_a: (_ for _ in ()).throw(OSError("boom")))
    broken = listing_capability.probe_device(tmp_path / "broken")

    assert (tmp_path / "ok").is_dir()
    assert proven == os.lstat(tmp_path / "ok").st_dev
    assert foreign is None
    assert broken is None
