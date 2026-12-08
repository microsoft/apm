"""The cache shard lock contract under filelock 4.3 (AUD L1, L3, L4, L5).

Exclusion comes from the OS lock on the open handle, never from the lock
file's existence; a lock file a release leaves behind never blocks the next
acquire; a symlink planted at the lock path is refused, not followed.
"""

from __future__ import annotations

import multiprocessing
import os
import stat
import sys
from pathlib import Path

import pytest
from filelock import Timeout

from apm_cli.cache.locking import CacheLockError, atomic_land, shard_lock, stage_path

pytestmark = [
    pytest.mark.component,
    pytest.mark.windows_compat,
    pytest.mark.promise(
        "P-OWN-cache-cleanup-outcome", "P-LAW-cache.successful_reads_refresh_recency"
    ),
]


def _land_in_child(final: str, name: str, start, results) -> None:
    final_path = Path(final)
    staged = stage_path(final_path).with_name(f"{final_path.name}.inc.{name}")
    staged.mkdir()
    (staged / "winner").write_text(name, encoding="ascii")
    start.wait(timeout=30)
    results.put((name, atomic_land(staged, final_path, shard_lock(final_path, timeout=30))))


def test_two_processes_land_one_shard_and_exactly_one_wins(tmp_path: Path) -> None:
    """L1: the loser sees the winner's shard and its own staged directory is removed."""
    final = tmp_path / "shard" / "sha" / "full"
    final.parent.mkdir(parents=True)
    Path(shard_lock(final).lock_file).touch()  # a lock file an earlier release left behind
    context = multiprocessing.get_context("spawn")
    start, results = context.Event(), context.Queue()
    workers = [
        context.Process(target=_land_in_child, args=(str(final), name, start, results))
        for name in ("a", "b")
    ]
    for worker in workers:
        worker.start()
    start.set()
    outcomes = dict(results.get(timeout=60) for _ in workers)
    for worker in workers:
        worker.join(timeout=60)

    assert sorted(outcomes.values()) == [False, True], outcomes
    winner = next(name for name, landed in outcomes.items() if landed)
    assert (final / "winner").read_text(encoding="ascii") == winner
    assert sorted(p.name for p in final.parent.iterdir()) == ["full", "full.lock"]


def test_a_lock_file_left_by_a_release_never_blocks_the_next_acquire(tmp_path: Path) -> None:
    """L1: the file outlives release on every platform; the next acquire is immediate."""
    shard = tmp_path / "sha" / "full"
    shard.parent.mkdir(parents=True)
    with shard_lock(shard):
        pass
    lock_path = Path(shard_lock(shard).lock_file)
    assert lock_path.is_file()

    second = shard_lock(shard, timeout=0)
    second.acquire(timeout=0)
    try:
        assert second.is_locked
    finally:
        second.release()
    assert lock_path.is_file()


def test_a_symlink_planted_at_the_lock_path_is_refused_and_its_target_untouched(
    tmp_path: Path,
) -> None:
    """L3: locking through a planted link fails closed in one line naming the path."""
    victim = tmp_path / "victim.txt"
    victim.write_bytes(b"precious\n")
    shard = tmp_path / "sha" / "full"
    shard.parent.mkdir(parents=True)
    lock_path = Path(shard_lock(shard).lock_file)
    try:
        lock_path.symlink_to(victim)
    except OSError as exc:  # Windows without the symlink privilege
        pytest.skip(f"cannot create a symlink here: {exc}")

    with pytest.raises(CacheLockError) as refused:
        with shard_lock(shard, timeout=0):
            pass

    message = str(refused.value)
    assert "\n" not in message
    assert str(lock_path) in message
    assert victim.read_bytes() == b"precious\n"
    assert lock_path.is_symlink()


