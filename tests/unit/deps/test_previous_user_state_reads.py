"""Only a ``-g`` command reads the user pair, and only a successful one keeps it (#6330).

A project install pays no extra I/O for the kept user-scope pair. The pair
is captured when a ``-g`` command takes the lifecycle lock and kept only when
that command succeeds: a lockfile change followed by a failure keeps nothing.
"""

from __future__ import annotations

import contextlib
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


def test_the_capture_never_tidies_what_a_crash_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The verdict record reads any APM_HOME rmtree as a mutation: capture must not write."""
    import shutil

    home = tmp_path / "apm-home"
    for leftover in (".previous.staging", ".previous.retired"):
        (home / leftover).mkdir(parents=True)
        (home / leftover / "apm.yml").write_text("crashed\n", encoding="utf-8")
    removed: list[str] = []
    monkeypatch.setattr(shutil, "rmtree", lambda path, *a, **k: removed.append(str(path)))
    monkeypatch.setattr(os, "replace", lambda *a, **k: removed.append(str(a)))
    _opened_under(home, monkeypatch, user_scope=True, lifecycle=True)
    assert removed == []
    assert (home / ".previous.staging" / "apm.yml").is_file()
    assert not (home / "previous").exists()


def _commit_lockfile(home: Path, text: str) -> None:
    """Commit *text* as the user lockfile through the real write authority."""
    from apm_cli.deps.lockfile_write_authority import stage_lockfile

    with lockfile_write_scope(LockfileWriter.INSTALL):
        stage_lockfile(home / "apm.lock.yaml", text)


def _changing_command(home: Path, monkeypatch: pytest.MonkeyPatch, *, fail: bool) -> None:
    from apm_cli.install.locking import lifecycle_operation

    (home / "apm.lock.yaml").write_text("lockfile_version: '1'\n", encoding="utf-8")
    (home / "apm.yml").write_text("name: user\nversion: 1.0.0\n", encoding="utf-8")
    monkeypatch.setenv("APM_HOME", str(home))
    context = click.Context(click.Command("install"))
    context.params = {"global_": True}
    with context, contextlib.suppress(RuntimeError), lifecycle_operation():
        # An intermediate durable lockfile commit (a native-plugin flush) ...
        _commit_lockfile(home, "lockfile_version: '1'\nchanged: 1\n")
        if fail:
            raise RuntimeError("a later refusal in the same command")


def test_a_lockfile_change_then_a_failure_keeps_no_pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "apm-home"
    home.mkdir()
    _changing_command(home, monkeypatch, fail=True)
    assert not (home / "previous").exists()


def test_a_successful_changing_command_keeps_the_pair_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "apm-home"
    home.mkdir()
    _changing_command(home, monkeypatch, fail=False)
    kept = home / "previous"
    assert (kept / "apm.lock.yaml").read_text(encoding="utf-8") == "lockfile_version: '1'\n"
    assert (kept / "apm.yml").read_text(encoding="utf-8") == "name: user\nversion: 1.0.0\n"


def test_a_command_that_commits_then_removes_the_user_lockfile_keeps_no_pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A removed lockfile keeps no previous pair, even when an earlier commit in the
    same ``-g`` command wrote new bytes: the removal is what the command left."""
    from apm_cli.deps.lockfile_write_authority import remove_lockfile
    from apm_cli.install.locking import lifecycle_operation

    home = tmp_path / "apm-home"
    home.mkdir()
    (home / "apm.lock.yaml").write_text("lockfile_version: '1'\n", encoding="utf-8")
    (home / "apm.yml").write_text("name: user\nversion: 1.0.0\n", encoding="utf-8")
    monkeypatch.setenv("APM_HOME", str(home))
    context = click.Context(click.Command("uninstall"))
    context.params = {"global_": True}
    with context, lifecycle_operation():
        _commit_lockfile(home, "lockfile_version: '1'\nchanged: 1\n")
        with lockfile_write_scope(LockfileWriter.UNINSTALL):
            remove_lockfile(home / "apm.lock.yaml")

    assert not (home / "apm.lock.yaml").exists()
    assert not (home / "previous").exists()


def test_only_the_outermost_lifecycle_operation_keeps_the_pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.install.locking import lifecycle_operation

    home = tmp_path / "apm-home"
    home.mkdir()
    (home / "apm.lock.yaml").write_text("lockfile_version: '1'\n", encoding="utf-8")
    (home / "apm.yml").write_text("name: user\nversion: 1.0.0\n", encoding="utf-8")
    monkeypatch.setenv("APM_HOME", str(home))
    context = click.Context(click.Command("install"))
    context.params = {"global_": True}
    with context, contextlib.suppress(RuntimeError), lifecycle_operation():
        with lifecycle_operation():
            _commit_lockfile(home, "changed: 1\n")
        assert not (home / "previous").exists()  # a nested success keeps nothing
        raise RuntimeError("the outer command fails")
    assert not (home / "previous").exists()


def test_a_click_exit_zero_is_a_successful_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.install.locking import lifecycle_operation

    home = tmp_path / "apm-home"
    home.mkdir()
    (home / "apm.lock.yaml").write_text("lockfile_version: '1'\n", encoding="utf-8")
    monkeypatch.setenv("APM_HOME", str(home))
    context = click.Context(click.Command("install"))
    context.params = {"global_": True}
    with context, contextlib.suppress(click.exceptions.Exit), lifecycle_operation():
        _commit_lockfile(home, "changed: 1\n")
        context.exit(0)
    assert (home / "previous" / "apm.lock.yaml").read_text(encoding="utf-8") == (
        "lockfile_version: '1'\n"
    )


def _kept_by_oracle(tmp_path: Path, root_id: str, *, change: bool) -> frozenset[str]:
    from tests.lifecycle.oracles import kept_previous_pair
    from tests.utils.artifact_snapshot import ArtifactSnapshot

    root = tmp_path / root_id
    root.mkdir()
    (root / "apm.lock.yaml").write_text("lockfile_version: '1'\n", encoding="utf-8")
    before = ArtifactSnapshot.capture(root)
    if change:
        (root / "apm.lock.yaml").write_text("changed: 1\n", encoding="utf-8")
    (root / "previous").mkdir()
    (root / "previous" / "apm.lock.yaml").write_text("x\n", encoding="utf-8")
    (root / "previous" / "stray.txt").write_text("x\n", encoding="utf-8")
    return kept_previous_pair(root_id, before, ArtifactSnapshot.capture(root))


def test_the_oracle_declares_the_pair_only_for_a_changed_user_lockfile(tmp_path: Path) -> None:
    kept = _kept_by_oracle(tmp_path, "apm-home", change=True)
    assert kept == {"previous", "previous/apm.yml", "previous/apm.lock.yaml"}
    assert "previous/stray.txt" not in kept  # any other previous/ path stays a change


@pytest.mark.parametrize(
    ("root_id", "change"),
    [("apm-home", False), ("project", True)],
    ids=["unchanged-or-failed", "project-scope"],
)
def test_the_oracle_declares_nothing_otherwise(tmp_path: Path, root_id: str, change: bool) -> None:
    assert _kept_by_oracle(tmp_path, root_id, change=change) == frozenset()
