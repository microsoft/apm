"""Hardening of the manifest record a killed ``apm install <package>`` leaves (#5454)."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import stat
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from apm_cli.core.invocation_memo import invocation_scope
from apm_cli.install.errors import InstallFailureAlreadyRendered
from apm_cli.install.manifest_journal import (
    ManifestJournal,
    publish_staged_manifest,
    replay_abandoned_manifest,
    restore_manifest_from_snapshot,
    shell_words,
)
from apm_cli.install.manifest_restore import drop_staged_manifest
from apm_cli.utils.yaml_io import sealed_bytes

pytestmark = [
    pytest.mark.component,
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


def _served(path: Path) -> bytes:
    """apm.yml as this command reads it: staged until the commit point (#6383), else disk."""
    staged = sealed_bytes(path)
    return staged if staged is not None else path.read_bytes()


def _killed_add(workspace: Path, packages: list[str]) -> ManifestJournal:
    """A record as a process killed after it wrote apm.yml leaves it."""
    journal = ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, packages)
    journal.expect((_PRIOR + b"dependencies:\n  apm: [./x]\n").decode())
    (workspace / "apm.yml").write_bytes(_PRIOR + b"dependencies:\n  apm: [./x]\n")
    return journal


def test_a_record_naming_another_file_is_refused_and_nothing_is_written(
    workspace: Path,
) -> None:
    journal = _killed_add(workspace, ["./x"])
    victim = workspace / "notes.txt"
    victim.write_bytes(b"user data\n")
    record = json.loads(journal.path.read_text(encoding="utf-8"))
    record["manifest"] = str(victim)
    journal.path.write_text(json.dumps(record), encoding="utf-8")
    logger = MagicMock()

    with pytest.raises(InstallFailureAlreadyRendered):
        replay_abandoned_manifest(workspace, logger, workspace / "apm.yml")

    assert victim.read_bytes() == b"user data\n"
    message = logger.error.call_args.args[0]
    assert "other than an apm.yml" in message
    assert f"delete {journal.path}" in message


def test_control_and_ansi_bytes_in_a_recorded_package_never_reach_the_terminal(
    workspace: Path,
) -> None:
    _killed_add(workspace, ["./x\x1b[31mred\x07"])
    logger = MagicMock()

    replay_abandoned_manifest(workspace, logger, workspace / "apm.yml")

    assert (workspace / "apm.yml").read_bytes() == _PRIOR
    message = logger.warning.call_args.args[0]
    assert all(0x20 <= ord(char) < 0x7F for char in message), repr(message)
    assert "./x?[31mred?" in message


def test_an_apm_yml_back_at_its_prior_bytes_stops_readers_and_replay_keeps_it(
    workspace: Path,
) -> None:
    """#6649 G1 (red at abb8d074: no advice, so apm compile wrote into the half-applied
    project): apm.yml at the record's prior bytes is the killed add's staged publish, or
    a user's revert. A reader stops on both; install replay keeps exactly those bytes."""
    from apm_cli.install.manifest_journal import unfinished_manifest_advice

    manifest = workspace / "apm.yml"
    added = (_PRIOR + b"dependencies:\n  apm: [./x]\n").decode()

    def staged_publish() -> None:  # killed before its publish reached disk
        ManifestJournal(manifest, workspace, _PRIOR, ["./x"]).expect(added)

    def user_revert() -> None:  # published, killed, then the user put the prior bytes back
        _killed_add(workspace, ["./x"])
        manifest.write_bytes(_PRIOR)

    for left_by in (staged_publish, user_revert):
        left_by()
        assert manifest.read_bytes() == _PRIOR
        advice = unfinished_manifest_advice(workspace)
        assert advice is not None, left_by.__name__
        assert (
            "left its record, so this command stopped without reading it; nothing was lost"
            in advice
        )
        assert "apm install ./x" in advice
        logger = MagicMock()
        replay_abandoned_manifest(workspace, logger, manifest)
        assert manifest.read_bytes() == _PRIOR  # replay's outcome is the bytes on disk
        assert "kept its bytes from before that install" in logger.warning.call_args.args[0]
        assert unfinished_manifest_advice(workspace) is None  # replayed: readers go on


def test_a_lockfile_write_that_fails_after_its_commit_was_named_still_restores(
    workspace: Path,
) -> None:
    """#6649 G2 (QL): replay trusts a record's named commit only while that lockfile is
    on disk. A record naming a lockfile that never landed still has its prior ``lock``
    on disk, so replay restores apm.yml."""
    from apm_cli.install.deploy_snapshot import lockfile_identity

    manifest = workspace / "apm.yml"
    journal = _killed_add(workspace, ["./x"])
    journal.mark_commit(lockfile_identity("lockfile_version: '1'\ndependencies: []\n"))
    assert json.loads(journal.path.read_text(encoding="utf-8"))["commit"] is not None
    assert not (workspace / "apm.lock.yaml").exists()  # the write failed

    replay_abandoned_manifest(workspace, MagicMock(), manifest)

    assert manifest.read_bytes() == _PRIOR
    assert not journal.path.exists()


def test_a_kill_between_publication_and_seal_still_restores(workspace: Path) -> None:
    """The writer names its bytes before it publishes them; no seal is needed (#5454)."""
    journal = ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, ["./x"])
    text = "name: proj\nversion: 1.0.0\ndependencies:\n  apm: [./x]\n"
    journal.publish(text)  # killed here, before any seal
    logger = MagicMock()

    replay_abandoned_manifest(workspace, logger, workspace / "apm.yml")

    assert (workspace / "apm.yml").read_bytes() == _PRIOR
    assert not journal.path.exists()
    assert "Run 'apm install ./x' to add it again." in logger.warning.call_args.args[0]


def test_a_killed_lockfile_migration_still_restores(workspace: Path) -> None:
    """A legacy-only apm.lock the killed install renamed is the lock it found."""
    (workspace / "apm.lock").write_text("lockfile_version: '1'\ndependencies: []\n", "utf-8")
    _killed_add(workspace, ["./x"])
    (workspace / "apm.lock").rename(workspace / "apm.lock.yaml")
    logger = MagicMock()

    replay_abandoned_manifest(workspace, logger, workspace / "apm.yml")

    assert (workspace / "apm.yml").read_bytes() == _PRIOR


@pytest.mark.parametrize(
    ("options", "retry", "kept"),
    [
        ((["--global"], []), "apm install --global ./x", "apm install --global"),
        ((["--dev"], []), "apm install --dev ./x", "apm install"),
    ],
    ids=["global", "dev"],
)
def test_the_advice_repeats_the_interrupted_command_exactly(
    workspace: Path, options: tuple[list[str], list[str]], retry: str, kept: str
) -> None:
    journal = _begun(ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, ["./x"], options))
    journal.expect((_PRIOR + b"dependencies:\n  apm: [./x]\n").decode())
    (workspace / "apm.yml").write_bytes(_PRIOR + b"dependencies:\n  apm: [./x]\n")
    logger = MagicMock()
    replay_abandoned_manifest(workspace, logger, workspace / "apm.yml")
    assert (workspace / "apm.yml").read_bytes() == _PRIOR
    assert not journal.path.exists()
    assert f"Run '{retry}' to add it again." in logger.warning.call_args.args[0]

    journal = _begun(ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, ["./x"], options))
    (workspace / "apm.yml").write_bytes(b"# hand edit\n")
    replay_abandoned_manifest(workspace, logger, workspace / "apm.yml")
    assert (workspace / "apm.yml").read_bytes() == b"# hand edit\n"
    assert not journal.path.exists()
    assert f"Run '{kept}' to lock what apm.yml declares." in logger.warning.call_args.args[0]


def test_a_root_record_restores_its_source_manifest_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``--root``: the lockfile workspace is the deploy root, the manifest the source."""
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    source, deploy = tmp_path / "source", tmp_path / "deploy"
    source.mkdir()
    deploy.mkdir()
    (source / "apm.yml").write_bytes(_PRIOR)
    journal = ManifestJournal(source / "apm.yml", deploy, _PRIOR, ["./x"])
    journal.expect((_PRIOR + b"dependencies:\n  apm: [./x]\n").decode())
    (source / "apm.yml").write_bytes(_PRIOR + b"dependencies:\n  apm: [./x]\n")

    with pytest.raises(InstallFailureAlreadyRendered):
        replay_abandoned_manifest(deploy, MagicMock(), tmp_path / "other" / "apm.yml")
    assert journal.path.exists(), "another source's command replayed this record"

    replay_abandoned_manifest(deploy, MagicMock(), source / "apm.yml")
    assert (source / "apm.yml").read_bytes() == _PRIOR
    assert not journal.path.exists()


def test_a_record_naming_another_apm_yml_never_writes_it(workspace: Path, tmp_path: Path) -> None:
    """The record's own path is never trusted: only the command's apm.yml is restored."""
    journal = _killed_add(workspace, ["./x"])
    victim = tmp_path / "elsewhere" / "apm.yml"
    victim.parent.mkdir()
    victim.write_bytes(b"name: theirs\n")
    record = json.loads(journal.path.read_text(encoding="utf-8"))
    record["manifest"] = str(victim)
    journal.path.write_text(json.dumps(record), encoding="utf-8")
    ours = (workspace / "apm.yml").read_bytes()

    with pytest.raises(TypeError):  # no caller may replay without naming its manifest
        replay_abandoned_manifest(workspace, MagicMock())  # type: ignore[call-arg]
    with pytest.raises(InstallFailureAlreadyRendered):
        replay_abandoned_manifest(workspace, MagicMock(), workspace / "apm.yml")

    assert victim.read_bytes() == b"name: theirs\n"
    assert (workspace / "apm.yml").read_bytes() == ours


def test_a_record_from_another_source_refuses_and_names_that_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fail closed: a second source sharing the --root workspace never replaces the record."""
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    source, deploy = tmp_path / "source-a", tmp_path / "deploy"
    source.mkdir()
    deploy.mkdir()
    (source / "apm.yml").write_bytes(_PRIOR)
    journal = ManifestJournal(
        source / "apm.yml", deploy, _PRIOR, ["./x"], (["--root", str(deploy)], [])
    )
    journal.publish(_PRIOR.decode() + "dependencies:\n  apm: [./x]\n")
    logger = MagicMock()

    with pytest.raises(InstallFailureAlreadyRendered):
        replay_abandoned_manifest(deploy, logger, tmp_path / "source-b" / "apm.yml")

    assert journal.path.exists()
    message = logger.error.call_args.args[0]
    # The command is quoted for this platform's shell (a Windows path keeps its backslashes).
    root = shell_words(["--root", str(deploy)])
    assert f"'apm install {root} ./x' from {source} is still pending" in message
    assert f"Change to {source}, then run 'apm install {root}'" in message


