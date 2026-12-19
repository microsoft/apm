"""The dynamic read set proves only what a run read, and refuses what it cannot key."""

from __future__ import annotations

import contextlib
import os
import socket
import stat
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
    info = os.lstat(path)
    changed = max(info.st_mtime_ns, info.st_ctime_ns)
    # Issued explicitly, never from the clock: the host's timestamp grain decides nothing.
    later = changed + 10 * read_set.RACY_GRAIN_NS  # issued well after the write
    racy_issue = changed + read_set.TICK_LAG_NS  # issued inside the grain

    settled = read_set.snapshot(reads, later)
    racy = read_set.snapshot(reads, racy_issue)

    assert "sha256" not in settled["paths"][str(path)]
    assert "sha256" in racy["paths"][str(path)]
    # Same bytes, but its stat moved: set a distinct mtime rather than rewrite the
    # file, which inside one coarse timestamp tick would leave the stat unchanged.
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + read_set.RACY_GRAIN_NS))
    assert read_set.unchanged(settled, later) == str(path)
    assert read_set.unchanged(racy, racy_issue) == ""


def test_a_racy_file_edited_to_other_bytes_misses(tmp_path) -> None:
    """The other half of the racy rule: a racy file is re-digested on replay, so the
    same bytes still hold (above) and different bytes, even at the same size and
    in the same grain, never do."""
    path = tmp_path / "apm.lock.yaml"
    path.write_text("a", encoding="utf-8")
    reads = _captured(path.read_text)
    racy = read_set.snapshot(reads, time.time_ns())
    assert "sha256" in racy["paths"][str(path)]

    path.write_text("b", encoding="utf-8")

    assert read_set.unchanged(racy, time.time_ns()) == str(path)
    assert path.read_text(encoding="utf-8") == "b"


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
    row = shot["paths"][str(alias)]
    assert (row["kind"], row["link_to"]) == ("link", "real1")
    assert read_set.unchanged(shot, later) == str(alias)


class _Owned:
    """An lstat result with another owner: what an lchown of the entry leaves."""

    def __init__(self, info: os.stat_result, uid: int) -> None:
        self._info, self.st_uid = info, uid

    def __getattr__(self, name: str):
        return getattr(self._info, name)


def test_a_probed_link_whose_owner_changed_misses(tmp_path, monkeypatch) -> None:
    """#6088 (yi): a probed ~/.config link keyed by its target text alone stayed a hit
    after an lchown, though the user-link policy judges its owner; its uid is keyed."""
    (tmp_path / "dotfiles").mkdir()
    config = tmp_path / ".config"
    config.symlink_to(tmp_path / "dotfiles", target_is_directory=True)
    reads = _captured(lambda: os.lstat(config))
    later = time.time_ns() + 10 * read_set.RACY_GRAIN_NS
    shot = read_set.snapshot(reads, later)
    assert read_set.unchanged(shot, later) == ""
    real_lstat = os.lstat

    def lchowned(path, *args, **kwargs):
        info = real_lstat(path, *args, **kwargs)
        return _Owned(info, info.st_uid + 1) if os.fspath(path) == str(config) else info

    monkeypatch.setattr(os, "lstat", lchowned)

    assert config.is_symlink()
    assert shot["paths"][str(config)]["link_to"] == str(tmp_path / "dotfiles")
    assert read_set.unchanged(shot, later) == str(config)


def test_a_probed_directory_recreated_at_the_same_path_misses(tmp_path) -> None:
    """#6088 (yw): a probe-only directory is keyed by kind and mode and now its device
    and inode too, so a recreated HOME at the same path misses; its times stay out."""
    home = tmp_path / "home"
    (home / "child").mkdir(parents=True)
    reads = _captured(lambda: os.lstat(home))
    later = time.time_ns() + 10 * read_set.RACY_GRAIN_NS
    shot = read_set.snapshot(reads, later)
    (home / "new-entry").mkdir()  # churn inside HOME: its times move, not its identity
    assert read_set.unchanged(shot, later) == ""

    home.rename(tmp_path / "old-home")
    home.mkdir(mode=stat.S_IMODE(os.lstat(tmp_path / "old-home").st_mode))
    (tmp_path / "old-home" / "child").rename(home / "child")

    assert (home / "child").is_dir()
    assert read_set.unchanged(shot, later) == str(home)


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
    inner = shot["paths"][str(tmp_path / "inner")]
    assert inner["link_to"] == "real1"
    assert read_set._differs(str(tmp_path / "inner"), inner, later)
    assert read_set.unchanged(shot, later) in {str(tmp_path / "outer"), str(tmp_path / "inner")}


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
    # Past the record's 2 s grain: no fixture "changed during the run", so only the
    # dir_fd open can refuse the record.
    time.sleep(read_set.RACY_GRAIN_NS / 1e9 + 0.1)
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


def _past_one_tick(path) -> None:
    """Poll until the filesystem clock has ticked past *path*'s last change.

    A directory changed in the same coarse timestamp tick as its snapshot keeps its
    mtime and ctime, so a stat-keyed listing could not see the change on such a host.
    Waiting for the clock (never a fixed sleep) makes the change move the stat.
    """
    info = os.lstat(path)
    seen = max(info.st_mtime_ns, info.st_ctime_ns)
    probe = Path(path).parent / f".tick-{Path(path).name}"
    deadline = time.time_ns() + 10 * (read_set.RACY_GRAIN_NS + read_set.TICK_LAG_NS)
    try:
        while True:
            probe.write_bytes(b"")
            if os.lstat(probe).st_ctime_ns > seen:
                return
            now = time.time_ns()
            if now > deadline:
                pytest.fail(
                    f"the filesystem clock never passed {path}: seen {seen} ns, now {now} ns "
                    "(clock skew, a future timestamp, or ctime that does not move)"
                )
            time.sleep(read_set.TICK_LAG_NS / 1e10)
    finally:
        probe.unlink(missing_ok=True)


