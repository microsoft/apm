"""The project-local marker of an unsettled install journal (#6383).

A reader stats it before it reads APM home. The install creates it before its
first journal reaches APM home and removes it only once none of the workspace's
journals is left.
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path

import pytest

from apm_cli.install.deploy_snapshot import DeployJournal
from apm_cli.install.manifest_journal import ManifestJournal, manifest_record_path
from apm_cli.install.unfinished_marker import MARKER

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
]

_PRIOR = b"name: proj\nversion: 1.0.0\n"


def _begun(journal):
    """An attempt journals once it names the apm.yml it is about to write (QL, #6649)."""
    journal.expect("name: proj\nversion: 2.0.0\n")
    return journal


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    root = tmp_path / "project"
    root.mkdir()
    (root / "apm.yml").write_bytes(_PRIOR)
    return root


def _marker(workspace: Path) -> Path:
    return workspace / "apm_modules" / MARKER


def _deploy(workspace: Path, home: Path) -> DeployJournal:
    journal = DeployJournal(home / "install-snapshots", root=workspace)
    target = workspace / ".github" / "prompts" / "p.prompt.md"
    journal.record(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"new\n")
    journal.after_write(target)
    assert journal.store is not None
    return journal


def test_the_marker_reaches_disk_before_the_install_record(workspace: Path, tmp_path: Path):
    """A crash between the two writes leaves a marker and no record, never the reverse."""
    snapshots = tmp_path / "home" / "install-snapshots"
    snapshots.parent.mkdir(parents=True)
    snapshots.write_bytes(b"")  # the record cannot be written: the crash window

    with pytest.raises(OSError):
        _begun(ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, ["./x"]))

    assert _marker(workspace).is_file()
    assert not manifest_record_path(workspace).exists()


def test_the_marker_reaches_disk_before_the_deploy_store(workspace: Path, tmp_path: Path):
    home = tmp_path / "home"
    journal = _deploy(workspace, home)

    assert _marker(workspace).is_file()
    assert journal.store is not None and journal.store.is_dir()


def test_a_settled_install_leaves_no_marker(workspace: Path, tmp_path: Path):
    record = ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, ["./x"])
    deploy = _deploy(workspace, tmp_path / "home")

    deploy.discard()
    record.discard()

    assert not _marker(workspace).exists()
    assert not manifest_record_path(workspace).exists()


@pytest.mark.parametrize("first", ["record", "deploy"])
def test_the_first_journal_to_settle_leaves_the_marker_for_the_other(
    workspace: Path, tmp_path: Path, first: str
):
    record = _begun(ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, ["./x"]))
    deploy = _deploy(workspace, tmp_path / "home")
    settle = [record.discard, deploy.discard]
    if first == "deploy":
        settle.reverse()

    settle[0]()
    kept = _marker(workspace).is_file()
    settle[1]()

    assert kept, f"the {first} journal settled first and removed the marker"
    assert not _marker(workspace).exists()


def test_the_next_install_clears_a_marker_a_crash_left(workspace: Path):
    """Killed after its journals settled and before the marker went: the next install,
    once its own journal settles, leaves none."""
    _marker(workspace).parent.mkdir(parents=True)
    _marker(workspace).write_bytes(b"")

    ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, ["./x"]).discard()

    assert not _marker(workspace).exists()


@pytest.mark.parametrize("existed", [False, True], ids=["created-by-the-marker", "pre-existing"])
def test_a_settled_install_leaves_apm_modules_as_it_found_it(workspace: Path, existed: bool):
    """A project with no apm_modules (zero dependencies) keeps none; an existing empty
    folder is kept."""
    if existed:
        (workspace / "apm_modules").mkdir()

    ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, ["./x"]).discard()

    assert (workspace / "apm_modules").is_dir() is existed
    assert not _marker(workspace).exists()


def test_apm_modules_the_install_filled_is_kept(workspace: Path):
    record = _begun(ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, ["./x"]))
    (workspace / "apm_modules" / "pkg").mkdir()

    record.discard()

    assert (workspace / "apm_modules" / "pkg").is_dir()
    assert not _marker(workspace).exists()


@pytest.mark.skipif(os.name == "nt", reason="Windows has no directory handle to flush")
@pytest.mark.parametrize("made_by", ["the-marker", "resolution"])
def test_a_fresh_apm_modules_is_flushed_before_the_record_is_written(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, made_by: str
):
    """A crash keeps the record only with its marker: the workspace's entry for the new
    apm_modules, the marker and its entry are all flushed before the record exists."""
    from apm_cli.install.manifest_journal import manifest_record_path

    record = manifest_record_path(workspace)
    opened: dict[int, str] = {}
    events: list[str] = []
    real_open, real_fsync = os.open, os.fsync

    def recording_open(path, *args, **kwargs):
        fd = real_open(path, *args, **kwargs)
        folder = kwargs.get("dir_fd")  # a name opened in a held folder (#6649)
        opened[fd] = os.path.abspath(path if folder is None else os.path.join(opened[folder], path))
        return fd

    def recording_fsync(fd):
        events.append(opened.get(fd, "?"))
        events.append(f"record:{record.exists()}")
        return real_fsync(fd)

    if made_by == "resolution":  # a first bare install resolves into apm_modules first
        (workspace / "apm_modules").mkdir()
    monkeypatch.setattr(os, "open", recording_open)
    monkeypatch.setattr(os, "fsync", recording_fsync)

    _begun(ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, ["./x"]))

    marker = _marker(workspace)
    flushed = events[: events.index(str(marker.parent)) + 2]
    assert flushed == [
        str(workspace),
        "record:False",
        str(marker),
        "record:False",
        str(marker.parent),
        "record:False",
    ], events
    assert record.exists()


@pytest.mark.skipif(os.name == "nt", reason="Windows has no directory handle to flush")
def test_a_marker_that_cannot_be_flushed_stops_the_record(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
):
    """An I/O error flushing the marker's folder leaves no record without a durable
    marker: the journal is never written."""
    import errno
    import stat

    from apm_cli.install.manifest_journal import manifest_record_path

    real_fsync = os.fsync

    def failing_fsync(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(errno.EIO, "injected")
        return real_fsync(fd)

    monkeypatch.setattr(os, "fsync", failing_fsync)

    with pytest.raises(OSError):
        _begun(ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, ["./x"]))

    assert not manifest_record_path(workspace).exists()


