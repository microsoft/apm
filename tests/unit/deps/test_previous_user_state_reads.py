"""Only a ``-g`` writer scope reads the user-scope pair (#6330).

A project install pays no extra I/O for the kept user-scope pair: opening a
writer scope outside ``-g`` reads nothing under ``$APM_HOME``. The control
shows a ``-g`` scope reads the lockfile and the manifest, once each.
"""

from __future__ import annotations

import io
import os
from pathlib import Path

import click
import pytest

from apm_cli.deps.lockfile_write_authority import LockfileWriter, lockfile_write_scope

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-transaction.previous_user_state_kept"),
]


_PAIR_AND_KEPT = frozenset(
    {"apm.yml", "apm.lock.yaml", "previous", ".previous.staging", ".previous.retired"}
)


def _opened_under(
    home: Path, monkeypatch: pytest.MonkeyPatch, *, user_scope: bool, lifecycle: bool = False
) -> list[str]:
    (home / "apm.lock.yaml").write_text("lockfile_version: '1'\n", encoding="utf-8")
    (home / "apm.yml").write_text("name: user\nversion: 1.0.0\n", encoding="utf-8")
    monkeypatch.setenv("APM_HOME", str(home))
    opened: list[str] = []
    real_os_open, real_io_open = os.open, io.open

    def note(path) -> None:
        if isinstance(path, (str, os.PathLike)) and str(home) in os.fspath(path):
            opened.append(os.path.basename(path))

    def counting_os(path, flags, *args, **kwargs):
        note(path)
        return real_os_open(path, flags, *args, **kwargs)

    def counting_io(path, *args, **kwargs):
        note(path)
        return real_io_open(path, *args, **kwargs)

    # Both file-open boundaries: os.open and io.open (which Path.read_bytes uses).
    monkeypatch.setattr(os, "open", counting_os)
    monkeypatch.setattr(io, "open", counting_io)
    context = click.Context(click.Command("install"))
    context.params = {"global_": user_scope}
    with context:
        if lifecycle:
            from apm_cli.install.locking import lifecycle_operation

            with lifecycle_operation(), lockfile_write_scope(LockfileWriter.INSTALL):
                pass
        else:
            with lockfile_write_scope(LockfileWriter.INSTALL):
                pass
    if lifecycle:  # the lock owner opens its own lock files and APM_HOME; only the pair counts
        return [name for name in opened if name in _PAIR_AND_KEPT]
    return opened


def test_a_project_writer_scope_reads_nothing_of_the_user_pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "apm-home"
    home.mkdir()
    assert _opened_under(home, monkeypatch, user_scope=False) == []
    assert not (home / "previous").exists()


def test_a_user_scope_writer_scope_reads_the_pair_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "apm-home"
    home.mkdir()
    assert sorted(_opened_under(home, monkeypatch, user_scope=True)) == [
        "apm.lock.yaml",
        "apm.yml",
    ]


@pytest.mark.parametrize(
    ("user_scope", "expected"), [(False, []), (True, ["apm.lock.yaml", "apm.yml"])]
)
def test_the_lifecycle_lock_reads_the_user_pair_only_for_user_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, user_scope: bool, expected: list[str]
) -> None:
    """The capture runs where the command takes the lifecycle lock, before any state edit."""
    home = tmp_path / "apm-home"
    home.mkdir()
    opened = _opened_under(home, monkeypatch, user_scope=user_scope, lifecycle=True)
    assert sorted(opened) == expected