def test_a_listing_keyed_by_stat_misses_a_change_hidden_by_utime(tmp_path) -> None:
    keyed, outside = tmp_path / "keyed", tmp_path / "outside"
    keyed.mkdir()
    outside.mkdir()
    (keyed / "skill.md").write_text("a", encoding="utf-8")
    (outside / "skill.md").write_text("b", encoding="utf-8")
    shot, issued = _listed(keyed)
    before = os.lstat(keyed)
    _past_one_tick(keyed)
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
    _past_one_tick(keyed)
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
    # Deterministic at the filesystem boundary: tmp_path's own type is allowed here
    # (overlayfs in a container is not in LISTING_FILESYSTEMS, and must not be).
    here = frozenset({listing_capability.fs_type(str(tmp_path))})
    proven = listing_capability.probe_device(tmp_path / "ok", filesystems=here)
    foreign = listing_capability.probe_device(tmp_path / "nfs", filesystems=frozenset())
    overlay = listing_capability.probe_device(
        tmp_path / "overlay", filesystems=listing_capability.LISTING_FILESYSTEMS - here
    )
    (tmp_path / "broken").mkdir()
    monkeypatch.setattr(os, "open", lambda *_a, **_k: (_ for _ in ()).throw(OSError("boom")))
    broken = listing_capability.probe_device(tmp_path / "broken")
    monkeypatch.undo()

    assert (tmp_path / "ok").is_dir()
    assert proven == os.lstat(tmp_path / "ok").st_dev
    assert foreign is None
    assert overlay is None  # a type outside the list never keys listings by stat
    assert "overlay" not in listing_capability.LISTING_FILESYSTEMS
    assert broken is None


# -- #6053 review folds: TOCTOU, followed links, copy events


def _settled(*paths) -> None:
    """Let *paths* settle past the clock lag the during-run rule allows (one tick)."""
    time.sleep(2 * read_set.TICK_LAG_NS / 1e9)


def test_a_file_changed_after_its_read_but_before_the_snapshot_makes_no_snapshot(
    tmp_path,
) -> None:
    """#6053 (a): an edit between the engine's read and the settle is never recorded
    with the no-op result the run proved for the old bytes."""
    source = tmp_path / "SKILL.md"
    source.write_text("old", encoding="utf-8")
    _settled(source)
    reads = _captured(source.read_text)
    source.write_text("new", encoding="utf-8")  # after the read, before _settle

    with pytest.raises(ValueError, match=r"changed during the run"):
        read_set.snapshot(reads, time.time_ns(), (), _fine_device(tmp_path), reads.started_ns)


def test_a_path_created_after_an_absent_probe_makes_no_snapshot(tmp_path) -> None:
    """#6053 (a): an absent probe that a concurrent writer fills before the settle."""
    _settled()
    reads = _captured(lambda: os.path.exists(tmp_path / "later"))
    (tmp_path / "later").write_text("now here", encoding="utf-8")

    with pytest.raises(ValueError, match=r"changed during the run"):
        read_set.snapshot(reads, time.time_ns(), (), _fine_device(tmp_path), reads.started_ns)


def test_a_file_settled_before_the_run_still_records(tmp_path) -> None:
    source = tmp_path / "SKILL.md"
    source.write_text("old", encoding="utf-8")
    _settled(source)
    reads = _captured(source.read_text)

    shot = read_set.snapshot(reads, time.time_ns(), (), _fine_device(tmp_path), reads.started_ns)
    assert shot["paths"][str(source)]["kind"] == "file"


def _fine_device(path) -> frozenset[int]:
    return frozenset({os.lstat(path).st_dev})


def test_a_dangling_link_that_becomes_valid_misses(tmp_path) -> None:
    """#6053 (b) regression trap: os.stat follows; a target root linked to a missing
    directory that later exists changes target selection. The chain's last hop is
    keyed (absent), so the record no longer holds."""
    root = tmp_path / "target-root"
    root.symlink_to(tmp_path / "later" / "config")
    _settled()
    reads = _captured(lambda: os.path.isdir(root))
    later = time.time_ns() + 10 * read_set.RACY_GRAIN_NS
    shot = read_set.snapshot(reads, later)
    assert read_set.unchanged(shot, later) == ""

    (tmp_path / "later" / "config").mkdir(parents=True)

    assert root.is_dir()
    assert read_set.unchanged(shot, later) != ""


def test_a_copy_reads_its_source_and_writes_only_its_destination(tmp_path) -> None:
    """#6053 (d): shutil.copyfile from outside the scratch into it, then cleaned up,
    is a read of the source, not a write."""
    import shutil

    scratch = tmp_path / "scratch"
    scratch.mkdir()
    source = tmp_path / "plugin.json"
    source.write_text("{}", encoding="utf-8")
    _settled()

    def copy_and_clean() -> None:
        shutil.copyfile(source, scratch / "plugin.json")
        (scratch / "plugin.json").unlink()

    reads = read_set.start((), (str(scratch),))
    try:
        copy_and_clean()
    finally:
        read_set.stop(reads)
    shot = read_set.snapshot(reads, time.time_ns() + 10 * read_set.RACY_GRAIN_NS)

    assert shot["paths"][str(source)]["kind"] == "file"
    assert not (scratch / "plugin.json").exists()