def test_a_short_marker_write_still_lists_the_whole_record(tmp_path: Path, monkeypatch):
    """``os.write`` may write part of a line without raising. The marker of a ``--root``
    install's source still lists the record's full path, so its readers find it."""
    from apm_cli.install.unfinished_marker import listed

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    source, deploy = tmp_path / "S", tmp_path / "D"
    source.mkdir()
    deploy.mkdir()
    (source / "apm.yml").write_bytes(_PRIOR)
    marker, real_write = _marker(source), os.write

    def short_write(fd: int, data) -> int:
        if marker.is_file() and os.fstat(fd).st_ino == marker.stat().st_ino and len(data) > 1:
            return real_write(fd, bytes(data)[: len(data) // 2])
        return real_write(fd, data)

    monkeypatch.setattr(os, "write", short_write)
    _begun(ManifestJournal(source / "apm.yml", deploy, _PRIOR, ["./x"]))

    assert [str(path) for path in listed(source)] == [os.path.abspath(manifest_record_path(deploy))]


def test_a_torn_marker_tail_never_hides_the_next_record_from_its_readers(
    tmp_path: Path, monkeypatch
):
    """A kill mid-write left S's marker ending in an unterminated line. The next
    ``apm install --root D`` from S appends its record's line after it and is killed too,
    tearing its record, so only the marker ties it to S. S's readers still stop on it:
    the torn tail never swallows the line, and a torn record reads as unfinished."""
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.manifest_journal import forget_invocation_state
    from apm_cli.install.unfinished_install import unfinished_install_advice

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    source, deploy = tmp_path / "S", tmp_path / "D"
    source.mkdir()
    deploy.mkdir()
    _marker(source).parent.mkdir()
    _marker(source).write_text(str(tmp_path / "home" / "install-snapshots" / "manifest-0a"))
    killed = ManifestJournal(source / "apm.yml", deploy, None, ["./x"])
    killed.publish("name: s\nversion: 1.0.0\ndependencies:\n  apm: [./x]\n")
    killed.path.write_bytes(b"{not json\n")  # the second kill tore the record
    forget_invocation_state()

    stopped = unfinished_install_advice(InstallScope.PROJECT, source, stops=True)

    assert stopped is not None and str(killed.path) in stopped, stopped


def test_a_listed_record_declaring_another_workspace_than_its_name_stops_the_readers(
    tmp_path: Path, monkeypatch
):
    """#6649 review (unfinished_marker.py:220): S's marker lists D's record, but the bytes
    there declare workspace E. Replay from D refuses it, so S's readers stop on it as a
    refusal (never torn, never set aside) instead of looking for E's record and going on."""
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.manifest_journal import forget_invocation_state, manifest_record_path
    from apm_cli.install.unfinished_install import unfinished_install_advice
    from apm_cli.install.unfinished_marker import TORN, listed_records

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    source, deploy, other = tmp_path / "S", tmp_path / "D", tmp_path / "E"
    for folder in (source, deploy, other):
        folder.mkdir()
    killed = ManifestJournal(source / "apm.yml", other, None, ["./x"])
    killed.publish("name: s\nversion: 1.0.0\ndependencies:\n  apm: [./x]\n")
    misplaced = manifest_record_path(deploy)
    misplaced.write_bytes(killed.path.read_bytes())
    killed.path.unlink()
    _marker(source).write_text(f"\n{os.path.abspath(misplaced)}\n")
    forget_invocation_state()

    stopped = unfinished_install_advice(InstallScope.PROJECT, source, stops=True)
    [(listed, exc)] = listed_records(source)

    assert stopped is not None and str(misplaced) in stopped, stopped
    assert str(listed) == os.path.abspath(misplaced)
    assert exc is not None and not isinstance(exc, TORN), exc


@pytest.mark.skipif(os.name == "nt", reason="Windows has no directory handle to flush")
def test_every_folder_the_marker_creates_is_flushed_in_its_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from apm_cli.install.unfinished_marker import mark

    opened: dict[int, str] = {}
    flushed: list[str] = []
    real_open, real_fsync = os.open, os.fsync

    def recording_open(path, *args, **kwargs):
        fd = real_open(path, *args, **kwargs)
        folder = kwargs.get("dir_fd")  # a name opened in a held folder (#6649)
        opened[fd] = os.path.abspath(path if folder is None else os.path.join(opened[folder], path))
        return fd

    def recording_fsync(fd):
        flushed.append(opened.get(fd, "?"))
        return real_fsync(fd)

    monkeypatch.setattr(os, "open", recording_open)
    monkeypatch.setattr(os, "fsync", recording_fsync)
    workspace = tmp_path / "a" / "b"

    mark(workspace)

    modules = workspace / "apm_modules"
    assert flushed == [
        str(tmp_path),
        str(tmp_path / "a"),
        str(workspace),
        str(modules / MARKER),
        str(modules),
    ]


def test_another_projects_abandoned_store_never_keeps_this_projects_marker(
    workspace: Path, tmp_path: Path
):
    other = tmp_path / "other"
    other.mkdir()
    _deploy(other, tmp_path / "home")  # left behind, never settled

    ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, ["./x"]).discard()

    assert not _marker(workspace).exists()
    assert _marker(other).is_file()


def test_a_record_naming_the_apm_yml_keeps_its_folders_marker(tmp_path: Path, monkeypatch):
    """Two ``--root`` installs from S: D2's settles while D1's record still names
    S/apm.yml, so S stays marked until D1's settles too."""
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    source = tmp_path / "S"
    source.mkdir()
    (source / "apm.yml").write_bytes(_PRIOR)
    first, second = tmp_path / "D1", tmp_path / "D2"
    first.mkdir()
    second.mkdir()
    killed = _begun(ManifestJournal(source / "apm.yml", first, _PRIOR, ["./x"]))

    _begun(ManifestJournal(source / "apm.yml", second, _PRIOR, ["./y"])).discard()
    kept = _marker(source).is_file()
    killed.discard()

    assert kept, "S lost its marker while D1's record still names S/apm.yml"
    assert not _marker(source).exists()


def test_a_root_install_from_a_project_keeps_the_projects_own_unfinished_marker(
    workspace: Path, tmp_path: Path
):
    """An install in S left an unfinished deploy; ``apm install --root D`` from S then
    settles. S keeps its marker: its own store is still there."""
    _deploy(workspace, tmp_path / "home")  # S's interrupted deploy, never settled
    deploy = tmp_path / "D"
    deploy.mkdir()

    ManifestJournal(workspace / "apm.yml", deploy, _PRIOR, ["./x"]).discard()

    assert _marker(workspace).is_file()
    assert not _marker(deploy).exists()


def test_a_settled_deploy_keeps_the_marker_a_root_record_naming_the_apm_yml_needs(
    workspace: Path, tmp_path: Path
):
    """A killed ``apm install --root D`` from S left a record naming S/apm.yml; a bare
    install in S then rolls back its own deploy. S stays marked for D's record."""
    deploy = tmp_path / "D"
    deploy.mkdir()
    _begun(ManifestJournal(workspace / "apm.yml", deploy, _PRIOR, ["./x"]))  # killed: never settles

    _deploy(workspace, tmp_path / "home").discard()

    assert _marker(workspace).is_file()


@pytest.mark.skipif(os.name == "nt", reason="Windows has no directory handle to flush")
def test_a_removed_journal_reaches_disk_before_its_marker_goes(
    workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """#6649 review (unfinished_marker.py:77): after a power loss the marker may be gone
    only if the journal's removal is on disk too, so APM home's journal folder and its
    entry are flushed after the record is unlinked and before the marker is."""
    journal = _begun(ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, ["./x"]))
    home, marker = tmp_path / "home", _marker(workspace)
    opened: dict[int, str] = {}
    events: list[tuple[str, str]] = []
    real_open, real_fsync, real_unlink = os.open, os.fsync, os.unlink

    def recording_open(path, *args, **kwargs):
        fd = real_open(path, *args, **kwargs)
        folder = kwargs.get("dir_fd")  # a name opened in a held folder (#6649)
        opened[fd] = os.path.abspath(path if folder is None else os.path.join(opened[folder], path))
        return fd

    def recording_fsync(fd):
        events.append(("fsync", opened.get(fd, "?")))
        return real_fsync(fd)

    def recording_unlink(path, *args, **kwargs):
        events.append(("unlink", os.path.abspath(path)))
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", recording_open)
    monkeypatch.setattr(os, "fsync", recording_fsync)
    monkeypatch.setattr(os, "unlink", recording_unlink)

    journal.discard()

    record = events.index(("unlink", str(journal.path)))
    gone = events.index(("unlink", str(marker)))
    flushed = {path for kind, path in events[record:gone] if kind == "fsync"}
    assert {str(home / "install-snapshots"), str(home)} & flushed, events
    assert not marker.exists()


def test_a_committed_root_record_replayed_from_its_root_unmarks_its_source(
    workspace: Path, tmp_path: Path
):
    """#6649 review (transaction.py:228): ``apm install --root D`` from S committed its
    lock and died before dropping its record. Replay from D removes the record and
    settles both folders it named, so S's readers stop reading APM home."""
    from unittest.mock import MagicMock

    from apm_cli.install.manifest_journal import replay_abandoned_manifest, settle_marker
    from apm_cli.install.transaction import _committed_lockfile

    deploy = tmp_path / "D"
    deploy.mkdir()
    killed = ManifestJournal(workspace / "apm.yml", deploy, _PRIOR, ["./x"])
    (deploy / "apm.lock.yaml").write_bytes(b"lockfile_version: '1'\n")
    killed.mark_commit(_committed_lockfile(deploy))  # killed before its record went

    replay_abandoned_manifest(deploy, MagicMock(), deploy / "apm.yml")
    settle_marker(deploy, deploy / "apm.yml")  # what the replay's finally runs

    assert not killed.path.exists()
    assert not _marker(deploy).exists()
    assert not _marker(workspace).exists(), "S kept a marker with no journal behind it"


def test_settling_two_marked_folders_lists_the_journal_folder_once(
    workspace: Path, tmp_path: Path, monkeypatch
):
    """#6649 J2 (QL; red at d110d594: one listing per marked folder): ``apm install
    --root D`` from S marks both folders. Once no journal of theirs is left, settling
    clears both markers and lists APM home's journal folder once, not once per folder."""
    from apm_cli.install.manifest_journal import settle_marker

    deploy = tmp_path / "D"
    deploy.mkdir()
    killed = _begun(ManifestJournal(workspace / "apm.yml", deploy, _PRIOR, ["./x"]))
    assert _marker(deploy).is_file() and _marker(workspace).is_file()
    killed.path.unlink()  # its record is gone; the markers are all that is left
    snapshots = tmp_path / "home" / "install-snapshots"
    listed: list[str] = []
    real_scandir = os.scandir

    def counting_scandir(path=".", *args, **kwargs):
        if os.fspath(path) == os.fspath(snapshots):
            listed.append(os.fspath(path))
        return real_scandir(path, *args, **kwargs)

    monkeypatch.setattr(os, "scandir", counting_scandir)
    settle_marker(deploy, workspace / "apm.yml")

    assert not _marker(deploy).exists()
    assert not _marker(workspace).exists()
    assert len(listed) == 1, listed


@pytest.mark.skipif(os.name == "nt", reason="POSIX symbolic link")
def test_a_torn_root_record_stops_a_source_whose_apm_modules_is_linked(tmp_path: Path, monkeypatch):
    """#6649 review (unfinished_marker.py:181; red at 77a4d239: S's readers went on):
    ``apm install --root D`` from S, whose apm_modules is a link, so no marker of S can
    list D's record. Once that record is torn nothing names S/apm.yml any more: S's
    reader fails closed on it. An unlinked S that the record never marked is not
    stopped by another folder's unreadable record."""
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.unfinished_install import unfinished_install_advice

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    source, deploy, shared = tmp_path / "S", tmp_path / "D", tmp_path / "shared"
    for folder in (source, deploy, shared):
        folder.mkdir()
    (source / "apm.yml").write_bytes(_PRIOR)
    record = manifest_record_path(deploy)
    record.parent.mkdir(parents=True)
    record.write_bytes(b"{")  # the kill tore D's record
    (source / "apm_modules").mkdir()

    assert unfinished_install_advice(InstallScope.PROJECT, source, stops=True) is None
    (source / "apm_modules").rmdir()
    (source / "apm_modules").symlink_to(shared, target_is_directory=True)

    advice = unfinished_install_advice(InstallScope.PROJECT, source, stops=True)

    assert advice is not None and str(record) in advice, advice
    assert record.read_bytes() == b"{"


def test_a_linked_apm_yml_marks_and_settles_the_folder_it_names(tmp_path: Path, monkeypatch):
    """#6649 review (manifest_journal.py:313): S/apm.yml links to T/apm.yml, so an install
    in S publishes T's file. T is marked before the record, and unmarked by the identity
    the install recorded, even after the link moves elsewhere."""
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    source, target, later = tmp_path / "S", tmp_path / "T", tmp_path / "U"
    for folder in (source, target, later):
        folder.mkdir()
    (target / "apm.yml").write_bytes(_PRIOR)
    (later / "apm.yml").write_bytes(_PRIOR)
    (source / "apm.yml").symlink_to(target / "apm.yml")
    journal = _begun(ManifestJournal(source / "apm.yml", source, _PRIOR, ["./x"]))
    marked = _marker(target).is_file()

    (source / "apm.yml").unlink()
    (source / "apm.yml").symlink_to(later / "apm.yml")
    journal.discard()

    assert marked, "T's readers would skip the journal of the apm.yml they read"
    assert not _marker(target).exists()
    assert not _marker(later).exists()


def test_a_torn_root_record_stops_its_source_readers_and_its_source_install_sets_it_aside(
    tmp_path: Path, monkeypatch
):
    """#6649 review (manifest_journal.py:83): a bootstrap `apm install --root D` from S was
    killed and its record, keyed by D, is torn, so nothing in it names S/apm.yml. S's
    readers still stop on it, and `apm install` in S sets it aside and unmarks S."""
    from unittest.mock import MagicMock

    from apm_cli.core.scope import InstallScope
    from apm_cli.install.manifest_journal import (
        forget_invocation_state,
        replay_abandoned_manifest,
        settle_marker,
    )
    from apm_cli.install.unfinished_install import unfinished_install_advice

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    source, deploy = tmp_path / "S", tmp_path / "D"
    source.mkdir()
    deploy.mkdir()
    killed = ManifestJournal(source / "apm.yml", deploy, None, ["./x"])
    killed.publish("name: s\nversion: 1.0.0\ndependencies:\n  apm: [./x]\n")
    killed.path.write_bytes(b"{not json\n")  # the kill tore the record
    forget_invocation_state()

    stopped = unfinished_install_advice(InstallScope.PROJECT, source, stops=True)
    replay_abandoned_manifest(source, MagicMock(), source / "apm.yml")
    settle_marker(source, source / "apm.yml")

    assert stopped is not None and str(killed.path) in stopped, stopped
    assert not killed.path.exists()
    assert not _marker(source).exists()
    assert unfinished_install_advice(InstallScope.PROJECT, source, stops=True) is None


def _killed_root_add(tmp_path: Path, monkeypatch) -> tuple[Path, Path, ManifestJournal]:
    """A bootstrap `apm install --root D ./x` from S killed before its lock: S is marked
    and its marker lists D's record."""
    from apm_cli.install.manifest_journal import forget_invocation_state

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    source, deploy = tmp_path / "S", tmp_path / "D"
    source.mkdir()
    deploy.mkdir()
    killed = ManifestJournal(source / "apm.yml", deploy, None, ["./x"])
    killed.publish("name: s\nversion: 1.0.0\ndependencies:\n  apm: [./x]\n")
    forget_invocation_state()
    return source, deploy, killed


def test_a_marker_listing_a_file_outside_the_record_store_never_touches_it(
    tmp_path: Path, monkeypatch
):
    """#6649 review (manifest_journal.py:734): the marker is project-local, so what it lists
    is read or set aside only inside APM home's record store; any other file is ignored."""
    from unittest.mock import MagicMock

    from apm_cli.core.scope import InstallScope
    from apm_cli.install.manifest_journal import replay_abandoned_manifest
    from apm_cli.install.unfinished_install import unfinished_install_advice

    source, _deploy, killed = _killed_root_add(tmp_path, monkeypatch)
    killed.discard()
    victim = tmp_path / "notes.txt"
    victim.write_bytes(b"{not json\n")
    (tmp_path / "notes.txt.owner").write_bytes(b"keep\n")
    _marker(source).parent.mkdir(parents=True, exist_ok=True)
    with open(_marker(source), "a", encoding="utf-8") as handle:
        handle.write(f"{victim}\n")

    advice = unfinished_install_advice(InstallScope.PROJECT, source, stops=True)
    replay_abandoned_manifest(source, MagicMock(), source / "apm.yml")

    assert advice is None or str(victim) not in advice
    assert victim.read_bytes() == b"{not json\n"
    assert (tmp_path / "notes.txt.owner").read_bytes() == b"keep\n"
    assert not (tmp_path / "notes.txt.unreadable").exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX symbolic link")
def test_a_marker_that_is_a_link_is_refused_and_its_target_untouched(tmp_path: Path, monkeypatch):
    """#6649 review (unfinished_marker.py:66): a marker path that is a link is never written
    through; the install stops before any journal, and the linked file keeps its bytes."""
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    source, deploy = tmp_path / "S", tmp_path / "D"
    (source / "apm_modules").mkdir(parents=True)
    deploy.mkdir()
    (source / "apm.yml").write_bytes(_PRIOR)
    victim = tmp_path / "victim.txt"
    victim.write_bytes(b"mine\n")
    _marker(source).symlink_to(victim)

    with pytest.raises(OSError):
        _begun(ManifestJournal(source / "apm.yml", deploy, _PRIOR, ["./x"]))

    assert victim.read_bytes() == b"mine\n"
    assert _marker(source).is_symlink()


@pytest.mark.skipif(os.name == "nt", reason="POSIX symbolic link")
def test_a_reader_of_a_linked_apm_yml_finds_the_record_after_the_link_moves(
    tmp_path: Path, monkeypatch
):
    """#6649 review (manifest_journal.py:80): an install published through S/apm.yml -> T and
    died before its lock; S is then relinked to U. T's reader still stops on that record."""
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.locking import release_record_owner
    from apm_cli.install.manifest_journal import forget_invocation_state, publish_staged_manifest
    from apm_cli.install.unfinished_install import unfinished_install_advice

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    source, target, later = tmp_path / "S", tmp_path / "T", tmp_path / "U"
    for folder in (source, target, later):
        folder.mkdir()
    (target / "apm.yml").write_bytes(_PRIOR)
    (later / "apm.yml").write_bytes(_PRIOR)
    (source / "apm.yml").symlink_to(target / "apm.yml")
    killed = ManifestJournal(source / "apm.yml", source, _PRIOR, ["./x"])
    killed.publish(_PRIOR.decode() + "dependencies:\n  apm: [./x]\n")
    publish_staged_manifest(killed)  # apm.yml reached T; the lock never did
    forget_invocation_state()
    release_record_owner(killed.path)  # its process is dead
    (source / "apm.yml").unlink()
    (source / "apm.yml").symlink_to(later / "apm.yml")

    advice = unfinished_install_advice(InstallScope.PROJECT, target, stops=True)

    assert advice is not None and "./x" in advice, advice


@pytest.mark.skipif(os.name == "nt", reason="POSIX symbolic link")
def test_a_linked_apm_yml_s_retry_names_the_folder_the_install_ran_in(tmp_path: Path, monkeypatch):
    """#6649 review (manifest_journal.py:847; red at c46b883c: it said "change to T"):
    S/apm.yml links to T/apm.yml and an install in S died. Its retry runs in S, where the
    package and the lockfile resolve, so a reader in S gets no folder step, and one
    elsewhere is told to change to S, never to the folder the link names."""
    from apm_cli.install.locking import release_record_owner
    from apm_cli.install.manifest_journal import (
        forget_invocation_state,
        publish_staged_manifest,
        unfinished_manifest_advice,
    )

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    source, target, elsewhere = tmp_path / "S", tmp_path / "T", tmp_path / "elsewhere"
    for folder in (source, target, elsewhere):
        folder.mkdir()
    (target / "apm.yml").write_bytes(_PRIOR)
    (source / "apm.yml").symlink_to(target / "apm.yml")
    killed = ManifestJournal(source / "apm.yml", source, _PRIOR, ["./x"])
    killed.publish(_PRIOR.decode() + "dependencies:\n  apm: [./x]\n")
    publish_staged_manifest(killed)
    forget_invocation_state()
    release_record_owner(killed.path)

    monkeypatch.chdir(source)
    here = unfinished_manifest_advice(source)
    monkeypatch.chdir(elsewhere)
    away = unfinished_manifest_advice(source)

    assert here is not None and "Change to" not in here, here
    assert away is not None and f"Change to {os.path.realpath(source)}, then" in away, away
    assert str(target) not in away, away


def test_a_deeply_nested_root_record_stops_its_source_and_keeps_its_marker(
    tmp_path: Path, monkeypatch
):
    """#6649 review (unfinished_marker.py:93): a listed record that cannot be inspected is
    refusal evidence: S's readers stop with the installer's words, and S stays marked."""
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.manifest_journal import settle_marker
    from apm_cli.install.unfinished_install import unfinished_install_advice

    source, _deploy, killed = _killed_root_add(tmp_path, monkeypatch)
    killed.path.write_bytes(b"[" * 200_000)

    advice = unfinished_install_advice(InstallScope.PROJECT, source, stops=True)
    settle_marker(source, source / "apm.yml")

    assert advice is not None and f"delete {killed.path}" in advice, advice
    assert _marker(source).is_file()
    assert killed.path.read_bytes() == b"[" * 200_000


def test_an_owner_file_a_marker_lists_is_never_taken_for_a_record(tmp_path: Path, monkeypatch):
    """#6649 review (manifest_journal.py:94): only the record name shape is a record; an
    owner lock (or a kept copy) next to it is never read, set aside or renamed."""
    from unittest.mock import MagicMock

    from apm_cli.install.manifest_journal import replay_abandoned_manifest

    source, _deploy, killed = _killed_root_add(tmp_path, monkeypatch)
    owner = killed.path.with_name(killed.path.name + ".owner")
    kept = killed.path.with_name(killed.path.name + ".unreadable")
    kept.write_bytes(b"{")
    with open(_marker(source), "a", encoding="utf-8") as handle:
        handle.write(f"{owner}\n{kept}\n")

    def identity(path: Path):  # stat, never a read: Windows locks the owner's bytes
        info = path.stat() if path.exists() else None
        return None if info is None else (info.st_size, info.st_mtime_ns)

    owned = identity(owner)

    replay_abandoned_manifest(source, MagicMock(), source / "apm.yml")

    assert identity(owner) == owned
    assert kept.read_bytes() == b"{"
    assert not owner.with_name(owner.name + ".unreadable").exists()


def test_an_empty_root_record_is_torn_for_its_source(tmp_path: Path, monkeypatch):
    """#6649 review (unfinished_marker.py:106): a listed D record holding `{}` names no
    apm.yml, so it is torn for S: S's readers stop on it, S's install sets it aside."""
    from unittest.mock import MagicMock

    from apm_cli.core.scope import InstallScope
    from apm_cli.install.manifest_journal import replay_abandoned_manifest, settle_marker
    from apm_cli.install.unfinished_install import unfinished_install_advice

    source, _deploy, killed = _killed_root_add(tmp_path, monkeypatch)
    killed.path.write_bytes(b"{}\n")
    logger = MagicMock()

    stopped = unfinished_install_advice(InstallScope.PROJECT, source, stops=True)
    replay_abandoned_manifest(source, logger, source / "apm.yml")
    settle_marker(source, source / "apm.yml")

    assert stopped is not None and "Run 'apm install' to continue." in stopped, stopped
    assert not killed.path.exists()
    assert logger.warning.call_count == 1
    assert not _marker(source).exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX FIFO and symbolic link")
def test_a_fifo_or_link_named_like_a_record_never_blocks_discovery(tmp_path: Path, monkeypatch):
    """#6649 review (manifest_journal.py:79): discovery reads each record as a regular file,
    so a FIFO named like a record never blocks it and a link is never followed; a real
    record is still found."""
    import json
    import threading

    from apm_cli.install.manifest_journal import workspaces_naming

    source, deploy, killed = _killed_root_add(tmp_path, monkeypatch)
    store = killed.path.parent
    fifo = store / f"manifest-{'a' * 32}.json"
    os.mkfifo(fifo)
    outside = tmp_path / "outside.json"
    foreign = {**json.loads(killed.path.read_text(encoding="utf-8")), "workspace": "/E"}
    outside.write_text(json.dumps(foreign), encoding="utf-8")
    (store / f"manifest-{'b' * 32}.json").symlink_to(outside)
    found: list[Path] = []

    scan = threading.Thread(
        target=lambda: found.extend(workspaces_naming(source / "apm.yml")), daemon=True
    )
    scan.start()
    scan.join(timeout=10)
    blocked = scan.is_alive()
    if blocked:  # release the reader the FIFO holds, so the run ends either way
        os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
        scan.join(timeout=10)

    assert not blocked
    assert [os.path.abspath(p) for p in found] == [os.path.abspath(deploy)]


@pytest.mark.skipif(os.name == "nt", reason="POSIX FIFO")
def test_a_fifo_at_the_record_path_is_refused_without_blocking(workspace: Path):
    """#6649 review (manifest_journal.py:79): the workspace's own record is read the same
    way, so a FIFO there is refused with one error instead of hanging the install."""
    import threading
    from unittest.mock import MagicMock

    from apm_cli.install.errors import InstallFailureAlreadyRendered
    from apm_cli.install.journal_modes import private_dir
    from apm_cli.install.manifest_journal import replay_abandoned_manifest

    record = manifest_record_path(workspace)
    private_dir(record.parent)
    os.mkfifo(record)
    logger, raised = MagicMock(), []

    def replay() -> None:
        try:
            replay_abandoned_manifest(workspace, logger, workspace / "apm.yml")
        except InstallFailureAlreadyRendered as exc:
            raised.append(exc)

    run = threading.Thread(target=replay, daemon=True)
    run.start()
    run.join(timeout=10)
    blocked = run.is_alive()
    if blocked:
        os.close(os.open(record, os.O_WRONLY | os.O_NONBLOCK))
        run.join(timeout=10)

    assert not blocked
    assert len(raised) == 1
    assert logger.error.call_count == 1 and str(record) in logger.error.call_args[0][0]
    assert workspace.joinpath("apm.yml").read_bytes() == _PRIOR


@pytest.mark.parametrize("failure", ["nested", "unreadable"])
def test_a_root_record_its_source_cannot_inspect_stops_the_sources_install(
    tmp_path: Path, monkeypatch, failure: str
):
    """#6649 review (manifest_journal.py:742): S's install refuses a listed record it cannot
    inspect (nested too deep, EACCES) with the reader's verdict, never installing over it;
    the record and S's marker stay."""
    import errno
    from unittest.mock import MagicMock

    from apm_cli.core.scope import InstallScope
    from apm_cli.install.errors import InstallFailureAlreadyRendered
    from apm_cli.install.manifest_journal import replay_abandoned_manifest
    from apm_cli.install.unfinished_install import unfinished_install_advice

    source, _deploy, killed = _killed_root_add(tmp_path, monkeypatch)
    before = killed.path.read_bytes()
    if failure == "nested":
        before = b"[" * 200_000
        killed.path.write_bytes(before)
    else:
        real_open = os.open

        def denied(path, flags, *args, **kwargs):
            if os.path.abspath(path) == os.path.abspath(killed.path):
                raise PermissionError(errno.EACCES, "Permission denied", str(path))
            return real_open(path, flags, *args, **kwargs)

        monkeypatch.setattr(os, "open", denied)
    logger = MagicMock()

    advice = unfinished_install_advice(InstallScope.PROJECT, source, stops=True)
    with pytest.raises(InstallFailureAlreadyRendered):
        replay_abandoned_manifest(source, logger, source / "apm.yml")

    assert advice is not None and f"delete {killed.path}" in advice, advice
    assert logger.error.call_count == 1
    assert logger.error.call_args[0][0] == advice
    assert killed.path.read_bytes() == before if failure == "nested" else killed.path.exists()
    assert _marker(source).is_file()


def test_a_root_record_removed_while_it_is_read_is_settled(tmp_path: Path, monkeypatch):
    """#6649 review (unfinished_marker.py:108): a record its --root install removes between
    the existence check and the read is settled, never evidence for a refusal."""
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.unfinished_install import unfinished_install_advice
    from apm_cli.install.unfinished_marker import listed_records

    source, _deploy, killed = _killed_root_add(tmp_path, monkeypatch)
    gone = os.path.abspath(killed.path)
    os.unlink(gone)
    real_lexists = os.path.lexists
    monkeypatch.setattr(os.path, "lexists", lambda p: os.path.abspath(p) == gone or real_lexists(p))

    assert listed_records(source) == []
    assert unfinished_install_advice(InstallScope.PROJECT, source, stops=True) is None


@pytest.mark.skipif(os.name == "nt", reason="POSIX FIFO and symbolic link")
@pytest.mark.parametrize("kind", ["fifo", "link", "unreadable"])
def test_a_refused_record_names_what_it_is_and_the_way_out(
    workspace: Path, tmp_path: Path, monkeypatch, kind: str
):
    """#6649 (QL on 1fcfbeeb): the one [x] a refused record prints reaches the project
    that owns it, so it names the record, what it is, and the way out."""
    import errno
    from unittest.mock import MagicMock

    from apm_cli.install.errors import InstallFailureAlreadyRendered
    from apm_cli.install.journal_modes import private_dir
    from apm_cli.install.manifest_journal import replay_abandoned_manifest

    record = manifest_record_path(workspace)
    private_dir(record.parent)
    outside = tmp_path / "outside.json"
    if kind == "fifo":
        os.mkfifo(record)
        expected = "it is a FIFO"
    elif kind == "link":
        outside.write_text("{}", encoding="utf-8")
        record.symlink_to(outside)
        expected = f"it is a link to {outside}"
    else:
        record.write_text("{}", encoding="utf-8")
        real_open = os.open

        def denied(path, flags, *args, **kwargs):
            if os.path.abspath(path) == os.path.abspath(record):
                raise PermissionError(errno.EACCES, "Permission denied", str(path))
            return real_open(path, flags, *args, **kwargs)

        monkeypatch.setattr(os, "open", denied)
        expected = "Permission denied"
    logger = MagicMock()

    with pytest.raises(InstallFailureAlreadyRendered):
        replay_abandoned_manifest(workspace, logger, workspace / "apm.yml")

    line = logger.error.call_args[0][0]
    assert logger.error.call_count == 1
    assert expected in line and f": {record}." in line, line
    assert f"fix the record's permissions or delete {record}, then" in line, line
    assert "apm " not in line, line


@pytest.mark.parametrize("command", ["install", "list", "audit"])
def test_a_narrow_terminal_keeps_the_refused_records_path_whole(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    """#7519: the path to fix or delete copies as one piece from the installer, a command
    that stops, and audit's report."""
    from click.testing import CliRunner

    from apm_cli.cli import cli
    from apm_cli.install.locking import release_record_owner

    journal = _begun(ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, ["./x"]))
    journal.path.write_bytes(b"[" * 200_000)
    release_record_owner(journal.path)
    monkeypatch.chdir(workspace)
    monkeypatch.setenv("TTY_COMPATIBLE", "1")
    monkeypatch.setenv("COLUMNS", "40")

    result = CliRunner().invoke(cli, [command])

    assert result.exit_code == 1, result.output
    assert f"or delete {journal.path}, then" in result.output, result.output


@pytest.mark.skipif(os.name == "nt", reason="POSIX symbolic link")
@pytest.mark.parametrize(
    ("target", "shown"),
    [
        ("/tmp/x\x1b[31m.json", "/tmp/x?[31m.json"),
        ("a\n[x] forged", "a?[x] forged"),
        ("/tmp/plain-target.json", "/tmp/plain-target.json"),
    ],
)
def test_a_refused_link_record_prints_its_target_as_printable_text(
    workspace: Path, target: str, shown: str
):
    """#6649 (L1, QL on 1de8a87f): a link target is attacker-controlled, so the refusal
    names it as one printable-ASCII line: no terminal escape, no forged [x] line. A plain
    target renders verbatim."""
    from apm_cli.install.journal_modes import private_dir
    from apm_cli.install.unfinished_marker import refused_record

    record = manifest_record_path(workspace)
    private_dir(record.parent)
    record.symlink_to(target)

    line = refused_record(record, OSError("refused"))

    assert all(0x20 <= ord(char) <= 0x7E for char in line), repr(line)
    assert f"it is a link to {shown}): {record}." in line, line


@pytest.mark.parametrize("field", ["version", "format"])
def test_a_root_record_a_newer_apm_wrote_is_refused_and_kept_by_its_source(
    tmp_path: Path, monkeypatch, field: str
):
    """#6649 review (unfinished_marker.py:115): a listed D record with another format or a
    future version was written by an APM this one does not understand, so S's reader and
    S's install refuse it and keep it; only a record naming neither (``{}``) is torn."""
    import json
    from unittest.mock import MagicMock

    from apm_cli.core.scope import InstallScope
    from apm_cli.install.errors import InstallFailureAlreadyRendered
    from apm_cli.install.manifest_journal import replay_abandoned_manifest
    from apm_cli.install.unfinished_install import unfinished_install_advice

    source, _deploy, killed = _killed_root_add(tmp_path, monkeypatch)
    record = json.loads(killed.path.read_text(encoding="utf-8"))
    record[field] = 99 if field == "version" else "apm-manifest-journal-next"
    killed.path.write_text(json.dumps(record), encoding="utf-8")
    before = killed.path.read_bytes()
    logger = MagicMock()

    advice = unfinished_install_advice(InstallScope.PROJECT, source, stops=True)
    with pytest.raises(InstallFailureAlreadyRendered):
        replay_abandoned_manifest(source, logger, source / "apm.yml")

    assert advice is not None and f"{killed.path}: it was written by a newer" in advice, advice
    assert logger.error.call_count == 1 and logger.warning.call_count == 0
    assert killed.path.read_bytes() == before
    assert not killed.path.with_name(killed.path.name + ".unreadable").exists()
    assert _marker(source).is_file()


@pytest.mark.parametrize("where", ["listed", "own"])
def test_a_record_a_newer_apm_wrote_says_to_upgrade(tmp_path: Path, monkeypatch, where: str):
    """#6649 (QL, PGM on :115): the one [x] for a record of a future version names it and
    says, in plain words, to upgrade APM; the reader and the install say the same, for a
    record S's marker lists and for S's own."""
    import json
    from unittest.mock import MagicMock

    from apm_cli.core.scope import InstallScope
    from apm_cli.install.errors import InstallFailureAlreadyRendered
    from apm_cli.install.manifest_journal import replay_abandoned_manifest
    from apm_cli.install.unfinished_install import unfinished_install_advice

    source, deploy, killed = _killed_root_add(tmp_path, monkeypatch)
    path = killed.path
    record = json.loads(path.read_text(encoding="utf-8"))
    if where == "own":  # D's own record, its install dead: D's reader and install replay it
        from apm_cli.install.locking import release_record_owner

        release_record_owner(path)
        source = deploy
    record["version"] = 99
    path.write_text(json.dumps(record), encoding="utf-8")
    logger = MagicMock()

    advice = unfinished_install_advice(InstallScope.PROJECT, source, stops=True)
    with pytest.raises(InstallFailureAlreadyRendered):
        replay_abandoned_manifest(source, logger, source / "apm.yml")

    said = (
        f"{path}: it was written by a newer version of APM; upgrade APM to a release that "
        "reads it, then run the command again."
    )
    assert advice is not None and said in advice, advice
    assert logger.error.call_args[0][0] == advice
    assert "apm " not in advice, advice
    assert json.loads(path.read_text(encoding="utf-8"))["version"] == 99


def test_a_hard_linked_marker_is_refused_and_the_other_file_untouched(tmp_path: Path, monkeypatch):
    """#6649 review (unfinished_marker.py:73): a marker that shares its inode with another
    file passes the link and regular-file checks, so a listed record would be appended to
    that file too. It is refused on the opened descriptor before any write."""
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    source, deploy = tmp_path / "S", tmp_path / "D"
    (source / "apm_modules").mkdir(parents=True)
    deploy.mkdir()
    (source / "apm.yml").write_bytes(_PRIOR)
    victim = tmp_path / "victim.txt"
    victim.write_bytes(b"mine\n")
    os.link(victim, _marker(source))

    with pytest.raises(OSError):
        _begun(ManifestJournal(source / "apm.yml", deploy, _PRIOR, ["./x"]))

    assert victim.read_bytes() == b"mine\n"
    assert not list((tmp_path / "home").glob("install-snapshots/manifest-*.json"))


@pytest.mark.skipif(os.name == "nt", reason="POSIX symbolic link")
def test_an_unreadable_marker_is_refusal_evidence_not_an_empty_one(tmp_path: Path, monkeypatch):
    """#6649 review (unfinished_marker.py:94): only a missing marker lists nothing. One that
    cannot be read (here a link) fails closed: S's reader and install refuse, and the
    torn D record it listed stays."""
    from unittest.mock import MagicMock

    from apm_cli.core.scope import InstallScope
    from apm_cli.install.errors import InstallFailureAlreadyRendered
    from apm_cli.install.manifest_journal import replay_abandoned_manifest
    from apm_cli.install.unfinished_install import unfinished_install_advice

    source, _deploy, killed = _killed_root_add(tmp_path, monkeypatch)
    killed.path.write_bytes(b"{")
    marker = _marker(source)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_bytes(marker.read_bytes())
    marker.unlink()
    marker.symlink_to(elsewhere)

    advice = unfinished_install_advice(InstallScope.PROJECT, source, stops=True)
    with pytest.raises(InstallFailureAlreadyRendered):
        replay_abandoned_manifest(source, MagicMock(), source / "apm.yml")

    assert advice is not None and str(marker) in advice, advice
    assert killed.path.read_bytes() == b"{"
    assert marker.is_symlink()


@pytest.mark.skipif(os.name == "nt", reason="POSIX symbolic link")
def test_a_marker_line_that_climbs_out_through_a_link_is_never_read_or_set_aside(
    tmp_path: Path, monkeypatch
):
    """#6649 review (manifest_journal.py:94): a listed name is accepted only in its canonical
    spelling, so `store/link/../manifest-<key>.json` (lexically in the store, really outside
    it) is never read, set aside or renamed."""
    from unittest.mock import MagicMock

    from apm_cli.install.manifest_journal import replay_abandoned_manifest

    source, _deploy, killed = _killed_root_add(tmp_path, monkeypatch)
    store = killed.path.parent
    inner = tmp_path / "elsewhere" / "inner"
    inner.mkdir(parents=True)
    (store / "link").symlink_to(inner)
    victim = tmp_path / "elsewhere" / f"manifest-{'c' * 32}.json"
    victim.write_bytes(b"{")
    with open(_marker(source), "a", encoding="utf-8") as handle:
        handle.write(f"{store}/link/../{victim.name}\n")

    replay_abandoned_manifest(source, MagicMock(), source / "apm.yml")

    assert victim.read_bytes() == b"{"
    assert not victim.with_name(victim.name + ".unreadable").exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX symbolic link")
def test_settling_a_folder_never_unlinks_another_folders_marker_through_a_link(
    tmp_path: Path, monkeypatch, capsys
):
    """#6649 review (unfinished_marker.py:209): when S/apm_modules links to T/apm_modules,
    settling S leaves T's marker in place; only a marker reached without a link is removed.
    QL class B: a linked apm_modules is skipped silently, never acted on through the link."""
    from apm_cli.install.unfinished_marker import clear

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    source, other = tmp_path / "S", tmp_path / "T"
    (other / "apm_modules").mkdir(parents=True)
    source.mkdir()
    _marker(other).write_text("", encoding="utf-8")
    (source / "apm_modules").symlink_to(other / "apm_modules")

    clear(source, lambda: False)
    kept = _marker(other).exists()
    said = capsys.readouterr()
    clear(other, lambda: False)

    assert kept
    assert "[x]" not in said.out + said.err
    assert not _marker(other).exists()


def test_a_marker_line_with_a_doubled_separator_is_never_read_or_set_aside(
    tmp_path: Path, monkeypatch
):
    """#6649 review (manifest_journal.py:94, QL): only the exact canonical spelling of a
    record is accepted; `store//manifest-<key>.json` is refused and its file left as is."""
    from unittest.mock import MagicMock

    from apm_cli.install.manifest_journal import replay_abandoned_manifest

    source, _deploy, killed = _killed_root_add(tmp_path, monkeypatch)
    torn = killed.path.with_name(f"manifest-{'d' * 32}.json")
    torn.write_bytes(b"{")
    with open(_marker(source), "a", encoding="utf-8") as handle:
        handle.write(f"{torn.parent}//{torn.name}\n")

    replay_abandoned_manifest(source, MagicMock(), source / "apm.yml")

    assert torn.read_bytes() == b"{"


@pytest.mark.skipif(os.name == "nt", reason="POSIX symbolic link")
def test_a_record_store_swapped_for_a_link_is_never_renamed_into(tmp_path: Path, monkeypatch):
    """#6649 (QL on f10abfd7): the set-aside renames by name in the store folder opened
    without following a link, so a store swapped for a link to an outside folder is
    refused with the reader's [x] and the outside entry stays where it is."""
    from unittest.mock import MagicMock

    from apm_cli.install.errors import InstallFailureAlreadyRendered
    from apm_cli.install.manifest_journal import replay_abandoned_manifest

    source, _deploy, killed = _killed_root_add(tmp_path, monkeypatch)
    killed.path.write_bytes(b"{")
    store = killed.path.parent
    outside = tmp_path / "outside-store"
    store.rename(outside)
    store.symlink_to(outside)
    logger = MagicMock()

    with pytest.raises(InstallFailureAlreadyRendered):
        replay_abandoned_manifest(source, logger, source / "apm.yml")

    assert (outside / killed.path.name).read_bytes() == b"{"
    assert not list(outside.glob("*.unreadable*"))
    assert logger.error.call_count == 1 and str(killed.path) in logger.error.call_args[0][0]


_AS_USER = pytest.mark.skipif(
    os.name == "nt" or getattr(os, "geteuid", lambda: 0)() == 0,
    reason="POSIX permissions, as a non-root user",
)


@_AS_USER
def test_an_unsearchable_record_store_is_evidence_and_keeps_the_marker(tmp_path: Path, monkeypatch):
    """#6649 review (unfinished_marker.py:37 sibling): a record whose store cannot be
    searched is never read as absent: the marker keeps listing it as evidence, and
    settling the folder keeps its marker."""
    from apm_cli.install.manifest_journal import settle_marker
    from apm_cli.install.unfinished_marker import listed_records

    source, _deploy, killed = _killed_root_add(tmp_path, monkeypatch)
    store = killed.path.parent
    store.chmod(0)
    try:
        found = listed_records(source)
        settle_marker(source, source / "apm.yml")
        kept = _marker(source).exists()
    finally:
        store.chmod(0o700)

    assert [path for path, _ in found] == [killed.path]
    assert isinstance(found[0][1], PermissionError)
    assert kept


@pytest.mark.skipif(os.name == "nt", reason="POSIX symbolic link")
def test_an_apm_modules_swapped_for_a_link_while_marking_is_never_written_through(
    tmp_path: Path, monkeypatch
):
    """#6649 review (unfinished_marker.py:70): the marker is opened by name in the
    apm_modules folder held open without following a link, so a folder swapped for a
    link after the link check never gets the marker (or a record line) written in."""
    from apm_cli.install.unfinished_marker import mark

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    workspace, victim = tmp_path / "S", tmp_path / "victim"
    (workspace / "apm_modules").mkdir(parents=True)
    victim.mkdir()
    real_open = os.open

    def swap_then_open(path, flags, *args, **kwargs):
        if str(path).endswith(MARKER) and flags & os.O_CREAT:
            (workspace / "apm_modules").rename(workspace / "apm_modules.real")
            (workspace / "apm_modules").symlink_to(victim)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", swap_then_open)
    with contextlib.suppress(OSError):
        mark(workspace, tmp_path / "home" / "install-snapshots" / f"manifest-{'e' * 32}.json")

    assert not (victim / MARKER).exists()


@_AS_USER
def test_an_unsearchable_deploy_store_stays_unfinished_evidence(workspace: Path, tmp_path: Path):
    """#6649 review (deploy_replay_state.py:587): a killed install's deploy store that
    cannot be searched is never read as having no journal: it stays unfinished evidence
    for the gate, as one whose journal cannot be read does."""
    from apm_cli.install.deploy_replay_state import unfinished_deploy

    store = Path(_deploy(workspace, tmp_path / "home").store)
    store.chmod(0)
    try:
        left = unfinished_deploy(store.parent, workspace, workspace)
    finally:
        store.chmod(0o700)

    assert left == [store]


@_AS_USER
def test_an_unlistable_snapshots_folder_is_unfinished_evidence(workspace: Path, tmp_path: Path):
    """#6649 review (deploy_replay_state.py:581): a snapshots folder that can be searched
    but not listed (mode 0300) hides every deploy store from a glob, which yields nothing.
    Only a missing folder holds no journal; one that cannot be listed is unfinished
    evidence, so the gate never reads the half-applied project as finished."""
    from apm_cli.install.deploy_replay_state import unfinished_deploy

    store = Path(_deploy(workspace, tmp_path / "home").store)
    store.parent.chmod(0o300)
    try:
        left = unfinished_deploy(store.parent, workspace, workspace)
    finally:
        store.parent.chmod(0o700)

    assert left == [store.parent]
    assert unfinished_deploy(tmp_path / "missing", workspace, workspace) == []


@_AS_USER
def test_a_snapshots_folder_whose_stores_cannot_be_inspected_keeps_the_marker(
    workspace: Path, tmp_path: Path
):
    """#6649 review (journal_modes.py:762; red at 457eeb48: the marker was removed): a
    snapshots folder that lists (mode 0600) but whose stores cannot be inspected may
    still hold this workspace's deploy journal. Settling keeps the marker, so readers
    stop instead of reading past it."""
    from apm_cli.install.manifest_journal import settle_marker

    store = Path(_deploy(workspace, tmp_path / "home").store)
    marker = _marker(workspace)
    assert marker.is_file()
    store.parent.chmod(0o600)  # listable, but no entry in it can be inspected
    try:
        settle_marker(workspace, workspace / "apm.yml")
    finally:
        store.parent.chmod(0o700)

    assert marker.is_file(), "a store that could not be inspected was read as gone"


@pytest.mark.skipif(os.name == "nt", reason="POSIX symbolic link")
def test_a_marker_link_is_refused_where_no_folder_handle_exists(tmp_path: Path, monkeypatch):
    """#6649 review (unfinished_marker.py:77): where neither O_NOFOLLOW nor dir_fd exists
    (Windows), the marker is opened by path, so a marker that is a link to a singly linked
    regular file passed every descriptor check and the record was appended to that file.
    The fallback refuses a link or junction at the marker before opening it, and checks
    the opened file is the one it checked. Emulated at the os boundary."""
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)
    monkeypatch.setattr(os, "supports_dir_fd", set())
    source, deploy = tmp_path / "S", tmp_path / "D"
    (source / "apm_modules").mkdir(parents=True)
    deploy.mkdir()
    (source / "apm.yml").write_bytes(_PRIOR)
    victim = tmp_path / "victim.txt"
    victim.write_bytes(b"mine\n")
    _marker(source).symlink_to(victim)

    with pytest.raises(OSError):
        _begun(ManifestJournal(source / "apm.yml", deploy, _PRIOR, ["./x"]))

    assert victim.read_bytes() == b"mine\n"
    assert _marker(source).is_symlink()