def test_a_nested_acquire_of_a_held_shard_lock_is_reentrant(tmp_path: Path) -> None:
    """L4: git_cache lands under the shard lock it already holds (git_cache.py)."""
    final = tmp_path / "sha" / "full"
    final.parent.mkdir(parents=True)
    staged = stage_path(final)
    staged.mkdir()
    (staged / "content").write_text("x", encoding="ascii")
    lock = shard_lock(final, timeout=1)

    with lock:
        assert atomic_land(staged, final, lock) is True
        assert lock.is_locked
    assert not lock.is_locked
    assert (final / "content").read_text(encoding="ascii") == "x"


def test_a_held_shard_lock_times_out_another_instance(tmp_path: Path) -> None:
    """L1: a second instance on the held path waits and times out; it never proceeds."""
    shard = tmp_path / "sha" / "full"
    shard.parent.mkdir(parents=True)
    with shard_lock(shard):
        context = multiprocessing.get_context("spawn")
        results = context.Queue()
        child = context.Process(target=_try_lock_in_child, args=(str(shard), results))
        child.start()
        outcome = results.get(timeout=60)
        child.join(timeout=60)
    assert outcome == "timeout"
    assert child.exitcode == 0
    assert Path(shard_lock(shard).lock_file).is_file()  # the holder's file, untouched by the waiter


def _try_lock_in_child(shard: str, results) -> None:
    try:
        with shard_lock(Path(shard), timeout=0.2):
            results.put("acquired")
    except Timeout:
        results.put("timeout")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
def test_a_new_shard_lock_file_is_not_writable_by_group_or_others(tmp_path: Path) -> None:
    """L5: APM's lock files live in per-user caches; filelock 4.3 creates them 0o644 or tighter."""
    shard = tmp_path / "sha" / "full"
    shard.parent.mkdir(parents=True)
    with shard_lock(shard):
        mode = stat.S_IMODE(os.stat(shard_lock(shard).lock_file).st_mode)
    assert mode & (stat.S_IWGRP | stat.S_IWOTH) == 0, oct(mode)


@pytest.mark.skipif(sys.platform == "win32", reason="the POSIX flock unlock path")
def test_an_ambiguous_unlock_makes_the_next_acquire_raise_not_hang(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """L4: a failed unlock leaves the hold unknown; re-acquiring raises until release() retries."""
    from filelock._native import _unix

    shard = tmp_path / "sha" / "full"
    shard.parent.mkdir(parents=True)
    lock = shard_lock(shard, timeout=1)
    lock.acquire()
    real_unlock = _unix.unlock_fd
    failures = [OSError(5, "ambiguous unlock")]

    def unlock_once_ambiguously(fd: int) -> None:
        if failures:
            raise failures.pop()
        real_unlock(fd)

    monkeypatch.setattr(_unix, "unlock_fd", unlock_once_ambiguously)
    with pytest.raises(OSError, match="ambiguous unlock"):
        lock.release()

    with pytest.raises(RuntimeError, match="call release"):
        lock.acquire(timeout=1)

    lock.release()
    assert not lock.is_locked
    with lock:
        assert lock.is_locked


@pytest.mark.skipif(sys.platform == "win32", reason="only POSIX filelock refuses a link with ELOOP")
def test_a_link_that_appears_after_the_check_is_refused_by_eloop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """L3 race: a link planted after the islink check still ends in one CacheLockError."""
    victim = tmp_path / "victim.txt"
    victim.write_bytes(b"precious\n")
    shard = tmp_path / "sha" / "full"
    shard.parent.mkdir(parents=True)
    lock_path = Path(shard_lock(shard).lock_file)
    lock_path.symlink_to(victim)
    monkeypatch.setattr(os.path, "islink", lambda _path: False)  # the check ran before the swap

    with pytest.raises(CacheLockError) as refused:
        with shard_lock(shard, timeout=0):
            pass

    assert str(lock_path) in str(refused.value)
    assert isinstance(refused.value.__cause__, OSError)
    assert victim.read_bytes() == b"precious\n"