def test_a_directory_moved_in_after_an_absent_probe_makes_no_snapshot(tmp_path) -> None:
    """AUD W1: a path the engine probed absent that exists at the settle was created
    during the run. A directory moved in keeps its old times (no birth time to
    catch), so only the noted absence refuses it, on every platform."""
    staged = tmp_path / "staged"
    staged.mkdir()
    _settled()
    reads = _captured(lambda: os.path.isdir(tmp_path / "later"))
    staged.rename(tmp_path / "later")

    assert (tmp_path / "later").is_dir()
    with pytest.raises(ValueError, match=r"later changed during the run"):
        read_set.snapshot(reads, time.time_ns(), (), _fine_device(tmp_path), reads.started_ns)


def test_a_listed_directory_holding_the_runs_scratch_never_hides_a_concurrent_add(
    tmp_path,
) -> None:
    """AUD W2: the run lists a directory and writes its own scratch there; a source
    added beside it concurrently would land in the post-change listing, so the
    directory makes no snapshot."""
    home = tmp_path / "home"
    home.mkdir()
    scratch = home / "install-snapshots"
    _settled()

    def run() -> None:
        os.listdir(home)
        scratch.mkdir()
        scratch.rmdir()

    reads = read_set.start((), (str(scratch),))
    try:
        run()
    finally:
        read_set.stop(reads)
    (home / "new-skill.md").write_text("x", encoding="utf-8")  # a concurrent writer

    assert not scratch.exists()
    with pytest.raises(ValueError, match=r"home changed during the run"):
        read_set.snapshot(reads, time.time_ns(), (), _fine_device(tmp_path), reads.started_ns)


@pytest.mark.parametrize(
    ("fs", "records"),
    [
        ("nfs", False),
        ("cifs", False),
        ("virtiofs", False),
        (None, False),
        ("ext4", True),
        ("apfs", True),
    ],
    ids=["nfs", "cifs", "virtiofs", "unknown-None", "ext4", "apfs"],
)
def test_a_read_on_a_non_local_filesystem_is_never_recorded(tmp_path, fs, records) -> None:
    """AUD W3/W3': file times are trusted only on a local filesystem of a closed
    allowlist; a run that read on a network, VM or FUSE share, or on a filesystem of
    unknown type, never records."""
    source = tmp_path / "SKILL.md"
    source.write_text("x", encoding="utf-8")
    _settled()
    reads = _captured(source.read_text)
    shot = None
    try:
        shot = read_set.snapshot(
            reads,
            time.time_ns(),
            (),
            _fine_device(tmp_path),
            reads.started_ns,
            fs_type=lambda path: fs,
        )
    except ValueError as exc:
        assert "not on a local filesystem" in str(exc)

    assert source.read_text(encoding="utf-8") == "x"
    assert (shot is not None) is records


# -- #6053 H1-H3 (review on #6078): deletions after a read, temp-dir inputs, probe APIs


def test_an_opened_input_deleted_before_the_settle_makes_no_snapshot(tmp_path) -> None:
    """H1: a source the engine read and a concurrent writer then deleted is never
    keyed as an absence the run did not see."""
    source = tmp_path / "SKILL.md"
    source.write_text("old", encoding="utf-8")
    _settled(source)
    reads = _captured(source.read_text)
    source.unlink()  # after the read, before _settle

    with pytest.raises(ValueError, match=r"changed during the run \(deleted\)"):
        read_set.snapshot(reads, time.time_ns(), (), _fine_device(tmp_path), reads.started_ns)
    assert not source.exists()


def test_a_listed_directory_deleted_before_the_settle_makes_no_snapshot(tmp_path) -> None:
    listed = tmp_path / "skills"
    listed.mkdir()
    _settled(listed)
    reads = _captured(lambda: os.listdir(listed))
    listed.rmdir()

    with pytest.raises(ValueError, match=r"changed during the run \(deleted\)"):
        read_set.snapshot(reads, time.time_ns(), (), _fine_device(tmp_path), reads.started_ns)
    assert not listed.exists()


def _open_missing(path: Path) -> None:
    with contextlib.suppress(FileNotFoundError, NotADirectoryError):
        path.read_text(encoding="utf-8")
    with contextlib.suppress(FileNotFoundError, NotADirectoryError):
        os.close(os.open(path, os.O_RDONLY))
    with contextlib.suppress(FileNotFoundError, NotADirectoryError):
        os.listdir(path)
    with contextlib.suppress(FileNotFoundError, NotADirectoryError):
        os.scandir(path).close()


def test_an_input_that_was_never_there_stays_a_keyed_absence(tmp_path) -> None:
    """H1: an open or listing that itself failed for absence (ENOENT, ENOTDIR) is a
    keyed absence, not a deletion."""
    (tmp_path / "file").write_text("x", encoding="utf-8")
    missing, under_file = tmp_path / "missing", tmp_path / "file" / "child"
    _settled()
    reads = _captured(lambda: (_open_missing(missing), _open_missing(under_file)))

    shot = read_set.snapshot(reads, time.time_ns(), (), _fine_device(tmp_path), reads.started_ns)

    assert shot["paths"][str(missing)] == {"kind": "absent"}
    assert shot["paths"][str(under_file)] == {"kind": "absent"}
    assert not missing.exists()