@_AS_USER
def test_an_unlistable_record_store_never_reads_as_naming_no_workspace(tmp_path: Path, monkeypatch):
    """#6649 class sweep of deploy_replay_state.py:581: the record store listing that finds
    --root records naming an apm.yml glob-read an unlistable store as empty. It now raises
    for the reader gate, and settling a marker counts it as evidence the marker keeps."""
    from apm_cli.install.manifest_journal import workspaces_naming

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    store = manifest_record_path(tmp_path / "S").parent
    store.mkdir(parents=True)
    store.chmod(0o300)
    try:
        with pytest.raises(PermissionError):
            workspaces_naming(tmp_path / "S" / "apm.yml")
        kept = workspaces_naming(tmp_path / "S" / "apm.yml", unlistable=[tmp_path / "S"])
    finally:
        store.chmod(0o700)

    assert kept == [tmp_path / "S"]
    assert workspaces_naming(tmp_path / "S" / "apm.yml") == []


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_linked_apm_modules_is_never_written_through_and_counts_as_marked(
    workspace: Path, tmp_path: Path
) -> None:
    """QL #6649 class B: apm_modules -> a shared store is never written through, yet both
    projects that share it count as marked, so their readers take the full check."""
    from apm_cli.install import unfinished_marker

    store = tmp_path / "store"
    store.mkdir()
    (workspace / "apm_modules").symlink_to(store, target_is_directory=True)
    other = tmp_path / "other"
    other.mkdir()
    (other / "apm_modules").symlink_to(store, target_is_directory=True)

    unfinished_marker.mark(workspace)

    assert sorted(store.iterdir()) == []
    assert unfinished_marker.marked(workspace) and unfinished_marker.marked(other)
    assert unfinished_marker.listed_records(workspace) == []
    unfinished_marker.clear(workspace, lambda: False)
    assert (workspace / "apm_modules").is_symlink() and sorted(store.iterdir()) == []


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_looping_apm_modules_lists_no_unreadable_record(workspace: Path) -> None:
    """A looping apm_modules is linked: marked, with no 'record APM cannot read' (#6649)."""
    from apm_cli.install import unfinished_marker

    (workspace / "apm_modules").symlink_to(workspace / "apm_modules")

    assert unfinished_marker.marked(workspace)
    assert unfinished_marker.listed_records(workspace) == []