def _other_source_record(tmp_path: Path) -> tuple[ManifestJournal, Path, Path]:
    """Source A's add into the --root workspace *deploy*, killed after it wrote apm.yml."""
    source, deploy = tmp_path / "source-a", tmp_path / "deploy"
    source.mkdir()
    deploy.mkdir()
    (deploy / "apm.lock.yaml").write_text("lockfile_version: '1'\ndependencies: []\n", "utf-8")
    (source / "apm.yml").write_bytes(_PRIOR)
    journal = ManifestJournal(
        source / "apm.yml", deploy, _PRIOR, ["./x"], (["--root", str(deploy)], [])
    )
    journal.publish(_PRIOR.decode() + "dependencies:\n  apm: [./x]\n")
    publish_staged_manifest(journal)  # apm.yml reaches disk only at the commit point (#6383)
    return journal, source, deploy


def test_a_stale_record_from_another_source_is_dropped_not_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A changed lock means nothing is left to restore: no source may be blocked by it."""
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    journal, source, deploy = _other_source_record(tmp_path)
    (deploy / "apm.lock.yaml").write_text("lockfile_version: '1'\ndependencies: [x]\n", "utf-8")

    replay_abandoned_manifest(deploy, MagicMock(), tmp_path / "source-b" / "apm.yml")

    assert not journal.path.exists()
    assert (source / "apm.yml").read_bytes() != _PRIOR, "a stale record restored apm.yml"


def test_a_record_whose_source_is_gone_is_dropped_and_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A record no command can replay never blocks the workspace forever."""
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    journal, source, deploy = _other_source_record(tmp_path)
    shutil.rmtree(source)
    logger = MagicMock()

    replay_abandoned_manifest(deploy, logger, tmp_path / "source-b" / "apm.yml")

    assert not journal.path.exists()
    message = logger.warning.call_args.args[0]
    assert f"from {source} can no longer be restored" in message
    assert str(journal.path) in message
    assert message.endswith("Run 'apm install' to continue.")


def test_a_symlinked_apm_yml_is_restored_through_its_link(workspace: Path) -> None:
    """Replay restores the link's file and keeps the link; a moved link is refused."""
    shared = workspace / "shared.yml"
    shared.write_bytes(_PRIOR)
    (workspace / "apm.yml").unlink()
    try:
        (workspace / "apm.yml").symlink_to("shared.yml")
    except OSError:
        pytest.skip("this platform cannot create a symbolic link here")
    added = _PRIOR.decode() + "dependencies:\n  apm: [./x]\n"
    journal = ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, ["./x"])
    journal.publish(added)
    assert (workspace / "apm.yml").is_symlink(), "publishing replaced the link"

    replay_abandoned_manifest(workspace, MagicMock(), workspace / "apm.yml")

    assert (workspace / "apm.yml").is_symlink()
    assert os.readlink(workspace / "apm.yml") == "shared.yml"
    assert shared.read_bytes() == _PRIOR
    assert not journal.path.exists()

    journal = ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, ["./x"])
    journal.publish(added)
    other = workspace / "other.yml"
    other.write_bytes(added.encode())
    (workspace / "apm.yml").unlink()
    (workspace / "apm.yml").symlink_to("other.yml")
    logger = MagicMock()

    with pytest.raises(InstallFailureAlreadyRendered):
        replay_abandoned_manifest(workspace, logger, workspace / "apm.yml")

    assert os.readlink(workspace / "apm.yml") == "other.yml"
    assert other.read_bytes() == added.encode()
    assert journal.path.exists()
    assert f"delete {journal.path}" in logger.error.call_args.args[0]


def test_a_dangling_link_bootstrap_removes_the_created_file_not_the_link(
    workspace: Path,
) -> None:
    """With no prior apm.yml behind a link, replay removes the file the add created."""
    (workspace / "apm.yml").unlink()
    try:
        (workspace / "apm.yml").symlink_to("created.yml")
    except OSError:
        pytest.skip("this platform cannot create a symbolic link here")
    journal = ManifestJournal(workspace / "apm.yml", workspace, None, ["./x"])
    journal.publish("name: proj\nversion: 1.0.0\ndependencies:\n  apm: [./x]\n")
    assert (workspace / "created.yml").is_file()

    replay_abandoned_manifest(workspace, MagicMock(), workspace / "apm.yml")

    assert (workspace / "apm.yml").is_symlink(), "replay removed the link, not the file"
    assert os.readlink(workspace / "apm.yml") == "created.yml"
    assert not (workspace / "created.yml").exists()
    assert not journal.path.exists()


_ROOT_MANIFEST = (
    b"name: proj\nversion: 1.0.0\ndependencies:\n  apm:\n    - git.example.invalid/acme/market\n"
)


def _subdir_migration():
    from apm_cli.marketplace.subdir_migration import SubdirMigration

    return SubdirMigration(
        old_key="git.example.invalid/acme/market",
        subdir="packages/tool",
        plugin="tool",
        marketplace="mk",
        locked_commit=None,
    )


def _live_update(workspace: Path):
    from apm_cli.install.transaction import InstallTransaction

    return InstallTransaction(
        manifest_path=workspace / "apm.yml",
        apm_modules_dir=workspace / "apm_modules",
        validation=None,
        logger=None,
    )


def test_a_migration_written_under_a_live_update_is_restored_after_a_kill(
    workspace: Path,
) -> None:
    """#5676 review (G6, red at 9e507644: no record, apm.yml stayed migrated): the
    migrating update's apm.yml write goes through the transaction's journal, so a kill
    before the lock commits leaves a record the next entry replays."""
    from apm_cli.marketplace.subdir_migration import rewrite_manifest

    manifest = workspace / "apm.yml"
    manifest.write_bytes(_ROOT_MANIFEST)
    transaction = _live_update(workspace)
    try:
        rewrite_manifest(manifest, [_subdir_migration()])
        assert b'path: "packages/tool"' in _served(manifest)
        assert manifest.read_bytes() == _ROOT_MANIFEST  # disk untouched before the commit
        # killed here: the lock never committed; the next entry replays the record
        logger = MagicMock()
        replay_abandoned_manifest(workspace, logger, manifest)
        assert manifest.read_bytes() == _ROOT_MANIFEST
        # The advice repeats the interrupted update, never a blank install (#5676).
        message = logger.warning.call_args.args[0]
        assert message.startswith("An interrupted 'apm update' never locked what it changed in")
        assert "kept its bytes from before that update." in message  # staged, never written (#6383)
        assert message.endswith("Run 'apm update' to apply it again.")
        assert "apm install" not in message
    finally:
        transaction.rollback()
    assert manifest.read_bytes() == _ROOT_MANIFEST


def test_a_failed_migrating_update_rolls_back_through_a_linked_manifest(
    workspace: Path, tmp_path: Path
) -> None:
    """#5676 review (R105, red at 9e507644: rollback replaced the link with a regular
    file and the referent stayed migrated): the full rollback sequence keeps the link
    and restores the file it names."""
    from apm_cli.deps.lockfile import get_lockfile_path
    from apm_cli.marketplace.subdir_migration import (
        lock_bytes,
        read_manifest_text,
        restore_manifest,
        rewrite_manifest,
    )

    referent = tmp_path / "dotfiles" / "apm.yml"
    referent.parent.mkdir()
    referent.write_bytes(_ROOT_MANIFEST)
    manifest = workspace / "apm.yml"
    manifest.unlink()
    manifest.symlink_to(referent)
    pointer = os.readlink(manifest)
    original = read_manifest_text(manifest)
    lock_before = lock_bytes(get_lockfile_path(workspace))
    transaction = _live_update(workspace)

    rewrite_manifest(manifest, [_subdir_migration()])
    assert b'path: "packages/tool"' in _served(referent)
    assert referent.read_bytes() == _ROOT_MANIFEST  # disk untouched before the commit
    transaction.rollback()  # the pipeline's rollback, then the update's own restore
    restore_manifest(
        manifest,
        original,
        lock_path=get_lockfile_path(workspace),
        lock_before=lock_before,
        new_keys=[_subdir_migration().new_key],
    )

    assert manifest.is_symlink() and os.readlink(manifest) == pointer
    assert referent.read_bytes() == _ROOT_MANIFEST