def test_a_source_under_the_temp_dir_edited_after_the_read_makes_no_snapshot(tmp_path) -> None:
    """H2: the system temp dir is where the run makes its own scratch, never a
    transient root: a local package there is judged like any other input."""
    import shutil
    import tempfile

    package = Path(tempfile.mkdtemp(prefix="apm-pkg-"))  # made before the run
    try:
        source = package / "SKILL.md"
        source.write_text("old", encoding="utf-8")
        _settled(source)
        reads = read_set.start(scratch=(tempfile.gettempdir(),))
        try:
            source.read_text(encoding="utf-8")
        finally:
            read_set.stop(reads)
        source.write_text("new", encoding="utf-8")

        with pytest.raises(ValueError, match=r"changed during the run"):
            read_set.snapshot(reads, time.time_ns(), (), _fine_device(package), reads.started_ns)
        assert source.read_text(encoding="utf-8") == "new"
    finally:
        shutil.rmtree(package)


def test_the_runs_own_temp_scratch_still_records(tmp_path) -> None:
    """H2: a directory or file the run itself creates in the temp dir, and removes,
    is its own scratch: the no-op still records."""
    import shutil
    import tempfile

    made: list[Path] = []

    def run() -> None:
        scratch = Path(tempfile.mkdtemp(prefix="apm-"))
        made.append(scratch)
        (scratch / "work.txt").write_text("x", encoding="utf-8")
        (scratch / "work.txt").read_text(encoding="utf-8")
        shutil.rmtree(scratch)
        handle, name = tempfile.mkstemp(prefix="apm-")
        made.append(Path(name))
        os.close(handle)
        os.unlink(name)

    _settled()
    reads = read_set.start(scratch=(tempfile.gettempdir(),))
    try:
        run()
    finally:
        read_set.stop(reads)

    shot = read_set.snapshot(reads, time.time_ns(), (), _fine_device(tmp_path), reads.started_ns)
    assert isinstance(shot["paths"], dict)
    assert not reads.doubts
    assert len(made) == 2
    assert not any(path.exists() for path in made)


_PROBES = {
    # Looked up at call time: the read set wraps the os functions when it starts.
    "os.path.exists": lambda p: os.path.exists(p),
    "os.path.isdir": lambda p: os.path.isdir(p),
    "os.path.isfile": lambda p: os.path.isfile(p),
    "os.path.lexists": lambda p: os.path.lexists(p),
    "os.stat": lambda p: os.stat(p),
    "os.lstat": lambda p: os.lstat(p),
    "os.scandir": lambda p: os.scandir(p).close(),
    "os.access": lambda p: os.access(p, os.F_OK),
    "Path.exists": lambda p: Path(p).exists(),
    "Path.is_dir": lambda p: Path(p).is_dir(),
    "open": lambda p: _open_missing(Path(p)),
}


def _probe(name: str, path: Path) -> None:
    with contextlib.suppress(OSError):
        _PROBES[name](path)


@pytest.mark.parametrize("probe", sorted(_PROBES))
@pytest.mark.parametrize("enotdir", [False, True], ids=["enoent", "enotdir"])
def test_every_probe_api_notes_an_absence_a_concurrent_writer_fills(
    tmp_path, probe, enotdir
) -> None:
    """H3 (Linux has no st_birthtime): every probe the engine uses notes an absence,
    for ENOENT and ENOTDIR alike, so a path created after it makes no record."""
    parent = tmp_path / "parent"
    if enotdir:
        parent.write_text("a file, not yet a directory", encoding="utf-8")
    target = parent / "later"
    _settled()
    reads = _captured(lambda: _probe(probe, target))
    if enotdir:
        parent.unlink()
    parent.mkdir(exist_ok=True)
    target.mkdir()  # a concurrent writer, after the probe, before _settle
    old = time.time() - 3600
    os.utime(target, (old, old))  # macOS: pulls st_birthtime back too, as Linux has none
    assert getattr(os.lstat(target), "st_birthtime", old) <= old + 1

    with pytest.raises(ValueError, match=r"changed during the run"):
        read_set.snapshot(reads, time.time_ns(), (), _fine_device(tmp_path), reads.started_ns)
    assert target.is_dir()


# -- #5838 record v3 (Train 3 car 1): record-validity hardening, T-a and T-b


def _outside(action) -> None:
    """Run *action* as a concurrent writer would: not this run's own I/O."""
    saved = list(read_set._ACTIVE)
    read_set._ACTIVE.clear()
    read_set._bind(None)
    try:
        action()
    finally:
        read_set._ACTIVE.extend(saved)
        read_set._bind(saved[-1] if saved else None)


def test_the_listing_probe_never_writes_through_a_planted_link(tmp_path) -> None:
    """Ta-2, cell (1): the probe entry is created new (O_EXCL, O_NOFOLLOW): a link
    already at its name is left alone, its target is untouched, and nothing is proven."""
    scratch = tmp_path / "probe"
    scratch.mkdir()
    sentinel = tmp_path / "sentinel.txt"
    sentinel.write_bytes(b"keep")
    (scratch / f".listing-probe-{os.getpid()}").symlink_to(sentinel)
    here = frozenset({listing_capability.fs_type(str(tmp_path))})

    device = listing_capability.probe_device(scratch, filesystems=here)

    assert device is None
    assert sentinel.read_bytes() == b"keep"


def test_a_path_probed_present_and_deleted_before_the_settle_makes_no_snapshot(tmp_path) -> None:
    """Tb-2, cell (3): a probe found the path present; it is gone at the settle."""
    optional = tmp_path / "optional.md"
    optional.write_text("x", encoding="utf-8")
    _settled(optional)
    reads = _captured(lambda: os.path.exists(optional))
    optional.unlink()  # after the probe, before _settle

    with pytest.raises(ValueError, match=r"changed during the run \(deleted\)"):
        read_set.snapshot(reads, time.time_ns(), (), _fine_device(tmp_path), reads.started_ns)
    assert not optional.exists()


