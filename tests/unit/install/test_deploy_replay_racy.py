"""Racy-stat guard of deploy replay on coarse filesystems (#6383).

A killed install rolls back only while the lockfile is provably the one its
journal opened with. A same-size in-place rewrite keeps dev, inode and size;
on a filesystem with whole-second (or FAT's 2-second) stamps it can also keep
mtime and ctime, truncated to before the journal opened. There replay must
keep the journal and put nothing back. Nanosecond filesystems keep the strict
"stamped before the opening" rule, so ordinary reinstalls still roll back.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.deps.lockfile import get_lockfile_path
from apm_cli.install.deploy_replay_state import LockUnknown, settles

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
]

_S = 1_000_000_000
_BASE = 1_700_000_000 * _S  # an even second
_WORKSPACE = Path(os.path.abspath("/racy-workspace"))
_LOCKFILE = get_lockfile_path(_WORKSPACE)


def _settles_with(monkeypatch: pytest.MonkeyPatch, stamp: list[int], opened: int) -> bool:
    """Replay a journal that opened at *opened* over a lockfile whose stat is *stamp*.

    The filesystem is faked at the ``os.stat`` boundary; the owner runs as shipped.
    """
    real_stat = os.stat
    dev, ino, size, mtime, ctime = stamp
    found = SimpleNamespace(
        st_dev=dev, st_ino=ino, st_size=size, st_mtime_ns=mtime, st_ctime_ns=ctime
    )

    def fake_stat(path, *args, **kwargs):
        if Path(path) == _LOCKFILE:
            return found
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", fake_stat)
    header = {"workspace": str(_WORKSPACE), "lock_stat": list(stamp), "opened_ns": opened}
    return settles(header, {}, lambda: None)


def _stamp(mtime: int, ctime: int) -> list[int]:
    return [64768, 4242, 1234, mtime, ctime]


@pytest.mark.parametrize(
    "opened",
    [_BASE, _BASE + _S // 2, _BASE + _S - 1, _BASE + _S, _BASE + 2 * _S - 1],
    ids=["at-the-second", "mid-second", "end-of-second", "2s-next-second", "2s-end-of-window"],
)
def test_a_coarse_stamp_within_two_seconds_of_the_opening_is_never_trusted(
    monkeypatch: pytest.MonkeyPatch, opened: int
) -> None:
    """A rewrite after the opening, stamped back to the start of its second (or of
    its 2-second step on FAT and exFAT)."""
    with pytest.raises(LockUnknown):
        _settles_with(monkeypatch, _stamp(_BASE, _BASE), opened)


def test_a_whole_second_stamp_two_seconds_before_the_opening_rolls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _settles_with(monkeypatch, _stamp(_BASE, _BASE), _BASE + 2 * _S) is False


@pytest.mark.parametrize(
    ("mtime", "ctime"),
    [(_BASE + 1, _BASE + 1), (_BASE, _BASE + 7), (_BASE + 7, _BASE)],
    ids=["both-ns", "ctime-ns", "mtime-ns"],
)
def test_a_nanosecond_stamp_before_the_opening_rolls_back(
    monkeypatch: pytest.MonkeyPatch, mtime: int, ctime: int
) -> None:
    """Any sub-second stamp marks a fine-grained filesystem: the strict rule holds."""
    assert _settles_with(monkeypatch, _stamp(mtime, ctime), _BASE + _S // 2) is False


def test_a_nanosecond_stamp_at_or_after_the_opening_is_never_trusted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(LockUnknown):
        _settles_with(monkeypatch, _stamp(_BASE + 5, _BASE + 5), _BASE + 5)


def test_a_journal_opened_in_the_tick_of_a_put_back_lockfile_settles_on_its_commit(
    tmp_path: Path,
) -> None:
    """Replay at an install's entry can put the prior lockfile back, and that install then
    opens its journal in the same clock tick: the one same-process lockfile write before a
    journal. Its commit still settles it; without one, nothing rolls back."""
    from apm_cli.deps.lockfile_write_authority import restore_lockfile_bytes
    from apm_cli.install.deploy_replay_state import lock_digest, lock_stat

    restore_lockfile_bytes(get_lockfile_path(tmp_path), b"lockfile_version: '1'\n")
    stat = lock_stat(tmp_path)
    assert stat is not None
    header = {"workspace": str(tmp_path), "lock_stat": stat, "opened_ns": max(stat[3], stat[4])}

    assert settles(header, {"commit": lock_digest(tmp_path)}, lambda: None) is True
    with pytest.raises(LockUnknown):
        settles(header, {}, lambda: None)


@pytest.mark.parametrize(
    "mtime", [_BASE - 10 * _S + 7, _BASE - 10 * _S], ids=["nanosecond-fs", "whole-second-mtime"]
)
def test_a_restored_mtime_cannot_hide_a_rewrite_after_the_opening(
    monkeypatch: pytest.MonkeyPatch, mtime: int
) -> None:
    """``tar x`` or ``rsync -t`` puts an old mtime back after a same-size rewrite; the
    ctime the rewrite set stays recent, so the stamp is racy and nothing rolls back."""
    with pytest.raises(LockUnknown):
        _settles_with(monkeypatch, _stamp(mtime, _BASE + _S // 2 + 3), _BASE + _S // 2)