@pytest.mark.parametrize("abandon", ["interrupt", "lock-write-fails"])
def test_a_migration_is_restored_when_the_update_lock_never_commits(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, abandon: str
) -> None:
    """#5676 review (transaction.py:485, red at 18e5e5e5: apm.yml kept the subdirectory
    over the old root lock): after the transaction commits, an outer lockfile writer
    that never commits (interrupt in post-pipeline reconciliation, or a failed final
    lock write) restores apm.yml and settles its record."""
    from apm_cli.deps.lockfile_write_authority import (
        LockfileWriter,
        lockfile_write_scope,
        stage_lockfile,
    )
    from apm_cli.marketplace.subdir_migration import rewrite_manifest
    from apm_cli.models.results import InstallResult

    manifest, lock = workspace / "apm.yml", workspace / "apm.lock.yaml"
    manifest.write_bytes(_ROOT_MANIFEST)
    transaction = _live_update(workspace)

    def refuse(*_args, **_kwargs):
        raise OSError("disk full")

    with pytest.raises((KeyboardInterrupt, OSError)), monkeypatch.context() as patched:
        with lockfile_write_scope(LockfileWriter.UPDATE):
            rewrite_manifest(manifest, [_subdir_migration()])
            assert b'path: "packages/tool"' in _served(manifest)
            assert manifest.read_bytes() == _ROOT_MANIFEST  # disk untouched before the commit
            stage_lockfile(lock, "lockfile_version: '1'\n")
            transaction.commit(InstallResult())
            if abandon == "interrupt":
                raise KeyboardInterrupt  # during post-pipeline reconciliation
            # the final lockfile rename fails
            patched.setattr("apm_cli.utils.atomic_io.atomic_write_text", refuse)

    assert manifest.read_bytes() == _ROOT_MANIFEST
    assert not lock.exists()
    replay_abandoned_manifest(workspace, MagicMock(), manifest)  # nothing left to replay
    assert manifest.read_bytes() == _ROOT_MANIFEST


def test_a_retried_update_recovers_the_killed_migration_before_reading_apm_yml(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#5676 review (update.py:1364, red at 18e5e5e5: the retry parsed the migrated
    manifest, so planning chose no migration over a restored root): `apm update`
    replays the recovery owner before it parses apm.yml."""
    from apm_cli.commands import update

    manifest = workspace / "apm.yml"
    killed = ManifestJournal(manifest, workspace, _ROOT_MANIFEST, [], command="update")
    migrated = _ROOT_MANIFEST.replace(b"market\n", b"market/packages/tool\n")
    killed.expect(migrated.decode())  # the update was killed here, before its lock committed
    manifest.write_bytes(migrated)
    seen: list[bytes] = []

    def parse(path):
        seen.append(Path(path).read_bytes())
        raise ValueError("stop after the parse")

    monkeypatch.chdir(workspace)
    monkeypatch.setattr("apm_cli.models.apm_package.APMPackage.from_apm_yml", parse)

    with pytest.raises(SystemExit):
        update._run_dep_update_locked(assume_yes=True, dry_run=False, verbose=False)

    assert seen == [_ROOT_MANIFEST]
    assert not killed.path.exists()


def test_a_pin_written_after_the_migration_is_journaled_too(workspace: Path) -> None:
    """#5676 review (update.py:1245, red at 5702aef4: the pin writer's bytes were not in
    the record, so replay kept the migrated manifest as a user edit): one update that
    migrates A and moves B's SHA pin is undone whole after a kill."""
    from apm_cli.deps.revision_pins import RevisionPinUpdate, apply_revision_pin_updates
    from apm_cli.marketplace.subdir_migration import rewrite_manifest

    old, new = "a" * 40, "b" * 40
    manifest = workspace / "apm.yml"
    before = _ROOT_MANIFEST + f"    - org/pkg#{old}\n".encode()
    manifest.write_bytes(before)
    transaction = _live_update(workspace)
    try:
        rewrite_manifest(manifest, [_subdir_migration()])
        apply_revision_pin_updates(
            manifest, [RevisionPinUpdate("org/pkg", old, new, "v2.0.0", "org/pkg")]
        )
        assert new.encode() in _served(manifest)
        assert manifest.read_bytes() == before  # disk untouched before the commit
        # killed here: the lock never committed; the next entry replays the record
        logger = MagicMock()
        replay_abandoned_manifest(workspace, logger, manifest)
        assert manifest.read_bytes() == before
        assert "kept its bytes from before that update" in logger.warning.call_args.args[0]
    finally:
        transaction.rollback()


def test_a_killed_update_s_advice_repeats_its_scope_and_packages(workspace: Path) -> None:
    """#5676 review (transaction.py:435, red at 5702aef4: the advice was a bare
    `apm update`): the record names the update's scope options and packages."""
    from apm_cli.install.manifest_journal import journaled_command
    from apm_cli.marketplace.subdir_migration import rewrite_manifest

    manifest = workspace / "apm.yml"
    manifest.write_bytes(_ROOT_MANIFEST)
    with journaled_command("update", ["tool@mk"], ["--global"]):
        transaction = _live_update(workspace)
        try:
            rewrite_manifest(manifest, [_subdir_migration()])
            logger = MagicMock()
            replay_abandoned_manifest(workspace, logger, manifest)
        finally:
            transaction.rollback()

    assert manifest.read_bytes() == _ROOT_MANIFEST
    message = logger.warning.call_args.args[0]
    # The words as this platform's shell takes them: cmd/PowerShell quote "tool@mk".
    command = f"apm update {shell_words(['--global', 'tool@mk'])}"
    assert message.startswith(f"An interrupted '{command}' never locked"), message
    assert message.endswith(f"Run '{command}' to apply it again."), message


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
@pytest.mark.parametrize("mode", [0o644, 0o640], ids=["0644", "0640"])
def test_a_replayed_apm_yml_keeps_its_file_mode(workspace: Path, mode: int) -> None:
    """A kill after publish, then one replay: apm.yml is its prior bytes AND mode (#6398)."""
    manifest = workspace / "apm.yml"
    manifest.chmod(mode)
    journal = ManifestJournal(manifest, workspace, _PRIOR, ["./x"])
    journal.publish(_PRIOR.decode("ascii") + "dependencies:\n  apm: [./x]\n")
    assert stat.S_IMODE(manifest.stat().st_mode) == mode

    replay_abandoned_manifest(workspace, MagicMock(), manifest)

    assert manifest.read_bytes() == _PRIOR
    assert stat.S_IMODE(manifest.stat().st_mode) == mode


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
@pytest.mark.parametrize("mode", [0o644, 0o640], ids=["0644", "0640"])
def test_a_rolled_back_apm_yml_keeps_its_file_mode(tmp_path: Path, mode: int) -> None:
    """The in-process rollback writes through the same restore: the mode survives (#6398)."""
    manifest = tmp_path / "apm.yml"
    manifest.write_bytes(b"mutated: true\n")
    manifest.chmod(mode)

    restore_manifest_from_snapshot(manifest, _PRIOR)

    assert manifest.read_bytes() == _PRIOR
    assert stat.S_IMODE(manifest.stat().st_mode) == mode