def test_a_path_probed_absent_then_read_and_deleted_within_the_run_makes_no_snapshot(
    tmp_path,
) -> None:
    """Tb-2, cell (4) (AUD N1): absent at the first probe, created by a concurrent
    writer, read by the run, then deleted again before the settle."""
    later = tmp_path / "later.md"
    _settled()

    def run() -> None:
        os.path.exists(later)
        _outside(lambda: later.write_text("now here", encoding="utf-8"))
        later.read_text(encoding="utf-8")
        _outside(later.unlink)

    reads = _captured(run)

    with pytest.raises(ValueError, match=r"changed during the run \(deleted\)"):
        read_set.snapshot(reads, time.time_ns(), (), _fine_device(tmp_path), reads.started_ns)
    assert not later.exists()


def test_an_optional_path_that_never_existed_records_and_hits(tmp_path) -> None:
    """Cell (5), control: only a probe that found the path counts; one that never did
    stays a keyed absence, so the record is made and the next run hits."""
    optional = tmp_path / "never.md"
    _settled()
    reads = _captured(lambda: (os.path.exists(optional), os.path.isfile(optional)))
    issued = time.time_ns()

    shot = read_set.snapshot(reads, issued, (), _fine_device(tmp_path), reads.started_ns)

    assert shot["paths"][str(optional)] == {"kind": "absent"}
    assert read_set.unchanged(shot, issued) == ""
    assert not optional.exists()


# -- C1: a followed link's target that changes during the run (#5838 record v3)


_FOLLOWING = {
    "os.stat": lambda p: os.stat(p),
    "os.path.exists": lambda p: os.path.exists(p),
    "os.path.isfile": lambda p: os.path.isfile(p),
    "Path.exists": lambda p: Path(p).exists(),
    "os.access": lambda p: os.access(p, os.F_OK),
}


@pytest.mark.parametrize("probe", sorted(_FOLLOWING))
def test_a_followed_link_whose_target_is_deleted_before_the_settle_makes_no_snapshot(
    tmp_path, probe
) -> None:
    target = tmp_path / "real.md"
    target.write_text("x", encoding="utf-8")
    link = tmp_path / "alias.md"
    link.symlink_to(target)
    _settled(target)
    reads = _captured(lambda: _FOLLOWING[probe](link))
    target.unlink()

    with pytest.raises(ValueError, match=r"changed during the run \(deleted\)"):
        read_set.snapshot(reads, time.time_ns(), (), _fine_device(tmp_path), reads.started_ns)
    assert link.is_symlink() and not target.exists()


def test_a_followed_link_whose_target_changes_kind_makes_no_snapshot(tmp_path) -> None:
    """C1 (AUD): the target must still be there with the type the probe saw."""
    target = tmp_path / "real"
    target.write_text("x", encoding="utf-8")
    link = tmp_path / "alias"
    link.symlink_to(target)
    _settled(target)
    reads = _captured(lambda: os.stat(link))
    target.unlink()
    target.mkdir()
    old = time.time() - 3600
    os.utime(target, (old, old))  # only the kind tells the change

    with pytest.raises(ValueError, match=r"changed during the run \(kind\)"):
        read_set.snapshot(reads, time.time_ns(), (), _fine_device(tmp_path), reads.started_ns)
    assert target.is_dir()


@pytest.mark.parametrize("probe", ["lstat", "readlink"])
def test_a_link_only_probe_of_a_link_whose_target_is_gone_still_records(tmp_path, probe) -> None:
    """C1 control: lstat and readlink never follow, so an absent target is a keyed absence."""
    target = tmp_path / "real.md"
    target.write_text("x", encoding="utf-8")
    link = tmp_path / "alias.md"
    link.symlink_to(target)
    _settled(target)
    reads = _captured(lambda: getattr(os, probe)(link))
    target.unlink()
    issued = time.time_ns()

    shot = read_set.snapshot(reads, issued, (), _fine_device(tmp_path), reads.started_ns)

    assert shot["paths"][str(target)] == {"kind": "absent"}
    assert link.is_symlink()


def _cellar(root: Path) -> Path:
    """A Homebrew-style tree: bin/tool -> ../Cellar/tool/1/bin/tool."""
    real = root / "Cellar" / "tool" / "1" / "bin" / "tool"
    real.parent.mkdir(parents=True)
    real.write_text("#!/bin/sh\n", encoding="utf-8")
    (root / "bin").mkdir()
    (root / "bin" / "tool").symlink_to(Path("..") / "Cellar" / "tool" / "1" / "bin" / "tool")
    return real


def test_a_homebrew_style_dotdot_link_in_a_physical_directory_records_and_hits(tmp_path) -> None:
    """C1 narrowing control: '..' out of a parent whose spelling is its real location
    resolves lexically exactly as the kernel does, so it keeps the replay."""
    root = Path(os.path.realpath(tmp_path)) / "brew"
    root.mkdir()
    real = _cellar(root)
    _settled(real)
    reads = _captured(lambda: os.path.exists(root / "bin" / "tool"))
    issued = time.time_ns() + 10 * read_set.RACY_GRAIN_NS

    shot = read_set.snapshot(reads, issued, (), _fine_device(root), reads.started_ns)

    assert shot["paths"][str(real)]["kind"] == "file"
    assert read_set.unchanged(shot, issued) == ""
    assert real.is_file()