@pytest.mark.skipif(os.name == "nt", reason="a directory unlink error differs on Windows")
def test_a_marker_that_cannot_be_removed_is_named_once(workspace: Path, capsys) -> None:
    """Both journals of one install settle through clear(): the [x] is printed once (I9)."""
    from apm_cli.install import unfinished_marker

    _marker(workspace).mkdir(parents=True)  # a folder where the marker file belongs

    unfinished_marker.clear(workspace, lambda: False)
    unfinished_marker.clear(workspace, lambda: False)

    printed = capsys.readouterr()
    assert (printed.out + printed.err).count("APM left the install marker") == 1


def test_an_attempt_that_names_no_write_leaves_no_marker_and_no_record(workspace: Path) -> None:
    """QL J1 (#6649): an install that never names an apm.yml write journals nothing, so a
    no-op leaves no marker, no record and no apm_modules folder it made."""
    journal = ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, ["./x"])

    assert not _marker(workspace).exists()
    assert not manifest_record_path(workspace).exists()
    journal.discard()
    assert not (workspace / "apm_modules").exists()


def test_settling_under_another_apm_home_keeps_the_marker_a_killed_install_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """#6342 review (QL: a safety-gate bypass): an install killed under APM home A leaves
    its record in A. An install of the same project under home B settles only B's
    journals: the marker stays while A's entry is in it, so A's readers stay gated; A's
    own settle then clears it."""
    from apm_cli.core.scope import workspace_marked
    from apm_cli.install.manifest_journal import forget_invocation_state

    root = tmp_path / "project"
    root.mkdir()
    (root / "apm.yml").write_bytes(_PRIOR)
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home-a"))
    killed = _begun(ManifestJournal(root / "apm.yml", root, _PRIOR, ["./x"]))  # never settles
    assert manifest_record_path(root).is_file()
    forget_invocation_state()

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home-b"))
    ManifestJournal(root / "apm.yml", root, _PRIOR, ["./y"]).discard()
    forget_invocation_state()

    assert workspace_marked(root), "home B's settle removed the marker home A still needs"
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home-a"))
    assert manifest_record_path(root).is_file()
    killed.discard()  # home A settles: no home is left, so the marker goes
    assert not workspace_marked(root)