def test_a_failed_publish_keeps_the_staged_apm_yml_for_the_rollback_to_drop(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6467 review: the overlay stays named until its write succeeds, so the rollback
    drops it: no later read in this process sees bytes that never reached disk."""
    manifest = workspace / "apm.yml"
    manifest.write_bytes(_PRIOR)
    journal = ManifestJournal(manifest, workspace, _PRIOR, ["./x"])
    staged = _PRIOR.decode() + "dependencies:\n  apm: [./x]\n"
    journal.publish(staged)
    replace = os.replace

    def read_only(source, destination):
        if Path(destination).name == "apm.yml":
            raise PermissionError("read-only")
        replace(source, destination)

    monkeypatch.setattr(os, "replace", read_only)
    with pytest.raises(PermissionError):
        publish_staged_manifest(journal)
    served = sealed_bytes(manifest)
    monkeypatch.setattr(os, "replace", replace)

    assert served == staged.encode("utf-8")  # still staged, still named for the rollback
    assert drop_staged_manifest(journal, None) is True
    assert sealed_bytes(manifest) is None
    assert manifest.read_bytes() == _PRIOR


@pytest.mark.parametrize("change", ["edited", "relinked"])
def test_an_apm_yml_changed_during_the_install_is_never_overwritten(
    workspace: Path, change: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """#6467 review: the user edits apm.yml (or points it elsewhere) while the install
    resolves; the commit point keeps their file and stops, and the rollback drops the
    staged bytes without restoring anything over it."""
    manifest = workspace / "apm.yml"
    journal = ManifestJournal(manifest, workspace, _PRIOR, ["./x"])
    journal.publish(_PRIOR.decode() + "dependencies:\n  apm: [./x]\n")
    if change == "edited":
        manifest.write_bytes(b"name: proj\nversion: 2.0.0\n")
    else:
        (workspace / "elsewhere.yml").write_bytes(_PRIOR)
        manifest.unlink()
        manifest.symlink_to("elsewhere.yml")
    user = (manifest.is_symlink(), manifest.read_bytes())

    with pytest.raises(InstallFailureAlreadyRendered):
        publish_staged_manifest(journal)
    rolled_back = drop_staged_manifest(journal, None)

    assert rolled_back is True
    assert (manifest.is_symlink(), manifest.read_bytes()) == user
    assert sealed_bytes(manifest) is None
    output = " ".join(capsys.readouterr().err.split())
    assert "apm.yml changed while this install ran" in output
    assert "apm install ./x" in output


def test_a_migrating_update_refused_over_a_user_edit_keeps_the_edit(workspace: Path) -> None:
    """#6467 review: the user edits apm.yml while a migrating update runs; the commit
    point refuses to publish, and neither the rollback nor the update's own restore
    writes over the user's bytes."""
    from apm_cli.deps.lockfile import get_lockfile_path
    from apm_cli.deps.lockfile_write_authority import (
        LockfileWriter,
        lockfile_write_scope,
        stage_lockfile,
    )
    from apm_cli.marketplace.subdir_migration import (
        lock_bytes,
        read_manifest_text,
        restore_manifest,
        rewrite_manifest,
    )
    from apm_cli.models.results import InstallResult

    manifest, lock = workspace / "apm.yml", workspace / "apm.lock.yaml"
    manifest.write_bytes(_ROOT_MANIFEST)
    original = read_manifest_text(manifest)
    lock_before = lock_bytes(get_lockfile_path(workspace))
    transaction = _live_update(workspace)
    edited = _ROOT_MANIFEST + b"# the user's own line\n"

    with pytest.raises(InstallFailureAlreadyRendered):
        with lockfile_write_scope(LockfileWriter.UPDATE):
            rewrite_manifest(manifest, [_subdir_migration()])
            manifest.write_bytes(edited)  # the user edits apm.yml mid-update
            stage_lockfile(lock, "lockfile_version: '1'\n")
            transaction.commit(InstallResult())
    transaction.rollback()
    restored = restore_manifest(
        manifest,
        original,
        lock_path=get_lockfile_path(workspace),
        lock_before=lock_before,
        new_keys=[_subdir_migration().new_key],
    )

    assert manifest.read_bytes() == edited
    assert restored is False


def test_a_replayed_record_leaves_no_staged_apm_yml_for_a_later_commit(
    workspace: Path, tmp_path: Path
) -> None:
    """#6467 review: an install staged apm.yml and died in this process (a simulated
    crash); replay removes its record. A later lockfile commit in the same process
    never publishes that stale overlay."""
    from apm_cli.deps.lockfile_write_authority import (
        LockfileWriter,
        lockfile_write_scope,
        stage_lockfile,
    )

    manifest = workspace / "apm.yml"
    crashed = ManifestJournal(manifest, workspace, _PRIOR, ["./x"])
    crashed.publish(_PRIOR.decode() + "dependencies:\n  apm: [./x]\n")
    replay_abandoned_manifest(workspace, MagicMock(), manifest)
    other = tmp_path / "other"
    other.mkdir()

    with lockfile_write_scope(LockfileWriter.INSTALL):
        stage_lockfile(other / "apm.lock.yaml", "lockfile_version: '1'\n")

    assert (other / "apm.lock.yaml").is_file()
    assert manifest.read_bytes() == _PRIOR
    assert sealed_bytes(manifest) is None


_NEW = _PRIOR + b"dependencies:\n  apm: [./x]\n"
_USERS = _PRIOR + b"# the user's own line\n"


def _versions(shape: str) -> tuple[bytes, bytes]:
    """The old and the new apm.yml bytes; a CRLF apm.yml is published exactly."""
    if shape == "crlf":
        return _PRIOR.replace(b"\n", b"\r\n"), _NEW.replace(b"\n", b"\r\n")
    return _PRIOR, _NEW


class _OverlayClearInterrupted(ManifestJournal):
    """A journal interrupted as its publish lets go of the staged apm.yml (the rename
    has landed); the user acts on apm.yml just before the interrupt."""

    act = None

    def __setattr__(self, name: str, value) -> None:
        super().__setattr__(name, value)
        act, armed = self.act, name == "staged" and value is None
        if armed and act is not None:
            self.act = None
            act()
            raise KeyboardInterrupt


def _interrupted_install(workspace: Path, monkeypatch, point: str, shape: str):
    """Run one install of ``./x`` until *point*; the user acts on apm.yml (*shape*) just
    before it. Returns the journal and the apm.yml link identity taken at the start."""
    from apm_cli.install.manifest_journal import manifest_link_identity

    manifest = workspace / "apm.yml"
    prior, new = _versions(shape)
    manifest.write_bytes(prior)
    if shape in ("symlinked", "relinked"):
        (workspace / "shared.yml").write_bytes(prior)
        manifest.unlink()
        manifest.symlink_to("shared.yml")
    link = manifest_link_identity(manifest)
    kind = _OverlayClearInterrupted if point == "overlay-clear" else ManifestJournal
    journal = kind(manifest, workspace, prior, ["./x"])

    def user_acts() -> None:
        if shape == "edited":
            manifest.write_bytes(_USERS)
        elif shape == "relinked":
            (workspace / "other.yml").write_bytes(_USERS)
            manifest.unlink()
            manifest.symlink_to("other.yml")

    if point != "before-stage":
        journal.publish(new.decode(), exact=shape == "crlf")
    if point == "overlay-clear":
        journal.act = user_acts
        with pytest.raises(KeyboardInterrupt):
            publish_staged_manifest(journal)
        return journal, link
    if point in ("before-stage", "after-stage"):
        user_acts()
        return journal, link
    if point == "edit-after-rename":  # the publish completes; the user saves right after
        replace = os.replace

        def edited_after(source, destination):
            replace(source, destination)
            if Path(destination).name in ("apm.yml", "shared.yml"):
                user_acts()

        monkeypatch.setattr(os, "replace", edited_after)
        publish_staged_manifest(journal)
        monkeypatch.setattr(os, "replace", replace)
        return journal, link
    if point == "after-rename":
        user_acts()
        replace = os.replace

        def interrupted(source, destination):
            replace(source, destination)
            if Path(destination).name in ("apm.yml", "shared.yml"):
                raise KeyboardInterrupt  # right after the rename

        monkeypatch.setattr(os, "replace", interrupted)
        with pytest.raises((KeyboardInterrupt, InstallFailureAlreadyRendered)):
            publish_staged_manifest(journal)
        monkeypatch.setattr(os, "replace", replace)
        return journal, link
    publish_staged_manifest(journal)  # after-lock-commit: apm.yml, then its lockfile
    (workspace / "apm.lock.yaml").write_bytes(b"lockfile_version: '1'\n")
    user_acts()
    return journal, link


def _recover(workspace: Path, journal, link, path: str, committed: bool, prior: bytes) -> None:
    """Run one recovery owner over what the interrupted install left."""
    from apm_cli.install.manifest_journal import rollback_manifest
    from apm_cli.marketplace.subdir_migration import restore_manifest

    manifest = workspace / "apm.yml"
    if path == "replay":
        with contextlib.suppress(InstallFailureAlreadyRendered):  # a refused replay keeps all
            replay_abandoned_manifest(workspace, MagicMock(), manifest)
        return
    if committed:  # the lock is on disk: the transaction settles, nothing is rolled back
        journal.discard()
        return
    rollback_manifest(manifest, prior, None, True, link=link, journal=journal)
    if path == "update":  # the update's own restore of its pre-migration apm.yml
        restore_manifest(
            manifest,
            prior.decode(),
            lock_path=workspace / "apm.lock.yaml",
            lock_before=None,
            new_keys=[],
        )


@pytest.mark.parametrize("shape", ["plain", "edited", "symlinked", "relinked", "crlf"])
@pytest.mark.parametrize("path", ["replay", "update", "rollback"])
@pytest.mark.parametrize(
    "point",
    [
        "before-stage",
        "after-stage",
        "after-rename",
        "edit-after-rename",
        "overlay-clear",
        "after-lock-commit",
    ],
)
def test_the_users_apm_yml_survives_every_interruption_and_recovery(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, point: str, path: str, shape: str
) -> None:
    """#6467 durability matrix (QL): wherever an install stops and whichever owner
    recovers, the user's bytes survive, and apm.yml is the old or the new declaration,
    matching its lockfile, never a mix."""
    journal, link = _interrupted_install(workspace, monkeypatch, point, shape)
    committed = point == "after-lock-commit"

    prior, new = _versions(shape)
    _recover(workspace, journal, link, path, committed, prior)

    manifest = workspace / "apm.yml"
    assert sealed_bytes(manifest) is None, "a staged overlay outlived its install"
    if shape == "edited":
        assert manifest.read_bytes() == _USERS
    elif shape == "relinked":
        assert os.readlink(manifest) == "other.yml"
        assert (workspace / "other.yml").read_bytes() == _USERS
        assert (workspace / "shared.yml").read_bytes() in (prior, new)
    else:
        assert manifest.read_bytes() == (new if committed else prior)
    if shape == "symlinked":
        assert os.readlink(manifest) == "shared.yml"


def test_an_edit_kept_by_one_command_never_stops_the_next_commands_restore(
    workspace: Path,
) -> None:
    """#6467 review (manifest_journal.py:401, red at 0256f2aa): two commands in one
    process. The first keeps the user's mid-install edit; the second publishes, then
    its lockfile write fails, and its rollback must still put the user's file back."""
    from apm_cli.install.manifest_journal import rollback_manifest

    manifest = workspace / "apm.yml"
    with invocation_scope():
        first = ManifestJournal(manifest, workspace, _PRIOR, ["./x"])
        first.publish(_NEW.decode())
        manifest.write_bytes(_USERS)
        with pytest.raises(InstallFailureAlreadyRendered):
            publish_staged_manifest(first)
        rollback_manifest(manifest, _PRIOR, None, True, journal=first)
    assert manifest.read_bytes() == _USERS

    with invocation_scope():
        second = ManifestJournal(manifest, workspace, _USERS, ["./x"])
        second.publish((_USERS + b"dependencies:\n  apm: [./x]\n").decode())
        publish_staged_manifest(second)
        rollback_manifest(manifest, _USERS, None, True, journal=second)
    assert manifest.read_bytes() == _USERS


def test_a_refused_replay_leaves_nothing_of_the_attempt_to_publish_later(
    workspace: Path,
) -> None:
    """#6467 matrix (S6, relinked x replay x reused process, red at 404195d7): replay
    refuses a relinked apm.yml, and the attempt it abandons must not publish its
    staged apm.yml with the next lockfile this process commits elsewhere."""
    from apm_cli.deps.lockfile_write_authority import (
        LockfileWriter,
        lockfile_write_scope,
        stage_lockfile,
    )

    manifest = workspace / "apm.yml"
    (workspace / "shared.yml").write_bytes(_PRIOR)
    manifest.unlink()
    manifest.symlink_to("shared.yml")
    journal = ManifestJournal(manifest, workspace, _PRIOR, ["./x"])
    journal.publish(_NEW.decode())
    (workspace / "other.yml").write_bytes(_USERS)
    manifest.unlink()
    manifest.symlink_to("other.yml")
    with pytest.raises(InstallFailureAlreadyRendered):
        replay_abandoned_manifest(workspace, MagicMock(), manifest)

    elsewhere = workspace.parent / "elsewhere"
    elsewhere.mkdir()
    with lockfile_write_scope(LockfileWriter.INSTALL):
        stage_lockfile(elsewhere / "apm.lock.yaml", "lockfile_version: '1'\n")

    assert (elsewhere / "apm.lock.yaml").is_file()
    assert sealed_bytes(manifest) is None
    assert (workspace / "shared.yml").read_bytes() == _PRIOR
    assert (workspace / "other.yml").read_bytes() == _USERS


def test_an_edit_while_the_publish_prepares_its_temp_file_is_kept(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6467 review: the user saves apm.yml after the edit check but before the rename,
    while the temp file is written. The rename is refused and the edit stays."""
    import tempfile

    manifest = workspace / "apm.yml"
    journal = ManifestJournal(manifest, workspace, _PRIOR, ["./x"])
    journal.publish(_NEW.decode())
    mkstemp = tempfile.mkstemp

    def user_saves_meanwhile(*args, **kwargs):
        handle = mkstemp(*args, **kwargs)
        manifest.write_bytes(_USERS)
        return handle

    monkeypatch.setattr(tempfile, "mkstemp", user_saves_meanwhile)
    with pytest.raises(InstallFailureAlreadyRendered):
        publish_staged_manifest(journal)
    monkeypatch.setattr(tempfile, "mkstemp", mkstemp)
    kept = drop_staged_manifest(journal, None)

    assert manifest.read_bytes() == _USERS
    assert kept is True
    assert not list(workspace.glob("*.tmp")) and sorted(p.name for p in workspace.iterdir()) == [
        "apm.yml"
    ]


@pytest.mark.parametrize("torn", [b"{not json\n", b"\xff\xfe{\n"], ids=["json", "undecodable"])
def test_a_record_torn_past_parsing_is_set_aside_and_the_install_goes_on(
    workspace: Path, torn: bytes
) -> None:
    """#6649 (b): a record that does not decode or parse is a torn write. Replay keeps it
    beside, byte for byte, says once that apm.yml is used as declared, and lets the
    install go on: the `apm install` a reader prints resolves it."""
    from apm_cli.install.manifest_journal import manifest_record_path

    record = manifest_record_path(workspace)
    record.parent.mkdir(parents=True)
    record.write_bytes(torn)
    logger = MagicMock()

    replay_abandoned_manifest(workspace, logger, workspace / "apm.yml")

    assert not record.exists()
    assert (record.parent / f"{record.name}.unreadable").read_bytes() == torn
    assert (workspace / "apm.yml").read_bytes() == _PRIOR
    assert logger.warning.call_count == 1
    warning = logger.warning.call_args.args[0]
    assert "Its change is not recovered" in warning
    assert "run the interrupted command again" in warning


@pytest.mark.parametrize("refused", ["symlink", "another-workspace", "unknown-format"])
def test_a_record_replay_cannot_trust_stays_a_refusal(
    workspace: Path, tmp_path: Path, refused: str
) -> None:
    """#6649 (b): only a torn write is set aside. A record that parses but cannot be
    trusted still stops the install, and nothing is written or moved."""
    from apm_cli.install.manifest_journal import manifest_record_path

    record = manifest_record_path(workspace)
    record.parent.mkdir(parents=True)
    body = {"format": "apm-manifest-journal", "version": 1, "workspace": str(workspace)}
    if refused == "symlink":
        target = tmp_path / "elsewhere.json"
        target.write_text(json.dumps(body), encoding="utf-8")
        record.symlink_to(target)
    elif refused == "another-workspace":
        journal = _begun(ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, ["./x"]))
        data = json.loads(journal.path.read_text(encoding="utf-8"))
        data["workspace"] = str(tmp_path / "other")
        record.write_text(json.dumps(data), encoding="utf-8")
    else:
        record.write_text(json.dumps({**body, "version": 99}), encoding="utf-8")
    before = sorted(p.name for p in record.parent.iterdir())

    with pytest.raises(InstallFailureAlreadyRendered):
        replay_abandoned_manifest(workspace, MagicMock(), workspace / "apm.yml")

    assert sorted(p.name for p in record.parent.iterdir()) == before
    assert os.path.lexists(record)
    assert (workspace / "apm.yml").read_bytes() == _PRIOR


def test_a_record_nested_too_deeply_is_refused_cleanly_and_skipped_by_discovery(
    workspace: Path, tmp_path: Path
) -> None:
    """#6649 review (manifest_journal.py:82): json.loads raises RecursionError on a
    deeply nested record. Discovery from another project skips it; replay of its own
    workspace refuses it with the installer's words, never a traceback, and keeps it."""
    from apm_cli.install.manifest_journal import manifest_record_path, workspaces_naming

    record = manifest_record_path(workspace)
    record.parent.mkdir(parents=True)
    nested = b"[" * 200_000
    record.write_bytes(nested)
    logger = MagicMock()

    assert workspaces_naming(tmp_path / "elsewhere" / "apm.yml") == []
    with pytest.raises(InstallFailureAlreadyRendered):
        replay_abandoned_manifest(workspace, logger, workspace / "apm.yml")

    assert record.read_bytes() == nested
    assert f"delete {record}" in logger.error.call_args.args[0]


@pytest.mark.parametrize("edited", [True, False], ids=["user-edited", "unedited"])
def test_a_failed_bootstrap_install_never_deletes_an_apm_yml_the_user_edited(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, edited: bool
) -> None:
    """#6649 review (manifest_journal.py:945): an install that created apm.yml fails; its
    rollback removes the file only while it still holds the bytes the install wrote."""
    from apm_cli.install.manifest_journal import rollback_manifest

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    workspace = tmp_path / "project"
    workspace.mkdir()
    manifest = workspace / "apm.yml"
    journal = ManifestJournal(manifest, workspace, None, ["./x"])
    journal.publish("name: project\nversion: 1.0.0\n")  # a bootstrap writes it at once
    if edited:
        manifest.write_bytes(b"name: project\nversion: 1.0.0\n# mine\n")

    rollback_manifest(manifest, None, None, False, journal=journal)

    if edited:
        assert manifest.read_bytes() == b"name: project\nversion: 1.0.0\n# mine\n"
    else:
        assert not manifest.exists()


def test_a_refused_commit_point_prints_an_error_line(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """#6649 review (manifest_journal.py:493): the refusal over a user's edit is an error
    and reads as one, with the [x] status symbol."""
    journal = ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, ["./x"])
    journal.publish(_NEW.decode())
    (workspace / "apm.yml").write_bytes(_USERS)

    with pytest.raises(InstallFailureAlreadyRendered):
        publish_staged_manifest(journal)

    captured = capsys.readouterr()
    line = next(x for x in (captured.out + captured.err).splitlines() if "changed while" in x)
    assert line.lstrip().startswith("[x]"), line


@pytest.mark.skipif(os.name == "nt", reason="POSIX FIFO")
def test_a_fifo_swapped_in_for_apm_yml_is_refused_at_the_commit_point(workspace: Path) -> None:
    """#6649 review (manifest_journal.py:471): the commit point reads apm.yml as a regular
    file, so a FIFO put there while the install ran is refused as an edit instead of
    hanging the install under the lifecycle lock."""
    import threading

    journal = ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, ["./x"])
    journal.publish(_NEW.decode())
    (workspace / "apm.yml").unlink()
    os.mkfifo(workspace / "apm.yml")
    raised: list[BaseException] = []

    def commit() -> None:
        try:
            publish_staged_manifest(journal)
        except InstallFailureAlreadyRendered as exc:
            raised.append(exc)

    run = threading.Thread(target=commit, daemon=True)
    run.start()
    run.join(timeout=10)
    blocked = run.is_alive()
    if blocked:  # release the read the FIFO holds, so the run ends either way
        os.close(os.open(workspace / "apm.yml", os.O_WRONLY | os.O_NONBLOCK))
        run.join(timeout=10)

    assert not blocked
    assert len(raised) == 1
    assert stat.S_ISFIFO(os.lstat(workspace / "apm.yml").st_mode)


def test_a_user_save_equal_to_the_staged_bytes_is_never_restored_over(workspace: Path) -> None:
    """#6649 review (manifest_journal.py:522): equal bytes prove nothing. Only a file this
    command published (its write token) is APM's, so a user save of exactly the staged
    bytes is kept by every restore; the file APM published is still restored."""
    from apm_cli.install.manifest_journal import restore_overwrites_user

    journal = ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, ["./x"])
    journal.publish(_NEW.decode())
    (workspace / "apm.yml").write_bytes(_NEW)  # the user saves the staged text themselves

    users = restore_overwrites_user(workspace / "apm.yml")
    (workspace / "apm.yml").write_bytes(_PRIOR)
    publish_staged_manifest(journal)

    assert users is True
    assert (workspace / "apm.yml").read_bytes() == _NEW
    assert restore_overwrites_user(workspace / "apm.yml") is False