def test_a_dotdot_link_inside_a_linked_directory_makes_no_snapshot(tmp_path) -> None:
    """C1: a link in a directory reached through a link: its '..' climbs from the
    directory's real location, not from the spelling the chain would key."""
    base = Path(os.path.realpath(tmp_path))
    real_bin = base / "real" / "bin"
    real_bin.mkdir(parents=True)
    cellar = base / "real" / "Cellar" / "tool"
    cellar.parent.mkdir(parents=True)
    cellar.write_text("#!/bin/sh\n", encoding="utf-8")
    (real_bin / "tool").symlink_to(Path("..") / "Cellar" / "tool")
    (base / "brew").mkdir()
    (base / "brew" / "bin").symlink_to(real_bin)
    _settled(cellar)
    reads = _captured(lambda: os.path.exists(base / "brew" / "bin" / "tool"))

    with pytest.raises(ValueError, match=r"climbs with '\.\.' through a link"):
        read_set.snapshot(reads, time.time_ns(), (), _fine_device(base), reads.started_ns)
    assert cellar.is_file()


def test_a_dotdot_after_a_link_inside_the_target_makes_no_snapshot(tmp_path) -> None:
    """C1 (AUD H-A): L -> jump/../T with jump a link: the kernel reads E/T, the lexical
    spelling names a decoy D/T; the file the run saw is deleted before the settle."""
    base = Path(os.path.realpath(tmp_path))
    d, e = base / "D", base / "E" / "deep"
    d.mkdir()
    e.mkdir(parents=True)
    (d / "jump").symlink_to(e)
    seen = base / "E" / "T"
    seen.write_text("real", encoding="utf-8")
    (d / "T").write_text("decoy", encoding="utf-8")
    (d / "L").symlink_to("jump/../T")
    _settled(seen)
    reads = _captured(lambda: os.path.isfile(d / "L"))
    seen.unlink()

    with pytest.raises(ValueError, match=r"climbs with '\.\.' through a link"):
        read_set.snapshot(reads, time.time_ns(), (), _fine_device(base), reads.started_ns)
    assert (d / "T").read_text(encoding="utf-8") == "decoy"


def test_a_followed_file_that_becomes_a_directory_makes_no_snapshot(tmp_path) -> None:
    """C1 (AUD H-B): a followed probe of a plain path keeps the type it saw; with the
    birth time hidden (as on Linux), only the kind tells the change."""
    probed = tmp_path / "plugin.json"
    probed.write_text("{}", encoding="utf-8")
    _settled(probed)
    reads = _captured(lambda: os.path.isfile(probed))
    probed.unlink()
    probed.mkdir()
    old = time.time() - 3600
    os.utime(probed, (old, old))  # macOS: pulls st_birthtime back too, as Linux has none

    with pytest.raises(ValueError, match=r"changed during the run \(kind\)"):
        read_set.snapshot(reads, time.time_ns(), (), _fine_device(tmp_path), reads.started_ns)
    assert probed.is_dir()


# -- AUD D3 at replay: a row that keeps its names is judged by them, never by its stat


def _names_changed_behind_an_unmoved_stat(shot: dict, directory) -> None:
    """What a filesystem whose directory times do not move leaves behind: the listing
    differs from the recorded one while the stat tuple is the recorded one."""
    row = shot["paths"][str(directory)]
    row["entries"] = "/".join(n for n in row["entries"].split("/") if n != "fb.md")


def test_an_unproven_device_listing_misses_when_its_names_change_behind_its_stat(
    tmp_path,
) -> None:
    keyed = tmp_path / "keyed"
    keyed.mkdir()
    (keyed / "a.md").write_text("x", encoding="utf-8")
    (keyed / "b.md").write_text("x", encoding="utf-8")

    shot, issued = _listed(keyed, devices=frozenset())  # unproven: names are kept
    _names_changed_behind_an_unmoved_stat(shot, keyed)

    assert shot["paths"][str(keyed)]["stat"] == read_set._tuple(os.lstat(keyed))
    assert read_set.unchanged(shot, issued) == str(keyed)
    assert (keyed / "b.md").is_file()


def test_a_racy_listing_on_a_proven_device_misses_when_its_names_change_behind_its_stat(
    tmp_path,
) -> None:
    """AUD D3: racy at issue, its stat cannot prove the listing even on a proven device."""
    keyed = tmp_path / "keyed"
    keyed.mkdir()
    (keyed / "a.md").write_text("x", encoding="utf-8")
    (keyed / "b.md").write_text("x", encoding="utf-8")
    shot, issued = _listed(keyed, issued=time.time_ns())  # proven device, racy at issue
    _names_changed_behind_an_unmoved_stat(shot, keyed)

    assert read_set.unchanged(shot, issued) == str(keyed)
    assert (keyed / "b.md").is_file()


def _strict_listed(keyed, devices):
    reads = _captured(lambda: os.listdir(keyed))
    issued = time.time_ns() + 10 * read_set.RACY_GRAIN_NS
    return read_set.snapshot(reads, issued, (str(keyed),), devices), issued


def test_an_unproven_strict_zone_listing_misses_when_its_names_change_behind_its_stat(
    tmp_path,
) -> None:
    keyed = tmp_path / "src"
    keyed.mkdir()
    (keyed / "a.md").write_text("x", encoding="utf-8")
    (keyed / "b.md").write_text("x", encoding="utf-8")
    shot, issued = _strict_listed(keyed, frozenset())
    _names_changed_behind_an_unmoved_stat(shot, keyed)

    assert read_set.unchanged(shot, issued) == str(keyed)
    assert (keyed / "a.md").is_file()


