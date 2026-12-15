"""Racy-stat guard of deploy replay on coarse filesystems (#6383).

A killed install rolls back only while the lockfile is provably the one its
journal opened with. A same-size in-place rewrite keeps dev, inode and size;
on a filesystem with whole-second (or FAT's 2-second) stamps it can also keep
mtime and ctime, truncated to before the journal opened. There replay must
keep the journal and put nothing back. Nanosecond filesystems keep the strict
"stamped before the opening" rule, so ordinary reinstalls still roll back.
"""

from __future__ import annotations

import pytest

from apm_cli.install import deploy_replay_state
from apm_cli.install.deploy_replay_state import LockUnknown, settles

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
]

_S = 1_000_000_000
_BASE = 1_700_000_000 * _S  # an even second


def _settles_with(monkeypatch: pytest.MonkeyPatch, stamp: list[int], opened: int) -> bool:
    """Replay a journal that opened at *opened* over a lockfile whose stat is *stamp*."""
    monkeypatch.setattr(deploy_replay_state, "lock_stat", lambda workspace: list(stamp))
    header = {"workspace": "/w", "lock_stat": list(stamp), "opened_ns": opened}
    return settles(header, {}, lambda: None)


def _stamp(mtime: int, ctime: int) -> list[int]:
    return [64768, 4242, 1234, mtime, ctime]


@pytest.mark.parametrize(
    "opened",
    [_BASE, _BASE + _S // 2, _BASE + _S - 1],
    ids=["at-the-second", "mid-second", "end-of-second"],
)
def test_a_whole_second_stamp_in_the_opening_second_is_never_trusted(
    monkeypatch: pytest.MonkeyPatch, opened: int
) -> None:
    """A rewrite after the opening, stamped back to the start of its second."""
    with pytest.raises(LockUnknown):
        _settles_with(monkeypatch, _stamp(_BASE, _BASE), opened)


@pytest.mark.parametrize(
    "opened", [_BASE + _S, _BASE + 2 * _S - 1], ids=["next-second", "end-of-window"]
)
def test_a_two_second_stamp_before_the_opening_is_never_trusted(
    monkeypatch: pytest.MonkeyPatch, opened: int
) -> None:
    """FAT and exFAT: a rewrite after the opening, stamped back up to two seconds."""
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