def test_the_file_apm_published_stays_apms_where_stat_and_fstat_disagree(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6649 (Windows recovery cells): the write token is recorded on the published
    file's descriptor, and a restore reads it the same way, so a platform whose path
    stat reports other identity fields than fstat still restores APM's own write."""
    from apm_cli.install.manifest_journal import restore_overwrites_user

    journal = _begun(ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, ["./x"]))
    journal.publish(_NEW.decode())
    publish_staged_manifest(journal)
    real_stat, published = os.stat, str(workspace / "apm.yml")

    def path_stat(path, *args, **kwargs):  # as Windows: another file id by path than by fd
        result = real_stat(path, *args, **kwargs)
        if isinstance(path, (str, os.PathLike)) and os.fspath(path) == published:
            fields = list(result)
            fields[stat.ST_INO] += 1
            return os.stat_result(fields)
        return result

    monkeypatch.setattr(os, "stat", path_stat)

    assert restore_overwrites_user(workspace / "apm.yml") is False
    assert (workspace / "apm.yml").read_bytes() == _NEW


@pytest.mark.skipif(
    os.name == "nt" or getattr(os, "geteuid", lambda: 0)() == 0,
    reason="POSIX permissions, as a non-root user",
)
def test_a_published_apm_yml_that_cannot_be_read_is_kept_and_named(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """#6649 review (manifest_journal.py:498; red at 457eeb48: a restore overwrote it):
    the user edits the published apm.yml and makes it unreadable before the command
    fails. Nothing proves those bytes are APM's, so no restore replaces the file, and
    the warning names it."""
    from apm_cli.install.manifest_journal import restore_overwrites_user

    manifest = workspace / "apm.yml"
    journal = _begun(ManifestJournal(manifest, workspace, _PRIOR, ["./x"]))
    journal.publish(_NEW.decode())
    publish_staged_manifest(journal)
    manifest.write_bytes(b"name: proj\nversion: 9.9.9\n")  # the user's edit
    manifest.chmod(0)
    try:
        kept = restore_overwrites_user(manifest)
    finally:
        manifest.chmod(0o644)

    assert kept is True
    assert manifest.read_bytes() == b"name: proj\nversion: 9.9.9\n"
    assert str(manifest) in " ".join(capsys.readouterr().out.split())


@pytest.mark.skipif(os.name == "nt", reason="st_ctime_ns is the creation time on Windows")
def test_an_in_place_save_with_its_mtime_restored_is_the_users(workspace: Path) -> None:
    """#6649 (QL on 214e387e): the write token carries the change time, so a user's
    in-place rewrite of the published apm.yml, same size, with its mtime set back, is
    still the user's and no restore writes over it."""
    from apm_cli.install.manifest_journal import restore_overwrites_user

    journal = ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, ["./x"])
    journal.publish(_NEW.decode())
    publish_staged_manifest(journal)
    before = os.stat(workspace / "apm.yml")
    ours = restore_overwrites_user(workspace / "apm.yml")

    with open(workspace / "apm.yml", "r+b") as handle:  # same inode, same size
        handle.write(_NEW.upper()[: len(_NEW)])
    os.utime(workspace / "apm.yml", ns=(before.st_atime_ns, before.st_mtime_ns))

    assert ours is False
    assert os.stat(workspace / "apm.yml").st_ino == before.st_ino
    assert restore_overwrites_user(workspace / "apm.yml") is True