def test_a_proven_settled_strict_zone_listing_hits_without_listing_again(
    tmp_path, monkeypatch
) -> None:
    """AUD D5 as amended: on a proven device a settled strict-zone listing is listed at
    record (refusing links) but keeps no names; a hit lists nothing."""
    keyed = tmp_path / "src"
    keyed.mkdir()
    (keyed / "a.md").write_text("x", encoding="utf-8")
    shot, issued = _strict_listed(keyed, frozenset({os.lstat(keyed).st_dev}))
    listings = []
    real = os.scandir
    monkeypatch.setattr(os, "scandir", lambda *a, **k: listings.append(a) or real(*a, **k))

    assert "entries" not in shot["paths"][str(keyed)]
    assert read_set.unchanged(shot, issued) == ""
    assert listings == []
    assert (keyed / "a.md").is_file()


def test_a_link_planted_in_a_proven_strict_zone_listing_misses_and_is_refused(
    tmp_path,
) -> None:
    """AUD D5 as amended: a link added in the strict zone moves the directory's stat (a
    miss), and the re-pass's strict listing refuses it (no record)."""
    keyed = tmp_path / "src"
    keyed.mkdir()
    (keyed / "a.md").write_text("x", encoding="utf-8")
    devices = frozenset({os.lstat(keyed).st_dev})
    shot, issued = _strict_listed(keyed, devices)
    _past_one_tick(keyed)
    (keyed / "b.md").symlink_to(keyed / "a.md")

    assert read_set.unchanged(shot, issued) == str(keyed)
    with pytest.raises(ValueError, match=r"is a link"):
        _strict_listed(keyed, devices)
    assert (keyed / "b.md").is_symlink()


def test_a_proven_settled_listing_hits_without_listing_again(tmp_path, monkeypatch) -> None:
    """Control: on a proven device a settled listing keeps no names and is judged by its
    stat alone, so a hit lists nothing."""
    keyed = tmp_path / "keyed"
    keyed.mkdir()
    (keyed / "a.md").write_text("x", encoding="utf-8")
    shot, issued = _listed(keyed)
    listings = []
    real = os.scandir
    monkeypatch.setattr(os, "scandir", lambda *a, **k: listings.append(a) or real(*a, **k))

    assert "entries" not in shot["paths"][str(keyed)]
    assert read_set.unchanged(shot, issued) == ""
    assert listings == []
    assert (keyed / "a.md").is_file()


def test_a_followed_type_survives_a_later_presence_only_probe(tmp_path) -> None:
    """C1 (AUD R1): stat then access of one path: the access (no type) never erases
    the type the stat saw, so a file retyped to a directory still makes no snapshot."""
    probed = tmp_path / "plugin.json"
    probed.write_text("{}", encoding="utf-8")
    _settled(probed)
    reads = _captured(lambda: (os.stat(probed), os.access(probed, os.F_OK)))
    probed.unlink()
    probed.mkdir()
    old = time.time() - 3600
    os.utime(probed, (old, old))  # macOS: pulls st_birthtime back too, as Linux has none

    with pytest.raises(ValueError, match=r"changed during the run \(kind\)"):
        read_set.snapshot(reads, time.time_ns(), (), _fine_device(tmp_path), reads.started_ns)
    assert probed.is_dir()


def _climbing(base: Path, jump_is_link: bool) -> Path:
    """D/L -> jump/../T, D/T the file the kernel reads; D/jump a link to D/deep or a
    real directory. Returns D."""
    d = base / "D"
    (d / "deep").mkdir(parents=True)
    if jump_is_link:
        (d / "jump").symlink_to(d / "deep")
    else:
        (d / "jump").mkdir()
    (d / "T").write_text("real", encoding="utf-8")
    (d / "L").symlink_to("jump/../T")
    (base / "E" / "deep").mkdir(parents=True)  # no E/T
    _settled(d / "T")
    return d


@pytest.mark.parametrize("jump_is_link", [True, False], ids=["link", "directory"])
def test_relinking_a_hop_a_dotdot_climbs_out_of_never_hits(tmp_path, jump_is_link) -> None:
    """C1 (AUD R2): D/L -> jump/../T. A later relink of D/jump to E/deep moves where
    the kernel reads L; the record keys every directory such a '..' climbs out of, or
    (a link) makes none, so the relink never leaves a stale hit."""
    base = Path(os.path.realpath(tmp_path))
    d = _climbing(base, jump_is_link)
    reads = _captured(lambda: os.path.isfile(d / "L"))
    issued = time.time_ns() + 10 * read_set.RACY_GRAIN_NS
    try:
        shot = read_set.snapshot(reads, issued, (), _fine_device(base), reads.started_ns)
    except ValueError as refused:
        assert jump_is_link
        assert "climbs with '..' through a link" in str(refused)
        return
    assert read_set.unchanged(shot, issued) == ""
    if jump_is_link:
        (d / "jump").unlink()
    else:
        (d / "jump").rmdir()
    (d / "jump").symlink_to(base / "E" / "deep")

    assert not os.path.isfile(d / "L")
    assert read_set.unchanged(shot, issued) != ""