@pytest.mark.skipif(os.name == "nt", reason="POSIX FIFO")
def test_a_fifo_planted_as_the_marker_is_refused_without_hanging_the_install(workspace: Path):
    """#6342 review (unfinished_marker.py:56, security): a FIFO at the marker path never
    blocks mark(), which runs under the lifecycle lock: it is opened without blocking
    and refused as no regular file."""
    import threading

    from apm_cli.install.unfinished_marker import mark

    _marker(workspace).parent.mkdir(parents=True)
    os.mkfifo(_marker(workspace))
    outcome: list[BaseException | None] = []

    def run() -> None:
        try:
            mark(workspace)
            outcome.append(None)
        except BaseException as exc:
            outcome.append(exc)

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(timeout=10)
    if worker.is_alive():  # release the blocked open so the run ends either way
        fd = os.open(_marker(workspace), os.O_RDONLY | os.O_NONBLOCK)
        os.close(fd)
        worker.join(timeout=10)
        pytest.fail("mark() blocked on a FIFO planted as the marker")
    assert isinstance(outcome[0], OSError), outcome


@pytest.mark.parametrize("shape", ["bytes", "records"])
def test_an_oversized_marker_is_refusal_evidence_never_read_whole(workspace: Path, shape: str):
    """#6342 review (unfinished_marker.py:195): a marker past its byte or record bound is
    read no further and refuses the reader, never listing nothing."""
    from apm_cli.install.manifest_journal import _record_path
    from apm_cli.install.unfinished_marker import (
        MARKER_BYTES,
        MARKER_RECORDS,
        listed_records,
    )

    _marker(workspace).parent.mkdir(parents=True)
    store = _record_path(workspace).parent
    if shape == "bytes":
        _marker(workspace).write_bytes(b"x" * (MARKER_BYTES + 1))
    else:
        # Spelled as mark() writes a record line (os.path.abspath, native separators): a
        # "/"-joined line is not a canonical record name on Windows, so none would count.
        lines = [
            os.path.abspath(store / f"{_record_path(workspace).name[:-37]}{n:032x}.json")
            for n in range(MARKER_RECORDS + 1)
        ]
        _marker(workspace).write_text("\n".join(lines) + "\n", encoding="utf-8")
        assert len(lines[0]) < MARKER_BYTES // (MARKER_RECORDS + 1)

    found = listed_records(workspace)

    assert [path for path, _ in found] == [_marker(workspace)], found
    assert isinstance(found[0][1], OSError), found


def test_a_second_mark_in_one_run_keeps_an_apm_modules_the_user_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#7283 review: both journals of one install mark the workspace (#6383). The
    second mark reads the first one's marker; it is this run's own, never a stopped
    run's, so an empty ``apm_modules`` the user made before the install survives."""
    from apm_cli.install import unfinished_marker

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    workspace = tmp_path / "project"
    (workspace / "apm_modules").mkdir(parents=True)

    unfinished_marker.mark(workspace)
    unfinished_marker.mark(workspace)
    unfinished_marker.clear(workspace, lambda: False)

    assert (workspace / "apm_modules").is_dir()
    assert not (workspace / "apm_modules" / MARKER).exists()