def test_where_ctime_is_the_creation_time_only_the_written_bytes_are_apms(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6649 (L1 on 1902165c): on Windows st_ctime_ns is the creation time, so a user's
    in-place save of the published apm.yml, same size, with its mtime set back, keeps the
    whole write token. There a matching token proves nothing: only the bytes APM wrote do,
    so no restore writes over the save; the untouched file is still APM's."""
    from apm_cli.install.manifest_journal import restore_overwrites_user

    path = workspace / "apm.yml"
    journal = ManifestJournal(path, workspace, _PRIOR, ["./x"])
    journal.publish(_NEW.decode())
    publish_staged_manifest(journal)
    born, real_stat = os.stat(path), os.stat

    class _Created:  # Windows: the change time is fixed when the file is created
        def __init__(self, status: os.stat_result) -> None:
            self._status = status

        def __getattr__(self, name: str) -> object:
            return born.st_ctime_ns if name == "st_ctime_ns" else getattr(self._status, name)

    def with_creation_ctime() -> bool:
        with monkeypatch.context() as patch:
            patch.setattr(os, "stat", lambda *args, **kwargs: _Created(real_stat(*args, **kwargs)))
            return restore_overwrites_user(path)

    ours = with_creation_ctime()
    with open(path, "r+b") as handle:  # same inode, same size
        handle.write(_NEW.upper()[: len(_NEW)])
    os.utime(path, ns=(born.st_atime_ns, born.st_mtime_ns))
    users = with_creation_ctime()

    assert ours is False
    assert os.stat(path).st_ino == born.st_ino
    assert users is True


@pytest.mark.skipif(os.name == "nt", reason="POSIX FIFO")
def test_a_fifo_left_for_apm_yml_never_hangs_the_transaction_rollback(workspace: Path) -> None:
    """#6649 review (transaction.py:474): after the commit point refuses a FIFO put in
    place of apm.yml, the rollback's restore checks read it as a regular file, so the
    whole failure path ends instead of hanging under the lifecycle lock."""
    import threading

    from apm_cli.deps.lockfile_write_authority import (
        LockfileWriter,
        lockfile_write_scope,
        stage_lockfile,
    )
    from apm_cli.marketplace.subdir_migration import rewrite_manifest
    from apm_cli.models.results import InstallResult

    manifest, lock = workspace / "apm.yml", workspace / "apm.lock.yaml"
    manifest.write_bytes(_ROOT_MANIFEST)
    transaction = _live_update(workspace)
    failed: list[BaseException] = []

    def fail_then_roll_back() -> None:
        try:
            with lockfile_write_scope(LockfileWriter.UPDATE):
                rewrite_manifest(manifest, [_subdir_migration()])
                manifest.unlink()
                os.mkfifo(manifest)
                stage_lockfile(lock, "lockfile_version: '1'\n")
                transaction.commit(InstallResult())
        except InstallFailureAlreadyRendered as exc:
            failed.append(exc)
        transaction.rollback()

    run = threading.Thread(target=fail_then_roll_back, daemon=True)
    run.start()
    run.join(timeout=10)
    blocked = run.is_alive()
    if blocked:  # release the read the FIFO holds, so the run ends either way
        for _ in range(4):
            with contextlib.suppress(OSError):
                os.close(os.open(manifest, os.O_WRONLY | os.O_NONBLOCK))
        run.join(timeout=10)

    assert not blocked
    assert len(failed) == 1
    assert stat.S_ISFIFO(os.lstat(manifest).st_mode)


def test_a_save_made_while_a_rollback_stages_its_restore_is_kept_and_named(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6649 review (manifest_journal.py:944): the user saves apm.yml after a failed
    install's rollback decided to restore it, while the restore stages its copy. Nothing is
    published over that save: the user's bytes stay, and the warning names the file."""
    import tempfile

    from apm_cli.install.manifest_journal import rollback_manifest

    manifest = workspace / "apm.yml"
    manifest.write_bytes(_NEW)  # what the failed install wrote
    real_mkstemp = tempfile.mkstemp

    def save_while_staging(*args, **kwargs):
        staged = real_mkstemp(*args, **kwargs)
        manifest.write_bytes(_USERS)  # the editor saves now
        return staged

    monkeypatch.setattr(tempfile, "mkstemp", save_while_staging)
    logger = MagicMock()

    rollback_manifest(manifest, _PRIOR, logger, True)

    assert manifest.read_bytes() == _USERS
    warned = " ".join(str(call.args[0]) for call in logger.warning.call_args_list)
    assert str(manifest) in warned and "kept" in warned, warned


@pytest.mark.parametrize("site", ["rollback", "replay"])
def test_a_same_bytes_save_after_the_ownership_read_keeps_a_created_apm_yml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, site: str
) -> None:
    """#6649 review (manifest_journal.py:900 and :807): the install created apm.yml, then
    the editor saves it again (the same bytes, a new file) after the ownership read. Its
    removal re-checks the identity taken before that read, so the save stays and is named,
    and the record stays as recovery evidence. Where ctime is the creation time (Windows)
    rollback's own ownership check already sees the editor's new file and keeps it without
    naming it: the save is kept on every platform, only the naming is platform-bound.
    The record is marked kept, so a fresh process's replay retires it and names it, and
    never removes the save (#6649 review, manifest_journal.py:940)."""
    from apm_cli.install.locking import release_record_owner
    from apm_cli.install.manifest_journal import (
        forget_invocation_state,
        replay_abandoned_manifest,
        rollback_manifest,
    )
    from apm_cli.utils.stat_token import platform_ctime_is_change_time

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    workspace = tmp_path / "project"
    workspace.mkdir()
    manifest = workspace / "apm.yml"
    text = b"name: project\nversion: 1.0.0\n"
    journal = ManifestJournal(manifest, workspace, None, ["./x"])
    journal.publish(text.decode())  # a bootstrap writes it at once
    saved: list[str] = []

    def editor_saves() -> None:
        saved.append(site)
        fresh = workspace / ".apm.yml.saving"
        fresh.write_bytes(text)
        os.replace(fresh, manifest)  # an editor's atomic save: the same bytes, a new file

    if site == "rollback":  # right after the ownership check reads the write token
        real_open, real_fstat, opened = os.open, os.fstat, set()

        def open_noting_the_manifest(path, flags, *args, **kwargs):
            fd = real_open(path, flags, *args, **kwargs)
            if os.fspath(path) == str(manifest):
                opened.add(fd)
            return fd

        def save_after_the_token(fd):
            status = real_fstat(fd)
            if not saved and fd in opened:
                editor_saves()
            return status

        monkeypatch.setattr(os, "open", open_noting_the_manifest)
        monkeypatch.setattr(os, "fstat", save_after_the_token)
    else:  # replay: at the read its digest check makes
        real_open = os.open

        def save_at_the_ownership_read(path, flags, *args, **kwargs):
            reading = not flags & (os.O_WRONLY | os.O_RDWR)
            if not saved and reading and os.fspath(path) == str(manifest):
                editor_saves()
            return real_open(path, flags, *args, **kwargs)

        monkeypatch.setattr(os, "open", save_at_the_ownership_read)
    logger = MagicMock()

    if site == "rollback":
        rollback_manifest(manifest, None, logger, False, journal=journal)
        said = " ".join(str(call.args[0]) for call in logger.warning.call_args_list)
    else:
        with pytest.raises(InstallFailureAlreadyRendered):
            replay_abandoned_manifest(workspace, logger, manifest)
        said = " ".join(str(call.args[0]) for call in logger.error.call_args_list)

    assert saved, "the save was never injected"
    assert manifest.read_bytes() == text
    if site == "replay" or platform_ctime_is_change_time():
        assert str(manifest) in said and "kept" in said, said
    assert journal.path.exists(), "the record was retired with the file kept"

    forget_invocation_state()  # a fresh process: the killed one's state is gone
    release_record_owner(journal.path)
    later = MagicMock()
    replay_abandoned_manifest(workspace, later, manifest)

    assert manifest.read_bytes() == text, "the next replay touched the kept save"
    assert not journal.path.exists(), "the kept record was never retired"
    warned = " ".join(str(call.args[0]) for call in later.warning.call_args_list)
    assert "keeps the save" in warned, warned


@pytest.mark.parametrize("site", ["rollback", "replay"])
def test_a_save_of_the_installs_bytes_during_a_restore_is_kept_and_never_restored_over(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, site: str
) -> None:
    """#6649 review (manifest_restore.py:68): the install rewrote an existing apm.yml,
    and while the restore stages its snapshot the editor saves the bytes the install
    wrote. The restore's identity re-check keeps the save as a ManifestKept, naming the
    retained snapshot, so the record is marked kept: a fresh process's replay retires it
    and names it, and never puts the snapshot back over the save."""
    from apm_cli.install.locking import release_record_owner
    from apm_cli.install.manifest_journal import (
        forget_invocation_state,
        publish_staged_manifest,
        replay_abandoned_manifest,
        rollback_manifest,
    )

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    workspace = tmp_path / "project"
    workspace.mkdir()
    manifest = workspace / "apm.yml"
    prior = b"name: project\nversion: 1.0.0\n"
    text = b"name: project\nversion: 1.0.0\ndependencies:\n  apm:\n  - ./x\n"
    manifest.write_bytes(prior)
    journal = ManifestJournal(manifest, workspace, prior, ["./x"])
    journal.publish(text.decode())
    publish_staged_manifest(journal)  # the commit point wrote it, then the install died
    assert manifest.read_bytes() == text
    saved: list[str] = []
    real_open = os.open

    def save_while_the_restore_stages(path, flags, *args, **kwargs):
        if not saved and os.path.basename(os.fspath(path)).startswith("apm-restore-"):
            saved.append(site)
            fresh = workspace / ".apm.yml.saving"
            fresh.write_bytes(text)
            os.replace(fresh, manifest)  # an editor's atomic save of the install's bytes
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", save_while_the_restore_stages)
    logger = MagicMock()

    if site == "rollback":
        rollback_manifest(manifest, prior, logger, True, journal=journal)
        said = " ".join(str(call.args[0]) for call in logger.warning.call_args_list)
    else:
        with pytest.raises(InstallFailureAlreadyRendered):
            replay_abandoned_manifest(workspace, logger, manifest)
        said = " ".join(str(call.args[0]) for call in logger.error.call_args_list)
    monkeypatch.setattr(os, "open", real_open)

    assert saved, "the save was never injected"
    assert manifest.read_bytes() == text
    assert "kept" in said and "apm-restore-" in said, said
    assert journal.path.exists(), "the record was retired with the file kept"

    forget_invocation_state()  # a fresh process: the killed one's state is gone
    release_record_owner(journal.path)
    later = MagicMock()
    replay_abandoned_manifest(workspace, later, manifest)

    assert manifest.read_bytes() == text, "the next replay put the snapshot over the save"
    assert not journal.path.exists(), "the kept record was never retired"
    warned = " ".join(str(call.args[0]) for call in later.warning.call_args_list)
    assert "keeps the save" in warned, warned


def _published_then_saved_in_place(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, save: bytes):
    """An install publishes apm.yml, then the user saves *save* in place (same inode) and
    sets the mtime back, within the publish's change-time tick on a coarse clock."""
    from apm_cli.install.manifest_journal import publish_staged_manifest

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    workspace = tmp_path / "project"
    workspace.mkdir()
    manifest = workspace / "apm.yml"
    prior = b"name: project\nversion: 1.0.0\n"
    text = b"name: project\nversion: 1.0.0\ndependencies:\n  apm:\n  - ./x\n"
    manifest.write_bytes(prior)
    journal = ManifestJournal(manifest, workspace, prior, ["./x"])
    journal.publish(text.decode())
    publish_staged_manifest(journal)
    published = os.stat(manifest)
    assert len(save) == len(text)
    with open(manifest, "r+b") as handle:  # the editor's in-place save: same inode
        handle.write(save)
    os.utime(manifest, ns=(published.st_atime_ns, published.st_mtime_ns))
    return manifest, prior, journal, published


def test_an_in_place_same_size_save_with_mtime_set_back_survives_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6649 review (atomic_io.py:383, QL; #6664): after the install published apm.yml, the
    user saves DIFFERENT bytes of the same size in place and sets the mtime back, inside
    one change-time tick, so the write token can match. The sha256 of the bytes that
    write produced decides: rollback keeps the save and names it once with [!]."""
    from apm_cli.install.manifest_journal import rollback_manifest

    save = b"name: project\nversion: 1.0.0\ndependencies:\n  apm:\n  - ./y\n"
    manifest, prior, journal, published = _published_then_saved_in_place(
        tmp_path, monkeypatch, save
    )
    logger = MagicMock()

    rollback_manifest(manifest, prior, logger, True, journal=journal)

    assert manifest.read_bytes() == save, "rollback put the prior manifest over the save"
    assert os.stat(manifest).st_ino == published.st_ino
    named = [
        str(call.args[0])
        for call in logger.warning.call_args_list
        if call.args and "apm.yml" in str(call.args[0]) and "changed" in str(call.args[0])
    ]
    assert len(named) == 1, f"the kept save is not named once: {logger.warning.call_args_list}"
    assert "kept" in named[0] or "not restored" in named[0]
    assert not any("restored to its previous state" in str(c) for c in logger.progress.mock_calls)


def test_an_in_place_save_of_the_installs_own_bytes_loses_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6664 (QL): a save of the very bytes the install wrote loses nothing either way.
    Inside the publish's change-time tick it is indistinguishable from the install's
    write, so the rollback restores the prior bytes and names nothing; past that tick
    (a test can set mtime back but never ctime, so a fine ctime clock lands here) it is
    the user's save, kept and named exactly once. Never a third content."""
    from apm_cli.install.manifest_journal import rollback_manifest

    text = b"name: project\nversion: 1.0.0\ndependencies:\n  apm:\n  - ./x\n"
    manifest, prior, journal, _ = _published_then_saved_in_place(tmp_path, monkeypatch, text)
    logger = MagicMock()

    rollback_manifest(manifest, prior, logger, True, journal=journal)

    held = manifest.read_bytes()
    lines = [str(call.args[0]) for call in logger.warning.call_args_list]
    restored = held == prior and lines == []
    kept = held == text and len(lines) == 1 and "your save was kept" in lines[0]
    assert restored != kept, f"not exactly one designed outcome: {held!r}, {lines}"
    assert not logger.error.called, logger.error.call_args_list


def test_a_kept_save_retires_only_its_record_and_the_deploy_journal_still_replays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6649 review (manifest_journal.py:940, QL per unit): the record a rollback marked
    kept is single-unit, so the next process's replay retires it, names it and keeps the
    user's save, while the deploy journal the same killed install left still replays on
    its own: the file it deployed goes back to absent. Nothing is silently dropped."""
    from apm_cli.install.deploy_snapshot import DeployJournal
    from apm_cli.install.locking import release_record_owner
    from apm_cli.install.manifest_journal import forget_invocation_state, rollback_manifest
    from apm_cli.install.transaction import replay_abandoned_deploys

    home = tmp_path / "home"
    monkeypatch.setenv("APM_HOME", str(home))
    workspace = tmp_path / "project"
    workspace.mkdir()
    manifest = workspace / "apm.yml"
    text = b"name: project\nversion: 1.0.0\n"
    journal = ManifestJournal(manifest, workspace, None, ["./x"])
    journal.publish(text.decode())  # a bootstrap writes it at once
    deployed = workspace / "a.md"
    deploy = DeployJournal(home / "install-snapshots", root=workspace)
    deploy.record(deployed)
    deployed.write_bytes(b"killed\n")
    deploy.after_write(deployed)
    fresh = workspace / ".apm.yml.saving"
    fresh.write_bytes(text)
    os.replace(fresh, manifest)  # the user's save: the same bytes, a new file
    rollback_manifest(manifest, None, MagicMock(), False, journal=journal)
    assert manifest.read_bytes() == text
    forget_invocation_state()  # a fresh process: the killed one's state is gone
    release_record_owner(journal.path)
    (workspace / "apm_modules").mkdir(exist_ok=True)
    logger = MagicMock()

    replay_abandoned_deploys(workspace / "apm_modules", logger, manifest)

    assert manifest.read_bytes() == text, "the replay touched the kept save"
    assert not journal.path.exists(), "the kept record was never retired"
    assert not deployed.exists(), "the deploy journal was dropped instead of replayed"
    assert not list((home / "install-snapshots").glob("deploy-*"))
    warned = " ".join(str(call.args[0]) for call in logger.warning.call_args_list)
    assert "keeps the save" in warned, warned


def test_a_save_made_after_a_rollbacks_ownership_check_is_kept_and_named(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6649 review (manifest_journal.py:880): the user saves apm.yml after rollback's
    ownership check, before its restore starts. The publish re-checks the identity that
    check proved, not one sampled after the save, so the user's bytes stay and are named."""
    from apm_cli.install.manifest_journal import rollback_manifest

    manifest = workspace / "apm.yml"
    manifest.write_bytes(_NEW)  # what the failed install wrote
    real_open, saved = os.open, []

    def save_before_the_first_read(path, flags, *args, **kwargs):
        reading = not flags & (os.O_WRONLY | os.O_RDWR)
        if not saved and reading and os.fspath(path) == str(manifest):
            saved.append(path)
            manifest.write_bytes(_USERS)  # the editor saves now
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", save_before_the_first_read)
    logger = MagicMock()

    rollback_manifest(manifest, _PRIOR, logger, True)

    assert manifest.read_bytes() == _USERS
    warned = " ".join(str(call.args[0]) for call in logger.warning.call_args_list)
    assert str(manifest) in warned and "kept" in warned, warned


def _relinked_after_staging(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """apm.yml held prior bytes, an install staged new ones, then the user re-pointed it."""
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    workspace = tmp_path / "project"
    workspace.mkdir()
    manifest = workspace / "apm.yml"
    prior = b"name: project\nversion: 1.0.0\n"
    manifest.write_bytes(prior)
    journal = ManifestJournal(manifest, workspace, prior, ["./x"])
    journal.publish("name: project\nversion: 1.0.0\ndependencies:\n  apm:\n  - ./x\n")
    (workspace / "other.yml").write_bytes(b"name: other\n")
    manifest.unlink()
    try:
        manifest.symlink_to("other.yml")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks need privileges on this platform")
    return workspace, prior, journal


def test_a_relinked_apm_yml_keeps_a_byte_identical_copy_of_its_prior_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#5707 / #6664: a staged apm.yml dropped after the user re-pointed the link is never
    restored through it; its prior content is kept beside it, byte-identical, and named."""
    workspace, prior, journal = _relinked_after_staging(tmp_path, monkeypatch)
    logger = MagicMock()

    assert drop_staged_manifest(journal, logger) is True

    copies = sorted(workspace.glob("apm-yml-before-install-*"))
    assert [c.read_bytes() for c in copies] == [prior]
    assert (workspace / "other.yml").read_bytes() == b"name: other\n"
    named = [str(c.args[0]) for c in logger.warning.call_args_list if c.args]
    assert len(named) == 1 and str(copies[0]) in named[0], named


def test_a_narrow_terminal_keeps_the_relinked_records_path_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """#7519: the record to delete copies as one piece."""
    from apm_cli.core.command_logger import CommandLogger

    workspace, _, journal = _relinked_after_staging(tmp_path, monkeypatch)
    monkeypatch.setenv("TTY_COMPATIBLE", "1")
    monkeypatch.setenv("COLUMNS", "40")

    with pytest.raises(InstallFailureAlreadyRendered):
        replay_abandoned_manifest(workspace, CommandLogger("install"), workspace / "apm.yml")

    err = capsys.readouterr().err
    assert f"delete {journal.path}, then" in err, err


def test_a_relinked_apm_yml_with_no_prior_content_keeps_no_recovery_copy(
    tmp_path: Path,
) -> None:
    """#6664 (QL): the relink owner keeps a recovery copy only of prior content. With
    none (a file the install was creating) it writes no empty copy and never claims
    one was kept. No path reaches it today (a bootstrap writes apm.yml at once and
    never stages it); the owner's contract holds regardless."""
    from apm_cli.install.manifest_restore import keep_unrestored_snapshot

    logger = MagicMock()

    keep_unrestored_snapshot(tmp_path / "apm.yml", None, logger)

    assert sorted(tmp_path.glob("apm-yml-before-install-*")) == []
    named = [str(c.args[0]) for c in logger.warning.call_args_list if c.args]
    assert len(named) == 1 and "links to a different file" in named[0], named
    assert "kept at" not in named[0], named[0]


def test_a_killed_uninstalls_record_names_the_uninstall_and_the_install_that_replays_it(
    workspace: Path,
) -> None:
    """#6966: an uninstall killed before its lock committed leaves a record whose advice
    names that uninstall, never an add, and the 'apm install' that replays it."""
    from apm_cli.install.manifest_journal import forget_invocation_state, unfinished_manifest_advice

    manifest = workspace / "apm.yml"
    manifest.write_bytes(_ROOT_MANIFEST)
    killed = ManifestJournal(manifest, workspace, _ROOT_MANIFEST, ["./pkg"], command="uninstall")
    killed.expect("name: app\n")  # killed after naming its edit, before the lock committed
    forget_invocation_state()  # the process died: only the record is left

    advice = unfinished_manifest_advice(workspace, cwd=workspace)
    logger = MagicMock()
    replay_abandoned_manifest(workspace, logger, manifest)

    assert advice is not None
    assert advice.startswith("An interrupted uninstall ('apm uninstall ./pkg') left its record")
    assert "'apm install'" in advice and "add it again" not in advice, advice
    warning = logger.warning.call_args.args[0]
    assert "interrupted 'apm uninstall ./pkg'" in warning, warning
    assert "before that uninstall" in warning and "'apm uninstall ./pkg'" in warning, warning
    assert manifest.read_bytes() == _ROOT_MANIFEST
    assert not killed.path.exists()