@pytest.mark.parametrize("levels", [1, 2], ids=["parent", "grandparent"])
def test_relinking_a_base_directory_a_dotdot_climbs_out_of_never_hits(tmp_path, levels) -> None:
    """C1 (AUD item 4b): P/../D/L -> ../Cellar/x out of real directories. A climbed
    directory moved under Z/Y and replaced by a link to it keeps L's own inode and
    text, yet the kernel now climbs out of Z/Y: every climbed directory is keyed."""
    base = Path(os.path.realpath(tmp_path))
    p = base / "P"
    hop_dir = p.joinpath(*["A"] * (levels - 1), "D")
    hop_dir.mkdir(parents=True)
    (p / "Cellar").mkdir()
    (p / "Cellar" / "x").write_text("real", encoding="utf-8")
    link = hop_dir / "L"
    link.symlink_to("/".join([".."] * levels) + "/Cellar/x")
    _settled(p / "Cellar" / "x")
    reads = _captured(lambda: os.path.isfile(link))
    issued = time.time_ns() + 10 * read_set.RACY_GRAIN_NS
    shot = read_set.snapshot(reads, issued, (), _fine_device(base), reads.started_ns)
    assert read_set.unchanged(shot, issued) == ""
    inode, text = os.lstat(link).st_ino, os.readlink(link)
    moved = p / ("A" if levels > 1 else "D")
    (base / "Z" / "Y").mkdir(parents=True)
    os.rename(moved, base / "Z" / "Y" / moved.name)
    moved.symlink_to(base / "Z" / "Y" / moved.name, target_is_directory=True)

    assert os.lstat(link).st_ino == inode and os.readlink(link) == text
    assert not os.path.exists(link)
    assert read_set.unchanged(shot, issued) != ""


@pytest.mark.parametrize("planted", ["file", "dangling-link"])
def test_a_non_directory_at_the_probe_scratch_proves_nothing_and_is_left_alone(
    tmp_path, planted
) -> None:
    """N1 (TA-NO-ISDIR): a regular file or a dangling link where the probe's scratch
    directory belongs gives no device proof; it is never followed or replaced."""
    scratch = tmp_path / ".listing-probe"
    if planted == "file":
        scratch.write_bytes(b"keep")
    else:
        scratch.symlink_to(tmp_path / "nowhere")
    here = frozenset({listing_capability.fs_type(str(tmp_path))})

    device = listing_capability.probe_device(scratch, filesystems=here)

    assert device is None
    assert scratch.is_symlink() if planted != "file" else scratch.read_bytes() == b"keep"
    assert not (tmp_path / "nowhere").exists()


def test_a_tempfile_cleanup_through_a_bound_rmtree_is_judged_as_rmtree(
    tmp_path, monkeypatch
) -> None:
    """#7193: Debian's python3.12 binds tempfile._rmtree = shutil.rmtree at import, so a
    TemporaryDirectory cleanup bypasses the read set's shutil.rmtree wrapper. Simulated
    here on any interpreter: the bound reference is the real rmtree when the run starts."""
    import shutil
    import tempfile

    monkeypatch.setattr(tempfile, "_rmtree", shutil.rmtree, raising=False)
    # The run's own scratch root, as local_repass_record starts it (tempfile.gettempdir()).
    reads = read_set.start(scratch=(str(tmp_path),))
    try:
        scratch = Path(tempfile.mkdtemp(prefix="apm-synth-", dir=tmp_path))
        (scratch / "SKILL.md").write_text("x", encoding="utf-8")
        (scratch / "plugin.json").write_text("{}", encoding="utf-8")
        tempfile._rmtree(scratch)  # what Debian's TemporaryDirectory.cleanup calls
    finally:
        read_set.stop(reads)

    assert not scratch.exists()
    assert reads.doubts == []
    assert tempfile._rmtree is shutil.rmtree


def test_a_listing_by_fd_outside_an_rmtree_still_makes_no_snapshot(tmp_path) -> None:
    """#7193 control: only rmtree's own fd listings are judged by the tree's path."""
    (tmp_path / "a.md").write_text("x", encoding="utf-8")
    fd = os.open(tmp_path, os.O_RDONLY)
    try:
        reads = _captured(lambda: list(os.scandir(fd)))
    finally:
        os.close(fd)

    assert "listed a directory by fd" in reads.doubts
    with pytest.raises(ValueError, match=r"listed a directory by fd"):
        read_set.snapshot(reads, time.time_ns())


_OPENED: list[object] | None = None
_HOOKED: list[bool] = []


def _note_open(event: str, args: tuple) -> None:
    if event == "open" and _OPENED is not None:
        _OPENED.append(args[0])


@contextlib.contextmanager
def _counting_opens(path: Path):
    """The opens of *path* in this block, counted at the I/O boundary (the open audit event)."""
    global _OPENED
    if not _HOOKED:
        sys.addaudithook(_note_open)
        _HOOKED.append(True)
    seen: list[object] = []
    _OPENED = seen
    try:
        yield lambda: sum(
            1 for opened in seen if not isinstance(opened, int) and os.fsdecode(opened) == str(path)
        )
    finally:
        _OPENED = None


def test_a_racy_lockfile_costs_one_open_at_the_snapshot_and_a_settled_one_none(tmp_path) -> None:
    """#5838 repass: apm.lock.yaml written within RACY_GRAIN_NS of the record's issue is
    hashed (one more open); settled past the grain it is keyed by its stat tuple alone."""
    lock = tmp_path / "apm.lock.yaml"
    lock.write_text("lockfile_version: '2'\ndependencies: []\n", encoding="utf-8")
    reads = _captured(lock.read_text)
    info = os.lstat(lock)
    changed = max(info.st_mtime_ns, info.st_ctime_ns)

    with _counting_opens(lock) as racy_opens:
        racy = read_set.snapshot(reads, changed + read_set.TICK_LAG_NS)
        racy_count = racy_opens()
    with _counting_opens(lock) as settled_opens:
        settled = read_set.snapshot(reads, changed + read_set.RACY_GRAIN_NS + read_set.TICK_LAG_NS)
        settled_count = settled_opens()

    assert "sha256" in racy["paths"][str(lock)]
    assert racy_count == 1
    assert "sha256" not in settled["paths"][str(lock)]
    assert settled_count == 0
