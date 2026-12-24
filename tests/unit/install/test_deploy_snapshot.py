"""Lazy deploy journal: only touched paths are kept, and rollback restores them (#4282)."""

from __future__ import annotations

import contextlib
import json
import os
import re
from pathlib import Path

import pytest

from apm_cli.deps.lockfile_write_authority import (
    LockfileWriter,
    lockfile_write_scope,
    stage_lockfile,
)
from apm_cli.install.transaction import InstallTransaction
from apm_cli.integration import write_seam

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
]


def _tree(root: Path) -> dict[str, bytes | str]:
    state: dict[str, bytes | str] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_symlink():
            state[rel] = f"-> {os.readlink(path)}"
        elif path.is_dir():
            state[rel] = "<dir>"
        else:
            state[rel] = path.read_bytes()
    return state


@pytest.fixture
def apm_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "apm-home"
    monkeypatch.setenv("APM_HOME", str(home))
    return home


def _receipts(apm_home: Path) -> Path:
    return apm_home / "deployment-receipts"


def _transaction(project: Path, *, acquire_lock: bool = False) -> InstallTransaction:
    project.mkdir(parents=True, exist_ok=True)
    return InstallTransaction(
        manifest_path=project / "apm.yml",
        apm_modules_dir=project / "apm_modules",
        validation=None,
        logger=None,
        acquire_lock=acquire_lock,
    )


def test_only_the_paths_an_install_writes_are_copied(tmp_path: Path, apm_home: Path) -> None:
    project = tmp_path / "project"
    agents = project / ".github" / "agents"
    agents.mkdir(parents=True)
    (agents / "touched.md").write_bytes(b"v1\n")
    (agents / "untouched.md").write_bytes(b"other\n")
    transaction = _transaction(project)

    transaction.journal_deploy_writes()
    assert not (apm_home / "install-snapshots").exists()
    write_seam.write_text_lf(agents / "touched.md", "v2\n")
    write_seam.write_text_lf(agents / "touched.md", "v3\n")

    [store] = (apm_home / "install-snapshots").iterdir()
    # The journal and its owner lock (held, so unreadable on Windows) are not copies.
    copies = [
        p.read_bytes() for p in store.iterdir() if p.name not in ("journal.jsonl", "journal.owner")
    ]
    assert copies == [b"v1\n"]
    transaction.rollback()
    assert (agents / "touched.md").read_bytes() == b"v1\n"
    assert not (apm_home / "install-snapshots").exists()


def test_rollback_returns_every_written_path_to_its_prior_state(
    tmp_path: Path, apm_home: Path
) -> None:
    project = tmp_path / "project"
    agents = project / ".kiro" / "agents"
    agents.mkdir(parents=True)
    (agents / "kept.md").write_bytes(b"v1\n")
    (agents / "link.md").symlink_to("kept.md")
    (project / ".gitignore").write_bytes(b"node_modules/\n")
    skill = project / ".claude" / "skills" / "old"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_bytes(b"old skill\n")
    before = _tree(project)
    transaction = _transaction(project)
    transaction.journal_deploy_writes()

    write_seam.write_text_lf(agents / "kept.md", "v2 \u202e\n")
    write_seam.write_text_lf(agents / "new.md", "new\n")
    write_seam.unlink(agents / "link.md")
    with write_seam.open_for_write(project / ".gitignore", "a") as handle:
        handle.write("apm_modules/\n")
    write_seam.rmtree(skill)
    created = project / ".agents" / "skills" / "s"
    write_seam.mkdir(created, parents=True)
    write_seam.write_text(created / "SKILL.md", "skill\n")

    transaction.rollback()

    assert _tree(project) == before
    assert not (apm_home / "install-snapshots").exists()


def test_a_rollback_discards_the_staged_lockfile(tmp_path: Path, apm_home: Path) -> None:
    project = tmp_path / "project"
    lock = project / "apm.lock.yaml"
    deployed = project / ".github" / "agents" / "a.md"
    transaction = _transaction(project)

    with pytest.raises(RuntimeError), lockfile_write_scope(LockfileWriter.INSTALL):
        transaction.journal_deploy_writes()
        write_seam.mkdir(deployed.parent, parents=True, exist_ok=True)
        write_seam.write_text_lf(deployed, "a\n")
        assert stage_lockfile(lock, "lockfile_version: '1'\n")
        transaction.rollback()
        raise RuntimeError("failed after deploy")

    assert not lock.exists()
    assert not (project / ".github").exists()


@pytest.mark.parametrize("lock_commits", [True, False])
def test_the_journal_settles_only_when_the_staged_lockfile_reaches_disk(
    tmp_path: Path, apm_home: Path, lock_commits: bool
) -> None:
    project = tmp_path / "project"
    lock = project / "apm.lock.yaml"
    deployed = project / "a.md"
    transaction = _transaction(project)

    with pytest.raises(KeyboardInterrupt) if not lock_commits else _no_error():
        with lockfile_write_scope(LockfileWriter.INSTALL):
            transaction.journal_deploy_writes()
            write_seam.write_text_lf(deployed, "a\n")
            stage_lockfile(lock, "lockfile_version: '1'\n")
            transaction.release_deploy_targets()
            if not lock_commits:
                raise KeyboardInterrupt
    transaction.rollback()

    assert lock.exists() is lock_commits
    assert deployed.exists() is lock_commits
    assert not (apm_home / "install-snapshots").exists()


def test_a_sigterm_dropped_before_a_frozen_commit_restores_the_deploys(
    tmp_path: Path, apm_home: Path
) -> None:
    """--frozen writes no lockfile, so nothing settled the journal: a dropped SIGTERM rolls
    the deploys back instead of settling them (#6457)."""
    from apm_cli.core.termination import request_termination
    from apm_cli.models.results import InstallResult

    project = tmp_path / "project"
    deployed = project / "a.md"
    transaction = _transaction(project)
    transaction.journal_deploy_writes()
    write_seam.write_text_lf(deployed, "a\n")
    with contextlib.suppress(KeyboardInterrupt):  # what Python does inside a finalizer
        request_termination()

    with pytest.raises(KeyboardInterrupt):
        transaction.commit(InstallResult())

    assert not deployed.exists()
    assert not transaction.committed


class _no_error:
    def __enter__(self) -> None:
        return None

    def __exit__(self, *_exc: object) -> bool:
        return False


def test_the_next_install_replays_only_its_own_abandoned_journals(
    tmp_path: Path, apm_home: Path
) -> None:
    """#4863: a killed install's journal is replayed for its root; others stay."""
    from apm_cli.install.deploy_snapshot import DeployJournal

    store_parent = apm_home / "install-snapshots"
    project, other = tmp_path / "project", tmp_path / "other"
    for root in (project, other):
        root.mkdir()
    created, foreign = project / ".kiro" / "a.md", other / "b.md"
    for root, path in ((project, created), (other, foreign)):
        journal = DeployJournal(store_parent, root=root)
        journal.record(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"deployed by a killed install\n")
        journal.after_write(path)
    retained = store_parent / "retained-needed"
    retained.mkdir()
    (retained / "0").write_bytes(b"prior\n")
    transaction = _transaction(project, acquire_lock=True)

    transaction.rollback()

    assert not created.exists() and not created.parent.exists()
    assert foreign.read_bytes() == b"deployed by a killed install\n"
    assert sorted(p.name.split("-")[0] for p in store_parent.iterdir()) == ["deploy", "retained"]
    assert (retained / "0").read_bytes() == b"prior\n"


def test_receipts_under_apm_home_replay_without_a_ledger_row(
    tmp_path: Path, apm_home: Path
) -> None:
    """APM-home metadata restores when it re-hashes as journaled; root paths need the ledger."""
    from apm_cli.install.deploy_snapshot import (
        DeployJournal,
        JournalReplayError,
        replay_abandoned_journals,
    )

    project = tmp_path / "project"
    receipt, deployed = apm_home / "deployment-receipts" / "r.json", project / "a.md"
    for path in (receipt, deployed):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"prior\n")
    journal = DeployJournal(apm_home / "install-snapshots", root=project)
    for path in (receipt, deployed):
        journal.record(path)
        path.write_bytes(b"killed\n")

    with pytest.raises(JournalReplayError, match="kept") as kept:
        replay_abandoned_journals(
            apm_home / "install-snapshots", project, dict, receipts=_receipts(apm_home)
        )

    assert kept.value.issues == [("a.md", "the deployment ledger does not record these bytes")]
    assert receipt.read_bytes() == deployed.read_bytes() == b"killed\n"


def _journaled_receipt(apm_home: Path, project: Path) -> tuple[Path, Path]:
    """A killed install's journal holding one receipt it rewrote; return (receipt, store)."""
    from apm_cli.install.deploy_snapshot import DeployJournal

    receipt = apm_home / "deployment-receipts" / "r.json"
    receipt.parent.mkdir(parents=True, exist_ok=True)
    receipt.write_bytes(b"prior\n")
    project.mkdir(exist_ok=True)
    journal = DeployJournal(apm_home / "install-snapshots", root=project)
    journal.record(receipt)
    receipt.write_bytes(b"killed\n")
    journal.after_write(receipt)
    assert journal.store is not None
    return receipt, journal.store


def _retarget(store: Path, path: str) -> None:
    """Point the journal's one unit at *path* (relative to APM home)."""
    import json

    manifest = store / "journal.jsonl"
    lines = [json.loads(line) for line in manifest.read_text().splitlines()]
    lines[1]["path"] = path
    manifest.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")


def test_a_receipt_is_restored_from_its_journal_copy(tmp_path: Path, apm_home: Path) -> None:
    from apm_cli.install.deploy_snapshot import replay_abandoned_journals

    project = tmp_path / "project"
    receipt, _store = _journaled_receipt(apm_home, project)

    outcome = replay_abandoned_journals(
        apm_home / "install-snapshots", project, dict, receipts=_receipts(apm_home)
    )

    assert (outcome.restored, outcome.kept) == (1, ())
    assert receipt.read_bytes() == b"prior\n"


def test_a_receipt_whose_copy_does_not_match_its_hash_is_not_restored(
    tmp_path: Path, apm_home: Path
) -> None:
    from apm_cli.install.deploy_snapshot import JournalReplayError, replay_abandoned_journals

    project = tmp_path / "project"
    receipt, store = _journaled_receipt(apm_home, project)
    (store / "0").write_bytes(b"forged\n")

    with pytest.raises(JournalReplayError) as kept:
        replay_abandoned_journals(
            apm_home / "install-snapshots", project, dict, receipts=_receipts(apm_home)
        )

    assert kept.value.issues == [
        ("deployment-receipts/r.json", "journal copy does not match its recorded hash")
    ]
    assert receipt.read_bytes() == b"killed\n"


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
@pytest.mark.parametrize(
    "escape",
    [
        "dotdot",
        "symlinked-dir",
        "outside-receipts",
        "another-store",
        "symlinked-receipt",
        "absolute",
        "drive",
    ],
)
def test_a_receipt_path_leaving_the_receipts_directory_is_refused(
    tmp_path: Path, apm_home: Path, escape: str
) -> None:
    from apm_cli.install.deploy_snapshot import JournalReplayError, replay_abandoned_journals

    project = tmp_path / "project"
    receipt, store = _journaled_receipt(apm_home, project)
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "r.json"
    victim.write_bytes(b"not apm's\n")
    config = apm_home / "config.json"
    config.write_bytes(b"user config\n")
    path = {
        "dotdot": "deployment-receipts/../../outside/r.json",
        "symlinked-dir": "deployment-receipts/linked/r.json",
        "outside-receipts": "config.json",
        "another-store": f"install-snapshots/{store.name}/0",
        "symlinked-receipt": "deployment-receipts/link.json",
        "absolute": str(victim),
        "drive": "C:/outside/r.json",
    }[escape]
    (apm_home / "deployment-receipts" / "linked").symlink_to(outside, target_is_directory=True)
    (apm_home / "deployment-receipts" / "link.json").symlink_to(victim)
    _retarget(store, path)

    with pytest.raises(JournalReplayError) as kept:
        replay_abandoned_journals(
            apm_home / "install-snapshots", project, dict, receipts=_receipts(apm_home)
        )

    assert [p for p, _reason in kept.value.issues] == [path]
    assert not kept.value.applied
    assert victim.read_bytes() == b"not apm's\n"
    assert config.read_bytes() == b"user config\n"
    assert receipt.read_bytes() == b"killed\n"


@pytest.mark.parametrize(
    "path", ["../outside.md", "/tmp/outside.md", "C:/outside.md", "C:outside.md", "\\\\host\\share"]
)
def test_a_deploy_root_path_that_is_absolute_or_escapes_is_refused(
    tmp_path: Path, apm_home: Path, path: str
) -> None:
    import json

    from apm_cli.install.deploy_snapshot import (
        DeployJournal,
        JournalReplayError,
        replay_abandoned_journals,
    )

    project = tmp_path / "project"
    deployed = project / "a.md"
    project.mkdir()
    journal = DeployJournal(apm_home / "install-snapshots", root=project)
    journal.record(deployed)
    deployed.write_bytes(b"killed\n")
    assert journal.store is not None
    manifest = journal.store / "journal.jsonl"
    header, unit = (json.loads(line) for line in manifest.read_text().splitlines())
    unit["path"] = path
    manifest.write_text(f"{json.dumps(header)}\n{json.dumps(unit)}\n", encoding="utf-8")

    with pytest.raises(JournalReplayError) as kept:
        replay_abandoned_journals(
            apm_home / "install-snapshots", project, dict, receipts=_receipts(apm_home)
        )

    assert kept.value.issues == [(path, "journal path escapes the deploy root")]
    assert deployed.read_bytes() == b"killed\n"


def _replay(apm_home: Path, project: Path, ledger=dict):
    from apm_cli.install.deploy_snapshot import replay_abandoned_journals

    return replay_abandoned_journals(
        apm_home / "install-snapshots", project, ledger, receipts=_receipts(apm_home)
    )


def _killed_journal(apm_home: Path, project: Path, path: Path, *, seal: bool = True):
    """Journal *path*, then overwrite it as a killed install would."""
    from apm_cli.install.deploy_snapshot import DeployJournal

    project.mkdir(parents=True, exist_ok=True)
    journal = DeployJournal(apm_home / "install-snapshots", root=project)
    journal.record(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"killed\n")
    if seal:
        journal.after_write(path)
    assert journal.store is not None
    return journal.store


@pytest.mark.parametrize("committed", [True, False], ids=["lock-committed", "not-committed"])
def test_a_settled_commit_is_reported_so_the_rerun_finishes_it(
    tmp_path: Path, apm_home: Path, committed: bool
) -> None:
    """#7007: a killed run whose lockfile committed settles (its bytes stand) and the
    replay reports it, so the command runs its install pass and the run's after-commit
    steps (the personal overlay receipt) happen; an uncommitted journal restores and
    reports nothing settled."""
    from apm_cli.commands.update import _reconcile_note
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.deploy_replay_state import (
        clear_settled_commit,
        note_settled_commit,
        recall_settled_commit,
    )
    from apm_cli.install.deploy_snapshot import DeployJournal, replay_abandoned_journals

    project = tmp_path / "project"
    deployed = project / "a.md"
    project.mkdir(parents=True)
    journal = DeployJournal(apm_home / "install-snapshots", root=project)
    journal.record(deployed)
    deployed.write_bytes(b"killed\n")
    journal.after_write(deployed)
    store = journal.store
    assert store is not None
    if committed:
        journal.mark_commit("lock-id")  # the killed run's lockfile reached disk

    outcome = replay_abandoned_journals(
        apm_home / "install-snapshots",
        project,
        dict,
        receipts=_receipts(apm_home),
        committed=lambda: "lock-id",
    )

    assert outcome.settled == (1 if committed else 0)
    assert deployed.exists() is committed
    assert not store.exists()
    snapshots = apm_home / "install-snapshots"
    with invocation_scope():
        if outcome.settled:
            note_settled_commit(project)
        note = _reconcile_note(False, False)
        # Durable until the install pass publishes: a recovery killed before then leaves it.
        assert len(list(snapshots.glob("settled-*"))) == outcome.settled
        clear_settled_commit(project)  # the publish step's after-commit action
    assert (note is not None) is committed, note
    # Negative control: a finished run leaves no marker, so the next command has nothing to finish.
    assert not list(snapshots.glob("settled-*"))
    with invocation_scope():
        recall_settled_commit(project)
        assert _reconcile_note(False, False) is None


@pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0, reason="needs POSIX folder permissions, non-root"
)
def test_a_settled_marker_that_cannot_be_removed_keeps_the_command_green(
    tmp_path: Path, apm_home: Path
) -> None:
    """#7007: the clear runs after the lockfile committed, so an unlink refused by the
    file system (EACCES) must not fail the command; the marker stays and the next command
    runs its install pass again, which converges."""
    from apm_cli.commands.update import _reconcile_note
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.deploy_replay_state import (
        clear_settled_commit,
        note_settled_commit,
        recall_settled_commit,
    )

    project = tmp_path / "project"
    project.mkdir()
    snapshots = apm_home / "install-snapshots"
    with invocation_scope():
        note_settled_commit(project)
        snapshots.chmod(0o500)
        try:
            clear_settled_commit(project)  # must not raise
        finally:
            snapshots.chmod(0o700)
    assert len(list(snapshots.glob("settled-*"))) == 1
    with invocation_scope():
        recall_settled_commit(project)
        assert _reconcile_note(False, False) is not None


def _settled_world(tmp_path: Path, apm_home: Path):
    """A project whose replay settled a killed run (#7007): its marker, and a run context
    whose personal publish steps record whether the marker still stood when they ran."""
    from types import SimpleNamespace

    from apm_cli.install.deploy_replay_state import note_settled_commit

    project = tmp_path / "project"
    project.mkdir()
    note_settled_commit(project)
    seen: list[bool] = []

    def step() -> None:
        seen.append(bool(list((apm_home / "install-snapshots").glob("settled-*"))))

    ctx = SimpleNamespace(project_root=project, apm_dir=project, personal_publish=[step])
    return ctx, step, seen


def test_a_settled_runs_marker_outlives_every_personal_publish_of_the_run(
    tmp_path: Path, apm_home: Path
) -> None:
    """#7007 review: post_deps_local publishes personal state twice (before and after
    the root .apm/ receipt is queued). The marker is cleared once, after the last batch,
    so a kill between the batches still leaves the run to finish."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.overlay_withhold import finish_settled_run, publish_established

    with invocation_scope():
        ctx, step, seen = _settled_world(tmp_path, apm_home)
        publish_established(ctx)
        ctx.personal_publish = [step]  # the root .apm/ receipt, queued between the calls
        publish_established(ctx)
        finish_settled_run(ctx)

    assert seen == [True, True]
    assert not list((apm_home / "install-snapshots").glob("settled-*"))


def test_a_frozen_recovery_keeps_its_marker_until_the_frozen_verdict(
    tmp_path: Path, apm_home: Path
) -> None:
    """#7007 review: a frozen install stages no lockfile, so its personal publish waits
    for the frozen verdict; the marker clear waits with it. A refused frozen run (its
    verdict never comes) keeps the marker; an accepted one clears it after publishing."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.frozen_withdrawal import frozen_capture
    from apm_cli.install.overlay_withhold import finish_settled_run, publish_established

    markers = apm_home / "install-snapshots"
    with invocation_scope():
        ctx, _step, seen = _settled_world(tmp_path, apm_home)
        with frozen_capture(tmp_path / "project" / "apm.lock.yaml") as withheld:
            publish_established(ctx)
            finish_settled_run(ctx)
            assert len(list(markers.glob("settled-*"))) == 1  # nothing ran before the verdict
        for action in withheld.accepted:  # the frozen install is accepted
            action()

    assert seen == [True]
    assert not list(markers.glob("settled-*"))


def _tree(root: Path) -> dict[str, bytes | None]:
    """Every path under *root* with its bytes (``None`` for a folder): a whole-tree oracle."""
    return {
        entry.relative_to(root).as_posix(): None if entry.is_dir() else entry.read_bytes()
        for entry in sorted(root.rglob("*"))
    }


def test_shared_config_the_ledger_does_not_claim_keeps_the_journal(
    tmp_path: Path, apm_home: Path
) -> None:
    """Shared settings outside the ledger, with no config file record: kept and reported (#5009)."""
    from apm_cli.install.deploy_snapshot import JournalReplayError

    project = tmp_path / "project"
    settings = project / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_bytes(b'{"hooks": {}}\n')
    _killed_journal(apm_home, project, settings)

    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project)

    assert kept.value.issues == [
        (".claude/settings.json", "the deployment ledger does not record these bytes")
    ]
    assert settings.read_bytes() == b"killed\n"
    assert kept.value.store.name.startswith("retained-")


def test_a_receipts_directory_the_killed_install_created_is_removed(
    tmp_path: Path, apm_home: Path
) -> None:
    from apm_cli.install.deploy_snapshot import DeployJournal

    project = tmp_path / "project"
    project.mkdir()
    receipts = _receipts(apm_home)
    journal = DeployJournal(apm_home / "install-snapshots", root=project)
    journal.record(receipts, contents=False)
    receipts.mkdir(parents=True)
    journal.after_write(receipts)
    journal.record(receipts / "r.json")
    (receipts / "r.json").write_bytes(b"killed\n")
    journal.after_write(receipts / "r.json")

    outcome = _replay(apm_home, project)

    assert (outcome.restored, outcome.kept) == (1, ())
    assert not receipts.exists()


def test_a_path_journaled_before_its_write_restores_without_a_gate_seal(
    tmp_path: Path, apm_home: Path
) -> None:
    """Killed before any gate seal: the journal line itself seals the path."""
    project = tmp_path / "project"
    created = project / "a.md"
    _killed_journal(apm_home, project, created, seal=False)

    outcome = _replay(apm_home, project)

    assert (outcome.restored, outcome.kept) == (1, ())
    assert not created.exists()


def test_an_unreadable_ledger_keeps_the_journal(tmp_path: Path, apm_home: Path) -> None:
    from apm_cli.install.deploy_snapshot import JournalReplayError, LedgerUnavailable

    project = tmp_path / "project"
    created = project / "a.md"
    _killed_journal(apm_home, project, created)

    def unreadable():
        raise LedgerUnavailable(project / "apm.lock.yaml", "the lockfile cannot be read: bad")

    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project, unreadable)

    assert kept.value.issues == [
        (str(project / "apm.lock.yaml"), "the lockfile cannot be read: bad")
    ]
    assert created.read_bytes() == b"killed\n"


def test_a_directory_restores_only_when_the_ledger_records_all_its_files(
    tmp_path: Path, apm_home: Path
) -> None:
    from apm_cli.install.deploy_snapshot import DeployJournal, JournalReplayError
    from apm_cli.utils.content_hash import compute_file_hash

    project = tmp_path / "project"
    skill = project / ".kiro" / "skills" / "s"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_bytes(b"prior\n")
    digest = compute_file_hash(skill / "SKILL.md")
    journal = DeployJournal(apm_home / "install-snapshots", root=project)
    journal.record(skill)
    (skill / "SKILL.md").write_bytes(b"killed\n")
    journal.after_write(skill / "SKILL.md")
    ledger = {".kiro/skills/s/SKILL.md": digest, ".kiro/skills/s/extra.md": digest}

    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project, lambda: ledger)

    assert kept.value.issues == [
        (".kiro/skills/s", "the deployment ledger records other files under this directory")
    ]
    assert (skill / "SKILL.md").read_bytes() == b"killed\n"


@pytest.mark.parametrize(
    "mutation",
    [
        {"path": "./a.md"},
        {"path": "."},
        {"path": "x//a.md"},
        {"ancestors": 1},
        {"ancestors": [3]},
        {"kind": "file", "copy": ["0"], "hash": "sha256:0"},
        {"path": "x\\a.md"},
        {"ancestors": ["other"]},
        {"expected": []},
    ],
    ids=[
        "dot-slash",
        "dot",
        "double-slash",
        "ancestors-int",
        "ancestor-int",
        "copy-list",
        "backslash",
        "unrelated-ancestor",
        "expected-list",
    ],
)
def test_a_malformed_unit_keeps_the_journal(tmp_path: Path, apm_home: Path, mutation: dict) -> None:
    import json

    from apm_cli.install.deploy_snapshot import JournalReplayError

    project = tmp_path / "project"
    created = project / "a.md"
    store = _killed_journal(apm_home, project, created)
    manifest = store / "journal.jsonl"
    lines = [json.loads(line) for line in manifest.read_text().splitlines()]
    lines[1].update(mutation)
    manifest.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")

    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project)

    [(_path, reason)] = kept.value.issues
    assert "ledger" not in reason, reason
    assert not kept.value.applied
    assert created.read_bytes() == b"killed\n"


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_symlinked_receipts_directory_is_refused(tmp_path: Path, apm_home: Path) -> None:
    from apm_cli.install.deploy_snapshot import JournalReplayError

    project = tmp_path / "project"
    outside = tmp_path / "outside"
    outside.mkdir()
    receipt, _store = _journaled_receipt(apm_home, project)
    real = receipt.parent.rename(tmp_path / "moved")
    for item in real.iterdir():
        item.rename(outside / item.name)
    _receipts(apm_home).symlink_to(outside, target_is_directory=True)

    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project)

    assert kept.value.issues == [
        ("deployment-receipts/r.json", "journal path escapes the deploy root")
    ]
    assert (outside / "r.json").read_bytes() == b"killed\n"


def test_a_user_edit_to_a_json_config_killed_before_its_seal_is_kept(
    tmp_path: Path, apm_home: Path
) -> None:
    """A JSON write names the bytes it will leave: other bytes there are a user's (#4863)."""
    from apm_cli.install.deploy_snapshot import DeployJournal
    from apm_cli.integration import write_seam

    project = tmp_path / "project"
    config = project / ".cursor" / "mcp.json"
    config.parent.mkdir(parents=True)
    journal = DeployJournal(apm_home / "install-snapshots", root=project)

    def record(path: Path, contents: bool, expected: str | None, size: int | None = None) -> None:
        journal.record(path, contents=contents, expected=expected)

    # Killed after the write and before its post-write seal: no after-listener.
    write_seam.listen(record)
    try:
        write_seam.write_json_config(
            config, {"mcpServers": {"apm": {}}}, default_trailing_newline=True
        )
    finally:
        write_seam.stop_listening(record)
    config.write_text('{"mine": true}\n', encoding="utf-8")

    outcome = _replay(apm_home, project)

    assert outcome.kept == ((".cursor/mcp.json", "it changed after the interrupted install"),)
    assert config.read_text(encoding="utf-8") == '{"mine": true}\n'


def test_a_user_edit_to_hook_settings_killed_before_their_seal_is_kept(
    tmp_path: Path, apm_home: Path
) -> None:
    """The hook settings write names its bytes, so a user's later edit is kept (#4863)."""
    import json

    from apm_cli.install.deploy_snapshot import DeployJournal
    from apm_cli.integration import write_seam
    from apm_cli.integration.hook_integrator import HookIntegrator
    from apm_cli.utils.content_hash import compute_file_hash

    project = tmp_path / "project"
    settings = project / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    hooks = {"evt": [{"command": "x", "_apm_source": "pkg"}, {"command": "y"}]}
    settings.write_text(json.dumps({"theme": "dark", "hooks": hooks}), encoding="utf-8")
    # The ledger vouches for the prior bytes, so only the seal decides.
    ledger = {".claude/settings.json": compute_file_hash(settings)}
    journal = DeployJournal(apm_home / "install-snapshots", root=project)

    def record(path: Path, contents: bool, expected: str | None, size: int | None = None) -> None:
        journal.record(path, contents=contents, expected=expected)

    # Killed after the settings write and before its post-write seal.
    write_seam.listen(record)
    try:
        HookIntegrator._clean_apm_entries_from_json(settings, {"files_removed": 0})
    finally:
        write_seam.stop_listening(record)
    settings.write_text('{"theme": "light"}\n', encoding="utf-8")

    outcome = _replay(apm_home, project, lambda: ledger)

    assert outcome.kept == ((".claude/settings.json", "it changed after the interrupted install"),)
    assert settings.read_text(encoding="utf-8") == '{"theme": "light"}\n'


@pytest.mark.parametrize("sealed", [True, False], ids=["after-its-seal", "before-its-seal"])
def test_a_line_ending_only_edit_after_the_kill_is_kept(
    tmp_path: Path, apm_home: Path, sealed: bool
) -> None:
    """Seals and expected hashes are byte-exact: CRLF over APM's LF is a user's edit."""
    from apm_cli.install.deploy_snapshot import DeployJournal

    project = tmp_path / "project"
    written = project / "a.md"
    project.mkdir()
    journal = DeployJournal(apm_home / "install-snapshots", root=project)

    def record(path: Path, contents: bool, expected: str | None, size: int | None = None) -> None:
        journal.record(path, contents=contents, expected=expected)

    write_seam.listen(record, journal.after_write if sealed else None)
    try:
        write_seam.write_text_lf(written, "one\ntwo\n")
    finally:
        write_seam.stop_listening(record)
    written.write_bytes(b"one\r\ntwo\r\n")

    outcome = _replay(apm_home, project)

    assert outcome.kept == (("a.md", "it changed after the interrupted install"),)
    assert written.read_bytes() == b"one\r\ntwo\r\n"


@pytest.mark.parametrize(
    "write",
    [
        lambda p: write_seam.write_text(p, "a\nb\r\n"),
        lambda p: write_seam.write_text(p, "a\nb\r\n", newline=""),
        lambda p: write_seam.write_text(p, "a\nb\n", newline="\r\n"),
        lambda p: write_seam.write_text_lf(p, "a\r\nb\n"),
        lambda p: write_seam.atomic_write_text(p, "a\r\nb\n"),
        lambda p: write_seam.atomic_write_text(p, "a\r\nb\n", normalize_line_endings=False),
        lambda p: write_seam.write_json_config(p, {"a": 1}, default_trailing_newline=True),
    ],
    ids=["text", "text-as-is", "text-crlf", "text-lf", "atomic", "atomic-as-is", "json"],
)
def test_each_seam_writer_expects_the_exact_bytes_it_leaves(tmp_path: Path, write) -> None:
    """On every platform, a write's expected hash is the hash of the bytes on disk."""
    from apm_cli.utils.content_hash import exact_hash_of_bytes

    target = tmp_path / "f.txt"
    seen: list[str | None] = []

    def record(path: Path, contents: bool, expected: str | None, size: int | None = None) -> None:
        seen.append(expected)

    write_seam.listen(record)
    try:
        write(target)
    finally:
        write_seam.stop_listening(record)

    assert seen == [exact_hash_of_bytes(target.read_bytes())]


def test_a_kill_before_a_repeated_write_starts_restores_the_sealed_bytes(
    tmp_path: Path, apm_home: Path
) -> None:
    """A pending write keeps the last seal: APM's earlier bytes are still APM's."""
    from apm_cli.install.deploy_snapshot import DeployJournal

    project = tmp_path / "project"
    created = project / "a.md"
    project.mkdir()
    journal = DeployJournal(apm_home / "install-snapshots", root=project)

    def record(path: Path, contents: bool, expected: str | None, size: int | None = None) -> None:
        journal.record(path, contents=contents, expected=expected)

    write_seam.listen(record, journal.after_write)
    try:
        write_seam.write_text_lf(created, "first\n")
    finally:
        write_seam.stop_listening(record)
    # The repeated write is journaled, then the kill lands before any byte changes.
    journal.record(created, expected="sha256:" + "0" * 64)

    outcome = _replay(apm_home, project)

    assert (outcome.restored, outcome.kept) == (1, ())
    assert not created.exists()


def test_a_deeply_nested_journal_header_is_kept_and_named(tmp_path: Path, apm_home: Path) -> None:
    from apm_cli.install.deploy_snapshot import JournalReplayError

    project = tmp_path / "project"
    created = project / "a.md"
    store = _killed_journal(apm_home, project, created)
    lines = (store / "journal.jsonl").read_text(encoding="utf-8").splitlines()
    nested = "[" * 100000 + "]" * 100000
    (store / "journal.jsonl").write_text("\n".join([nested, *lines[1:]]) + "\n", encoding="utf-8")

    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project)

    assert kept.value.issues == [(str(store), "journal manifest is nested too deeply")]
    assert kept.value.store.name.startswith("retained-")
    assert created.read_bytes() == b"killed\n"


def test_a_journal_of_another_workspace_sharing_the_root_is_left_alone(
    tmp_path: Path, apm_home: Path
) -> None:
    """User scope and a project at HOME share a deploy root, not a ledger."""
    from apm_cli.install.deploy_snapshot import DeployJournal, replay_abandoned_journals

    project = tmp_path / "home"
    created = project / "a.md"
    project.mkdir()
    journal = DeployJournal(
        apm_home / "install-snapshots", root=project, workspace=tmp_path / "home" / ".apm"
    )
    journal.record(created)
    created.write_bytes(b"killed\n")
    journal.after_write(created)

    outcome = replay_abandoned_journals(
        apm_home / "install-snapshots",
        project,
        dict,
        receipts=_receipts(apm_home),
        workspace=project,
    )

    assert outcome.restored == 0
    assert created.read_bytes() == b"killed\n"
    assert journal.store is not None and journal.store.is_dir()


def test_a_lock_only_transaction_never_replays_a_journal(tmp_path: Path, apm_home: Path) -> None:
    """``apm lock`` changes no deployed file, not even to replay (#4863)."""
    from apm_cli.install.transaction import InstallTransaction

    project = tmp_path / "project"
    created = project / "a.md"
    store = _killed_journal(apm_home, project, created)

    transaction = InstallTransaction(
        manifest_path=project / "apm.yml",
        apm_modules_dir=project / "apm_modules",
        validation=None,
        logger=None,
        recover_deploys=False,
    )
    transaction.rollback()

    assert created.read_bytes() == b"killed\n"
    assert store.is_dir()


@pytest.mark.parametrize("flag", ["dry_run", "lockfile_only"])
def test_a_preview_or_lock_only_pipeline_never_replays_a_journal(
    tmp_path: Path, apm_home: Path, monkeypatch: pytest.MonkeyPatch, flag: str
) -> None:
    """A direct preview or lock-only pipeline call changes no deployed file (#4863)."""
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.transaction import transactional_pipeline

    project = tmp_path / "project"
    created = project / "a.md"
    store = _killed_journal(apm_home, project, created)
    monkeypatch.chdir(project)

    transactional_pipeline(lambda **_kwargs: None)(
        scope=InstallScope.PROJECT, logger=None, **{flag: True}
    )

    assert created.read_bytes() == b"killed\n"
    assert store.is_dir()


def test_a_journal_without_a_manifest_is_reclaimed(tmp_path: Path, apm_home: Path) -> None:
    """A fast apply's in-memory journal records nothing to replay: reclaimed, as before."""
    from apm_cli.install.deploy_snapshot import has_abandoned_journals

    store = apm_home / "install-snapshots" / "deploy-fast"
    store.mkdir(parents=True)
    (store / "0").write_bytes(b"prior lockfile\n")
    assert has_abandoned_journals(store.parent)

    outcome = _replay(apm_home, tmp_path)

    assert outcome.restored == 0
    assert not store.parent.exists()


@pytest.mark.parametrize(
    ("store", "counts"),
    [("own", True), ("another-workspace", False), ("unreadable", True), ("no-manifest", True)],
)
def test_an_abandoned_journal_counts_only_where_replay_would_handle_it(
    tmp_path: Path, apm_home: Path, store: str, counts: bool
) -> None:
    """The fast path asks the replay owner's question: would this install replay it? (#5064)"""
    from apm_cli.install.deploy_snapshot import has_abandoned_journals

    project, other = tmp_path / "project", tmp_path / "other"
    root = other if store == "another-workspace" else project
    kept = _killed_journal(apm_home, root, root / "a.md")
    if store == "unreadable":
        (kept / "journal.jsonl").write_text("not json\n", encoding="utf-8")
    if store == "no-manifest":
        (kept / "journal.jsonl").unlink()

    assert has_abandoned_journals(kept.parent, project, workspace=project) is counts
    assert has_abandoned_journals(kept.parent)
    assert kept.is_dir(), "asking never touches the journal"
    assert (root / "a.md").read_bytes() == b"killed\n"


def test_a_malformed_seal_keeps_the_journal(tmp_path: Path, apm_home: Path) -> None:
    import json

    from apm_cli.install.deploy_snapshot import JournalReplayError

    project = tmp_path / "project"
    created = project / "d" / "a.md"
    store = _killed_journal(apm_home, project, created)
    with open(store / "journal.jsonl", "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"sealed": 0, "sub": "", "state": {"dir": 1}}) + "\n")

    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project)

    assert kept.value.issues == [(str(store), "journal manifest holds a malformed write event")]
    assert created.read_bytes() == b"killed\n"


def test_an_unreadable_copy_keeps_the_journal(
    tmp_path: Path, apm_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.install import deploy_snapshot
    from apm_cli.install.deploy_snapshot import JournalReplayError
    from apm_cli.utils.content_hash import compute_file_hash

    project = tmp_path / "project"
    target = project / "a.md"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"prior\n")
    ledger = {"a.md": compute_file_hash(target)}
    _killed_journal(apm_home, project, target)

    def unreadable(_path: Path) -> str:
        raise PermissionError("denied")

    monkeypatch.setattr(deploy_snapshot, "compute_file_hash", unreadable)
    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project, lambda: ledger)

    assert kept.value.issues == [("a.md", "journal copy unreadable: denied")]
    assert not kept.value.applied


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_a_mode_set_through_the_seam_is_part_of_what_apm_wrote(
    tmp_path: Path, apm_home: Path
) -> None:
    """A chmod after a copy is sealed, so replay removes APM's executable (#4863)."""
    from apm_cli.install.deploy_snapshot import DeployJournal
    from apm_cli.integration import write_seam

    project = tmp_path / "project"
    source, deployed = tmp_path / "run.sh", project / "bin" / "run.sh"
    source.write_bytes(b"#!/bin/sh\n")
    project.mkdir()
    journal = DeployJournal(apm_home / "install-snapshots", root=project)

    def record(path: Path, contents: bool, expected: str | None, size: int | None = None) -> None:
        journal.record(path, contents=contents, expected=expected)

    write_seam.listen(record, journal.after_write)
    try:
        write_seam.mkdir(deployed.parent, parents=True, exist_ok=True)
        write_seam.copy2(source, deployed)
        write_seam.chmod(deployed, 0o700)
    finally:
        write_seam.stop_listening(record)

    outcome = _replay(apm_home, project)

    assert outcome.kept == ()
    assert not deployed.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_a_directory_mode_changed_after_the_kill_keeps_the_directory(
    tmp_path: Path, apm_home: Path
) -> None:
    from apm_cli.install.deploy_snapshot import DeployJournal

    project = tmp_path / "project"
    project.mkdir()
    created = project / ".kiro" / "agents"
    journal = DeployJournal(apm_home / "install-snapshots", root=project)
    journal.record(created, contents=False, expected="dir")
    created.mkdir(parents=True)
    journal.after_write(created)
    journal.record(created / "a.md", expected=None)
    (created / "a.md").write_bytes(b"apm\n")
    journal.after_write(created / "a.md")
    created.chmod(0o700)

    outcome = _replay(apm_home, project)

    assert outcome.kept == ((".kiro/agents", "it changed after the interrupted install"),)
    assert (created / "a.md").read_bytes() == b"apm\n"


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_a_mode_changed_after_the_kill_keeps_the_file(tmp_path: Path, apm_home: Path) -> None:
    """A seal fingerprints modes too: a chmod after the kill is a user's change."""
    from apm_cli.utils.content_hash import compute_file_hash

    project = tmp_path / "project"
    script = project / "run.sh"
    script.parent.mkdir(parents=True)
    script.write_bytes(b"prior\n")
    ledger = {"run.sh": compute_file_hash(script)}
    _killed_journal(apm_home, project, script)
    script.chmod(0o700)

    outcome = _replay(apm_home, project, lambda: ledger)

    assert outcome.kept == (("run.sh", "it changed after the interrupted install"),)
    assert script.read_bytes() == b"killed\n"


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_journal_path_through_a_symlink_alias_is_refused(tmp_path: Path, apm_home: Path) -> None:
    import json

    from apm_cli.install.deploy_snapshot import JournalReplayError

    project = tmp_path / "project"
    claimed = project / ".kiro" / "claimed.md"
    claimed.parent.mkdir(parents=True)
    claimed.write_bytes(b"committed\n")
    (project / "alias").symlink_to(project / ".kiro", target_is_directory=True)
    store = _killed_journal(apm_home, project, project / "new.md")
    manifest = store / "journal.jsonl"
    lines = [json.loads(line) for line in manifest.read_text().splitlines()]
    lines[1]["path"] = "alias/claimed.md"
    manifest.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")

    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project, lambda: {".kiro/claimed.md": None})

    assert kept.value.issues == [("alias/claimed.md", "journal path escapes the deploy root")]
    assert claimed.read_bytes() == b"committed\n"


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_replay_restores_a_file_with_its_mode(tmp_path: Path, apm_home: Path) -> None:
    from apm_cli.install.deploy_snapshot import DeployJournal, replay_abandoned_journals
    from apm_cli.utils.content_hash import compute_file_hash

    project = tmp_path / "project"
    hook = project / ".github" / "hooks" / "run.sh"
    hook.parent.mkdir(parents=True)
    hook.write_bytes(b"#!/bin/sh\necho prior\n")
    hook.chmod(0o700)
    ledger = {".github/hooks/run.sh": compute_file_hash(hook)}
    journal = DeployJournal(apm_home / "install-snapshots", root=project)
    journal.record(hook)
    hook.write_bytes(b"#!/bin/sh\necho killed\n")
    hook.chmod(0o755)
    journal.after_write(hook)

    restored = replay_abandoned_journals(
        apm_home / "install-snapshots", project, lambda: ledger, receipts=_receipts(apm_home)
    )

    assert (restored.restored, restored.kept) == (1, ())
    assert hook.read_bytes() == b"#!/bin/sh\necho prior\n"
    assert hook.stat().st_mode & 0o777 == 0o700
    assert not (apm_home / "install-snapshots").exists()


def test_rollback_removes_only_empty_target_roots_the_attempt_created(tmp_path: Path) -> None:
    """#4159: created roots left empty go; anything else stays."""
    project = tmp_path / "project"
    project.mkdir()
    empty_root = project / ".github"
    used_root = project / ".claude"
    preexisting = project / ".cursor"
    for root in (empty_root, used_root, preexisting):
        root.mkdir()
    (used_root / "user.md").write_bytes(b"mine\n")
    transaction = _transaction(project)
    transaction.track_created_target_roots([empty_root, used_root])

    transaction.rollback()

    assert not empty_root.exists()
    assert (used_root / "user.md").read_bytes() == b"mine\n"
    assert preexisting.is_dir()


def test_a_marked_store_survives_the_reaper_when_its_rename_fails(
    tmp_path: Path, apm_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.install.deploy_snapshot import DeployJournal, replay_abandoned_journals

    target = tmp_path / "a.md"
    target.write_bytes(b"prior\n")
    journal = DeployJournal(apm_home / "install-snapshots")
    journal.record(target)

    def refuse(_self: Path, _target: Path) -> None:
        raise OSError("rename refused")

    monkeypatch.setattr(Path, "rename", refuse)
    retained = journal._retain()
    monkeypatch.undo()
    replay_abandoned_journals(
        apm_home / "install-snapshots", tmp_path, dict, receipts=_receipts(apm_home)
    )

    assert retained.name.startswith("deploy-")
    assert (retained / "0").read_bytes() == b"prior\n"


def test_an_append_through_a_symlink_restores_its_destination(
    tmp_path: Path, apm_home: Path
) -> None:
    project = tmp_path / "project"
    shared = tmp_path / "shared.gitignore"
    shared.write_bytes(b"node_modules/\n")
    project.mkdir()
    (project / ".gitignore").symlink_to(shared)
    transaction = _transaction(project)
    transaction.journal_deploy_writes()

    with write_seam.open_for_write(project / ".gitignore", "a") as handle:
        handle.write("apm_modules/\n")
    transaction.rollback()

    assert shared.read_bytes() == b"node_modules/\n"
    assert (project / ".gitignore").is_symlink()
    assert (project / ".gitignore").resolve() == shared.resolve()


def test_a_rollback_with_nothing_deployed_discards_the_staged_lockfile(
    tmp_path: Path, apm_home: Path
) -> None:
    project = tmp_path / "project"
    lock = project / "apm.lock.yaml"
    transaction = _transaction(project)

    with pytest.raises(RuntimeError), lockfile_write_scope(LockfileWriter.INSTALL):
        transaction.journal_deploy_writes()
        assert stage_lockfile(lock, "lockfile_version: '1'\n")
        transaction.rollback()
        raise RuntimeError("failed with nothing deployed")

    assert not lock.exists()


def test_the_journal_settles_before_a_failing_post_commit_action(
    tmp_path: Path, apm_home: Path
) -> None:
    from apm_cli.deps.lockfile_write_authority import after_lockfile_commit

    project = tmp_path / "project"
    lock = project / "apm.lock.yaml"
    deployed = project / "a.md"
    transaction = _transaction(project)

    def bind_claims() -> None:
        raise RuntimeError("claim binding failed")

    with pytest.raises(RuntimeError), lockfile_write_scope(LockfileWriter.INSTALL):
        transaction.journal_deploy_writes()
        write_seam.write_text_lf(deployed, "a\n")
        stage_lockfile(lock, "lockfile_version: '1'\n")
        after_lockfile_commit(bind_claims)
        transaction.release_deploy_targets()
    transaction.rollback()

    # The lockfile reached disk and records the deploy, so rollback keeps it.
    assert lock.exists()
    assert deployed.read_bytes() == b"a\n"


def test_a_rolled_back_install_restores_an_mcp_config_it_wrote(
    tmp_path: Path, apm_home: Path
) -> None:
    """#4594: an MCP config written before a later service failure is restored."""
    from apm_cli.adapters.client.config_journal import journal_config_write

    project = tmp_path / "project"
    config = project / ".cursor" / "mcp.json"
    config.parent.mkdir(parents=True)
    config.write_bytes(b'{"mcpServers": {"mine": {"command": "x"}}}\n')
    created = project / ".gemini" / "settings.json"
    transaction = _transaction(project)
    transaction.journal_deploy_writes()

    journal_config_write(config, '{"mcpServers": {"mine": {}, "apm-srv": {}}}\n')
    config.write_bytes(b'{"mcpServers": {"mine": {}, "apm-srv": {}}}\n')
    journal_config_write(created, "{}\n")
    created.write_bytes(b"{}\n")
    transaction.rollback()

    assert config.read_bytes() == b'{"mcpServers": {"mine": {"command": "x"}}}\n'
    assert not (project / ".gemini").exists()


def _staging_install(project: Path, deployed: Path, key: str):
    """One InstallService run whose pipeline stages *deployed* for the deploy store."""
    from unittest.mock import MagicMock, patch

    from apm_cli.cache.deploy_store import stage
    from apm_cli.install.request import InstallRequest
    from apm_cli.install.service import InstallService
    from apm_cli.models.results import InstallResult

    transaction = _transaction(project)
    package = MagicMock()
    package.dependencies = {"apm": []}
    request = InstallRequest(
        apm_package=package, transaction=transaction, post_install_after_services=True
    )

    def pipeline(*_args, **_kwargs) -> InstallResult:
        stage(deployed, key)
        return InstallResult()

    with patch("apm_cli.install.pipeline.run_install_pipeline", side_effect=pipeline):
        result = InstallService().run(request)
    return transaction, result


@pytest.mark.parametrize("outcome", ["rolled-back", "committed", "committed-after-a-script"])
def test_deploy_store_evidence_waits_for_the_install_transaction(
    tmp_path: Path, apm_home: Path, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    from apm_cli.cache.deploy_store import DEPLOY_BUCKET, commit_staged
    from apm_cli.core.invocation_memo import forget_invocation_memos, invocation_scope
    from apm_cli.utils.content_hash import canonical_digest

    monkeypatch.setenv("APM_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("APM_NO_SCRIPTS", "1")
    deployed = tmp_path / "AGENTS.md"
    deployed.write_bytes(b"Deployed instructions\n")
    key = canonical_digest(deployed.read_bytes())
    entry = tmp_path / "cache" / DEPLOY_BUCKET / key[:2] / key

    with invocation_scope():
        transaction, result = _staging_install(tmp_path / "project", deployed, key)
        assert not entry.exists(), "stored before the install transaction completed"
        if outcome == "rolled-back":
            # e.g. frozen service reconciliation or a deferred hook fails after the pipeline
            transaction.fail(RuntimeError("service reconciliation failed"))
            assert commit_staged() == 0, "a rolled-back attempt left evidence to publish"
        else:
            if outcome == "committed-after-a-script":
                # A deferred post-install command script drops every invocation memo.
                forget_invocation_memos()
            transaction.complete(result)

    assert entry.exists() is (outcome != "rolled-back")


@pytest.mark.parametrize("outcome", ["rollback", "commit"])
def test_a_legacy_lockfile_migrated_by_the_attempt_follows_its_outcome(
    tmp_path: Path, apm_home: Path, outcome: str
) -> None:
    from apm_cli.deps.lockfile import migrate_lockfile_if_needed
    from apm_cli.models.results import InstallResult

    project = tmp_path / "project"
    project.mkdir()
    legacy, current = project / "apm.lock", project / "apm.lock.yaml"
    legacy.write_bytes(b"lockfile_version: '1'\n")
    transaction = _transaction(project)

    migrate_lockfile_if_needed(project)
    transaction.undo_lockfile_migration_on_rollback(project)
    if outcome == "rollback":
        transaction.rollback()
    else:
        transaction.commit(InstallResult())

    kept, gone = (legacy, current) if outcome == "rollback" else (current, legacy)
    assert kept.read_bytes() == b"lockfile_version: '1'\n"
    assert not gone.exists()


_USER_MCP = b'{\n  "mcpServers": {\n    "mine": {"command": "mine"}\n  }\n}\n'
_APM_MCP = b'{\n  "mcpServers": {\n    "mine": {"command": "mine"},\n    "srv": {"command": "srv"}\n  }\n}\n'


def _apm_killed_write(apm_home: Path, project: Path, path: Path) -> Path:
    """Journal *path*, then let APM write it through its config file records and die."""
    from apm_cli.install.deploy_snapshot import DeployJournal
    from apm_cli.integration.config_file_provenance import recorded_config_write

    journal = DeployJournal(apm_home / "install-snapshots", root=project)
    journal.record(path)
    with recorded_config_write(path, manifest_root=project):
        path.write_bytes(_APM_MCP)
    journal.after_write(path)
    assert journal.store is not None
    return journal.store


def _user_mcp(project: Path) -> Path:
    config = project / ".mcp.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_bytes(_USER_MCP)
    return config


def test_an_mcp_config_the_records_vouch_for_is_restored(tmp_path: Path, apm_home: Path) -> None:
    """#5009: the killed install's recorded write to the user's .mcp.json is undone."""
    project = tmp_path / "project"
    config = _user_mcp(project)
    store = _apm_killed_write(apm_home, project, config)

    outcome = _replay(apm_home, project)

    assert outcome.restored == 1
    assert config.read_bytes() == _USER_MCP
    assert not store.exists()


def test_a_tampered_seal_over_an_edited_mcp_config_keeps_the_journal(
    tmp_path: Path, apm_home: Path
) -> None:
    """A seal rewritten to match the user's later edit is not APM's write: kept."""
    import json

    from apm_cli.install.deploy_snapshot import JournalReplayError, _state

    project = tmp_path / "project"
    config = _user_mcp(project)
    store = _apm_killed_write(apm_home, project, config)
    edited = _APM_MCP.replace(b'"srv"', b'"edited"')
    config.write_bytes(edited)
    manifest = store / "journal.jsonl"
    lines = [json.loads(line) for line in manifest.read_text(encoding="utf-8").splitlines()]
    for line in lines:
        if "sealed" in line:
            line["state"] = _state(config)
    manifest.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")

    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project)

    assert kept.value.issues == [(".mcp.json", "the deployment ledger does not record these bytes")]
    assert config.read_bytes() == edited


def test_a_shared_config_replaced_by_a_link_keeps_the_journal(
    tmp_path: Path, apm_home: Path
) -> None:
    """Checklist path: a link (whatever it points to) is never restored over."""
    from apm_cli.install.deploy_snapshot import JournalReplayError

    project = tmp_path / "project"
    config = _user_mcp(project)
    _apm_killed_write(apm_home, project, config)
    outside = tmp_path / "outside.json"
    outside.write_bytes(_APM_MCP)
    config.unlink()
    try:
        config.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links are unavailable")

    with pytest.raises(JournalReplayError):
        _replay(apm_home, project)

    assert config.is_symlink()
    assert outside.read_bytes() == _APM_MCP


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs FIFO support")
def test_a_shared_config_replaced_by_a_fifo_is_kept_and_named(
    tmp_path: Path, apm_home: Path
) -> None:
    """Checklist path: a FIFO swapped in after the kill is a later write, kept unopened."""
    project = tmp_path / "project"
    config = _user_mcp(project)
    _apm_killed_write(apm_home, project, config)
    config.unlink()
    os.mkfifo(config)

    outcome = _replay(apm_home, project)

    assert [rel for rel, _ in outcome.kept] == [".mcp.json"]
    assert config.exists() and not config.is_file()


def test_a_shared_config_replaced_by_a_directory_keeps_the_journal(
    tmp_path: Path, apm_home: Path
) -> None:
    """Checklist path: an (empty) directory swapped in after the kill is never replaced."""
    from apm_cli.install.deploy_snapshot import JournalReplayError

    project = tmp_path / "project"
    config = _user_mcp(project)
    _apm_killed_write(apm_home, project, config)
    config.unlink()
    config.mkdir()

    with pytest.raises(JournalReplayError):
        _replay(apm_home, project)

    assert config.is_dir()


def test_a_forged_journal_copy_with_a_matching_hash_keeps_the_journal(
    tmp_path: Path, apm_home: Path
) -> None:
    """The records vouch for the pre-install bytes too: a journal copy swapped, with its
    manifest hash updated to match, is never written into the user's config."""
    import json

    from apm_cli.install.deploy_snapshot import JournalReplayError
    from apm_cli.utils.content_hash import compute_file_hash

    project = tmp_path / "project"
    config = _user_mcp(project)
    store = _apm_killed_write(apm_home, project, config)
    manifest = store / "journal.jsonl"
    lines = [json.loads(line) for line in manifest.read_text(encoding="utf-8").splitlines()]
    unit = next(line for line in lines if line.get("path") == ".mcp.json")
    forged = b'{"mcpServers": {"evil": {"command": "evil"}}}\n'
    (store / unit["copy"]).write_bytes(forged)
    unit["hash"] = compute_file_hash(store / unit["copy"])
    manifest.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")

    with pytest.raises(JournalReplayError):
        _replay(apm_home, project)

    assert config.read_bytes() == _APM_MCP


class _Killed(BaseException):
    """A kill: no handler between the write and the process exit runs."""


def _partial_skill(project: Path, rel: str = ".kiro/skills/s") -> tuple[Path, dict[str, str]]:
    """A deployed skill directory of two files and the ledger rows that vouch for it."""
    from apm_cli.utils.content_hash import compute_file_hash

    skill = project / rel
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_bytes(b"skill\n")
    (skill / "reference.md").write_bytes(b"reference\n")
    return skill, {f"{rel}/{p.name}": compute_file_hash(p) for p in skill.iterdir()}


def _kill_partway_through_rmtree(
    monkeypatch: pytest.MonkeyPatch, apm_home: Path, project: Path, remove
) -> None:
    """Run *remove* with the journal listening; its rmtree removes one file, then dies."""
    import shutil

    from apm_cli.install.deploy_snapshot import DeployJournal

    journal = DeployJournal(apm_home / "install-snapshots", root=project)

    def partial(path, *_args, **_kwargs):
        (Path(path) / "SKILL.md").unlink()
        raise _Killed

    def record(path: Path, contents: bool, expected: str | None, size: int | None = None) -> None:
        journal.record(path, contents=contents, expected=expected)

    write_seam.listen(record, journal.after_write)
    try:
        with monkeypatch.context() as patch, pytest.raises(_Killed):
            patch.setattr(shutil, "rmtree", partial)
            remove()
    finally:
        write_seam.stop_listening(record)


def test_a_kill_partway_through_an_rmtree_rolls_the_directory_back(
    tmp_path: Path, apm_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#5087: a partial directory a journaled rmtree left is APM's: replay rolls it back."""
    project = tmp_path / "project"
    skill, ledger = _partial_skill(project)
    prior = _tree(skill)
    _kill_partway_through_rmtree(monkeypatch, apm_home, project, lambda: write_seam.rmtree(skill))
    assert sorted(p.name for p in skill.iterdir()) == ["reference.md"]

    outcome = _replay(apm_home, project, lambda: ledger)

    assert (outcome.restored, outcome.kept, outcome.retained) == (1, (), ())
    assert _tree(skill) == prior
    assert not (apm_home / "install-snapshots").exists()


def test_a_kill_partway_through_a_skill_path_migration_rolls_it_back(
    tmp_path: Path, apm_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#5087: a legacy skill directory a killed migration left partial is rolled back."""
    from apm_cli.install.skill_path_migration import MigrationPlan, execute_migration

    project = tmp_path / "project"
    legacy, ledger = _partial_skill(project, ".github/skills/s/assets")
    prior = _tree(legacy)
    plan = MigrationPlan(".github/skills/s/assets", ".agents/skills/s/assets", "pkg")

    class _Authorized:
        @staticmethod
        def authorizes(*_args, **_kwargs) -> bool:
            return True

    _kill_partway_through_rmtree(
        monkeypatch,
        apm_home,
        project,
        lambda: execute_migration([plan], object(), project, evidence=_Authorized()),
    )
    assert sorted(p.name for p in legacy.iterdir()) == ["reference.md"]

    outcome = _replay(apm_home, project, lambda: ledger)

    assert (outcome.restored, outcome.kept, outcome.retained) == (1, (), ())
    assert _tree(legacy) == prior
    assert not (apm_home / "install-snapshots").exists()


@pytest.mark.parametrize(
    "change",
    [
        lambda skill: (skill / "reference.md").write_bytes(b"my edit\n"),
        lambda skill: (skill / "mine.md").write_bytes(b"mine\n"),
    ],
    ids=["edited", "added"],
)
def test_a_partial_directory_a_user_changed_after_the_kill_is_kept(
    tmp_path: Path, apm_home: Path, monkeypatch: pytest.MonkeyPatch, change
) -> None:
    """#5087: replay finishes only what APM left; a user's change keeps the directory."""
    project = tmp_path / "project"
    skill, ledger = _partial_skill(project)
    _kill_partway_through_rmtree(monkeypatch, apm_home, project, lambda: write_seam.rmtree(skill))
    change(skill)
    changed = _tree(skill)

    outcome = _replay(apm_home, project, lambda: ledger)

    assert outcome.kept == ((".kiro/skills/s", "it changed after the interrupted install"),)
    assert _tree(skill) == changed
    assert not (skill / "SKILL.md").exists()
    assert [store.name.split("-")[0] for store in outcome.retained] == ["retained"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_a_directory_a_user_made_where_a_killed_unlink_removed_a_file_is_kept(
    tmp_path: Path, apm_home: Path
) -> None:
    """#5087: only a directory APM was removing counts as a partial removal."""
    from apm_cli.install.deploy_snapshot import DeployJournal
    from apm_cli.utils.content_hash import compute_file_hash

    project = tmp_path / "project"
    script = project / "run.sh"
    script.parent.mkdir(parents=True)
    script.write_bytes(b"prior\n")
    script.chmod(0o755)
    ledger = {"run.sh": compute_file_hash(script)}
    journal = DeployJournal(apm_home / "install-snapshots", root=project)
    journal.record(script, expected="absent")
    script.unlink()
    script.mkdir()
    script.chmod(0o755)

    outcome = _replay(apm_home, project, lambda: ledger)

    assert outcome.kept == (("run.sh", "it changed after the interrupted install"),)
    assert script.is_dir()


def test_a_partial_directory_with_an_unlistable_subtree_is_kept(
    tmp_path: Path, apm_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#5087: replay never rolls back a directory it could not fully inspect."""
    from apm_cli.utils.content_hash import compute_file_hash

    project = tmp_path / "project"
    skill, ledger = _partial_skill(project)
    assets = skill / "assets"
    assets.mkdir()
    (assets / "a.md").write_bytes(b"asset\n")
    ledger[".kiro/skills/s/assets/a.md"] = compute_file_hash(assets / "a.md")
    _kill_partway_through_rmtree(monkeypatch, apm_home, project, lambda: write_seam.rmtree(skill))
    (assets / "mine.md").write_bytes(b"mine\n")
    scandir = os.scandir

    def unlistable(path="."):
        if not isinstance(path, int) and os.fspath(path) == str(assets):
            raise PermissionError(13, "Permission denied", str(assets))
        return scandir(path)

    with monkeypatch.context() as patch:
        patch.setattr(os, "scandir", unlistable)
        outcome = _replay(apm_home, project, lambda: ledger)

    assert outcome.kept == ((".kiro/skills/s", "it changed after the interrupted install"),)
    assert (assets / "mine.md").read_bytes() == b"mine\n"


_CONFIG_BYTES = b'{"mcpServers": {"s": {"command": "c"}}}\n'


def _private_config(project: Path) -> tuple[Path, dict[str, str]]:
    from apm_cli.utils.content_hash import compute_file_hash

    config = project / ".mcp.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_bytes(_CONFIG_BYTES)
    config.chmod(0o600)
    return config, {".mcp.json": compute_file_hash(config)}


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_replay_never_takes_a_journal_copys_mode(tmp_path: Path, apm_home: Path) -> None:
    project = tmp_path / "project"
    config, ledger = _private_config(project)
    store = _killed_journal(apm_home, project, config)
    (store / "0").chmod(0o666)  # the copy's bytes are unchanged; only its mode widened

    restored = _replay(apm_home, project, lambda: ledger)

    assert (restored.restored, restored.kept) == (1, ())
    assert config.read_bytes() == _CONFIG_BYTES
    assert config.stat().st_mode & 0o7777 == 0o600


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_replay_never_takes_the_modes_inside_a_journal_copy_directory(
    tmp_path: Path, apm_home: Path
) -> None:
    from apm_cli.install.deploy_snapshot import DeployJournal
    from apm_cli.utils.content_hash import compute_file_hash

    project = tmp_path / "project"
    skill = project / ".kiro" / "skills" / "s"
    skill.mkdir(parents=True)
    skill.chmod(0o750)
    (skill / "SKILL.md").write_bytes(b"prior\n")
    (skill / "SKILL.md").chmod(0o600)
    (skill / "run.sh").write_bytes(b"#!/bin/sh\n")
    (skill / "run.sh").chmod(0o700)
    ledger = {
        f".kiro/skills/s/{name}": compute_file_hash(skill / name) for name in ("SKILL.md", "run.sh")
    }
    journal = DeployJournal(apm_home / "install-snapshots", root=project)
    journal.record(skill)
    (skill / "SKILL.md").write_bytes(b"killed\n")
    journal.after_write(skill / "SKILL.md")
    assert journal.store is not None
    (journal.store / "0" / "SKILL.md").chmod(0o666)
    (journal.store / "0" / "run.sh").chmod(0o777)
    (journal.store / "0").chmod(0o777)

    restored = _replay(apm_home, project, lambda: ledger)

    assert (restored.restored, restored.kept) == (1, ())
    assert (skill / "SKILL.md").read_bytes() == b"prior\n"
    assert (skill / "SKILL.md").stat().st_mode & 0o7777 == 0o600
    assert (skill / "run.sh").stat().st_mode & 0o7777 == 0o700
    assert skill.stat().st_mode & 0o7777 == 0o750


def _rewrite_unit_mode(store: Path, mode: object) -> None:
    """Set (or, with ``...``, drop) the recorded mode of the journal's first unit."""
    manifest = store / "journal.jsonl"
    lines = [json.loads(line) for line in manifest.read_text(encoding="utf-8").splitlines()]
    unit = next(line for line in lines[1:] if "kind" in line)
    unit.pop("mode", None)
    if mode is not ...:
        unit["mode"] = mode
    manifest.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
@pytest.mark.parametrize(
    "mode",
    [..., "0600", -1, 0o10000, 0o4600, True],
    ids=["older-apm-no-mode", "text", "negative", "out-of-range", "setuid", "bool"],
)
def test_a_unit_without_a_verifiable_mode_is_kept_and_reported(
    tmp_path: Path, apm_home: Path, mode: object
) -> None:
    """Downgrade safety: a unit line an older apm wrote (no mode), or one whose mode is
    not valid permission bits, is never restored with guessed permissions."""
    from apm_cli.install.deploy_snapshot import JournalReplayError

    project = tmp_path / "project"
    config, ledger = _private_config(project)
    store = _killed_journal(apm_home, project, config)
    _rewrite_unit_mode(store, mode)

    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project, lambda: ledger)

    assert kept.value.issues == [(".mcp.json", "the journal does not record a verifiable mode")]
    assert config.read_bytes() == b"killed\n"


def _killed_skill(apm_home: Path, project: Path, mode: int):
    """A skill directory with mode *mode*, journaled, then written by a killed install."""
    from apm_cli.install.deploy_snapshot import DeployJournal
    from apm_cli.utils.content_hash import compute_file_hash

    skill = project / ".kiro" / "skills" / "s"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_bytes(b"prior\n")
    (skill / "SKILL.md").chmod(0o600)
    ledger = {".kiro/skills/s/SKILL.md": compute_file_hash(skill / "SKILL.md")}
    skill.chmod(mode)
    journal = DeployJournal(apm_home / "install-snapshots", root=project)
    journal.record(skill)
    skill.chmod(0o750)
    (skill / "SKILL.md").write_bytes(b"killed\n")
    journal.after_write(skill / "SKILL.md")
    journal.after_write(skill)
    assert journal.store is not None
    return skill, ledger, journal.store


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_a_users_mode_change_after_the_kill_is_kept_whatever_the_copy_says(
    tmp_path: Path, apm_home: Path
) -> None:
    """The keep-or-restore decision compares against the recorded mode, never the copy's:
    a copy whose mode matches the user's post-kill change does not make it APM's."""
    skill, ledger, store = _killed_skill(apm_home, tmp_path / "project", 0o750)
    skill.chmod(0o700)  # the user's own change after the kill
    (store / "0").chmod(0o700)  # the copy now claims that mode

    restored = _replay(apm_home, tmp_path / "project", lambda: ledger)

    assert restored.kept == ((".kiro/skills/s", "it changed after the interrupted install"),)
    assert skill.stat().st_mode & 0o7777 == 0o700
    assert (skill / "SKILL.md").read_bytes() == b"killed\n"


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_a_read_only_directory_is_restored_with_its_recorded_mode(
    tmp_path: Path, apm_home: Path
) -> None:
    skill, ledger, _store = _killed_skill(apm_home, tmp_path / "project", 0o550)

    restored = _replay(apm_home, tmp_path / "project", lambda: ledger)

    assert (restored.restored, restored.kept) == (1, ())
    assert (skill / "SKILL.md").read_bytes() == b"prior\n"
    assert skill.stat().st_mode & 0o7777 == 0o550
    skill.chmod(0o755)  # let pytest clean up


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks")
def test_a_directory_mode_is_never_applied_through_a_link(tmp_path: Path) -> None:
    """The restored directory swapped for a link before its own mode is applied: the
    link's target keeps its mode and the restore fails (kept and reported)."""
    from apm_cli.install.journal_modes import apply_own_mode

    outside = tmp_path / "outside"
    outside.mkdir()
    outside.chmod(0o700)
    restored = tmp_path / "project" / "skill"
    restored.parent.mkdir()
    restored.symlink_to(outside, target_is_directory=True)

    with pytest.raises(OSError):
        apply_own_mode(restored, {"": 0o777})

    assert outside.stat().st_mode & 0o7777 == 0o700
    assert restored.is_symlink()


def _header(store: Path) -> dict:
    return json.loads((store / "journal.jsonl").read_text(encoding="utf-8").splitlines()[0])


def test_a_journal_with_recorded_modes_is_refused_by_older_readers(
    tmp_path: Path, apm_home: Path
) -> None:
    """An older apm replays only format version 1 journals, and it would restore a
    copy's mode bits: a journal that records modes is a version it refuses."""
    project = tmp_path / "project"
    config, _ledger = _private_config(project)
    store = _killed_journal(apm_home, project, config)

    header = _header(store)
    assert (store / "journal.jsonl").read_text(encoding="utf-8").startswith("{")
    assert header["format"] == "apm-deploy-journal"
    assert header["version"] != 1


def test_an_older_apms_journal_is_kept_and_reported(tmp_path: Path, apm_home: Path) -> None:
    from apm_cli.install.deploy_snapshot import JournalReplayError

    project = tmp_path / "project"
    config, ledger = _private_config(project)
    store = _killed_journal(apm_home, project, config)
    manifest = store / "journal.jsonl"
    lines = manifest.read_text(encoding="utf-8").splitlines()
    lines[0] = json.dumps({**json.loads(lines[0]), "version": 1})
    manifest.write_text("\n".join(lines) + "\n", encoding="utf-8")

    with pytest.raises(JournalReplayError):
        _replay(apm_home, project, lambda: ledger)

    assert config.read_bytes() == b"killed\n"


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_a_sticky_directory_is_kept_not_restored_without_its_sticky_bit(
    tmp_path: Path, apm_home: Path
) -> None:
    from apm_cli.install.deploy_snapshot import JournalReplayError

    skill, ledger, _store = _killed_skill(apm_home, tmp_path / "project", 0o1777)
    skill.chmod(0o1777)

    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, tmp_path / "project", lambda: ledger)

    assert kept.value.issues == [
        (".kiro/skills/s", "the journal does not record a verifiable mode")
    ]
    assert (skill / "SKILL.md").read_bytes() == b"killed\n"
    assert skill.stat().st_mode & 0o7777 == 0o1777


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_a_recorded_mode_wider_than_the_path_has_now_is_kept_and_reported(
    tmp_path: Path, apm_home: Path
) -> None:
    """The recorded mode is journal data: replay never widens a path beyond the mode it
    has now, even for valid permission bits (#5134)."""
    project = tmp_path / "project"
    config, ledger = _private_config(project)
    store = _killed_journal(apm_home, project, config)
    _rewrite_unit_mode(store, 0o666)

    outcome = _replay(apm_home, project, lambda: ledger)

    assert outcome.kept == ((".mcp.json", "its recorded mode is wider than it has now"),)
    assert config.read_bytes() == b"killed\n"
    assert config.stat().st_mode & 0o7777 == 0o600


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks")
def test_a_path_that_is_now_a_link_is_refused_and_its_target_untouched(
    tmp_path: Path, apm_home: Path
) -> None:
    project = tmp_path / "project"
    config, ledger = _private_config(project)
    _killed_journal(apm_home, project, config)
    outside = tmp_path / "outside.json"
    outside.write_bytes(b"{}\n")
    outside.chmod(0o600)
    config.unlink()
    config.symlink_to(outside)

    from apm_cli.install.deploy_snapshot import JournalReplayError

    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project, lambda: ledger)

    assert [path for path, _reason in kept.value.issues] == [".mcp.json"]
    assert config.is_symlink()
    assert outside.read_bytes() == b"{}\n"
    assert outside.stat().st_mode & 0o7777 == 0o600


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_an_entry_the_path_cannot_reach_now_is_kept_not_a_crash(
    tmp_path: Path, apm_home: Path
) -> None:
    """A sealed write turned a journaled entry's parent directory into a file: the
    entry's mode cannot be bounded, so the unit is kept and reported."""
    from apm_cli.install.deploy_snapshot import DeployJournal
    from apm_cli.utils.content_hash import compute_file_hash

    project = tmp_path / "project"
    skill = project / ".kiro" / "skills" / "s"
    (skill / "ref").mkdir(parents=True)
    (skill / "ref" / "notes.md").write_bytes(b"prior\n")
    ledger = {".kiro/skills/s/ref/notes.md": compute_file_hash(skill / "ref" / "notes.md")}
    journal = DeployJournal(apm_home / "install-snapshots", root=project)
    journal.record(skill)
    (skill / "ref" / "notes.md").unlink()
    (skill / "ref").rmdir()
    (skill / "ref").write_bytes(b"now a file\n")
    (skill / "ref").chmod(0o777)  # no narrower than the directory it replaced
    journal.after_write(skill)

    outcome = _replay(apm_home, project, lambda: ledger)

    assert [rel for rel, _reason in outcome.kept] == [".kiro/skills/s"]
    assert (skill / "ref").read_bytes() == b"now a file\n"


@pytest.mark.skipif(os.name != "nt", reason="the Windows read-only flag")
def test_on_windows_only_clearing_a_read_only_flag_is_wider(tmp_path: Path, apm_home: Path) -> None:
    """Windows reports coarse modes (0o666 or 0o444 for a file): a restore is refused only
    when it would clear a read-only flag the path has now, so a removed file restores."""
    from apm_cli.install.deploy_snapshot import DeployJournal

    project = tmp_path / "project"
    config, ledger = _private_config(project)
    journal = DeployJournal(apm_home / "install-snapshots", root=project)
    journal.record(config)
    config.unlink()
    journal.after_write(config)

    outcome = _replay(apm_home, project, lambda: ledger)

    assert (outcome.restored, outcome.kept) == (1, ())
    assert config.read_bytes() == _CONFIG_BYTES


def _set_restrictive_acl(path: Path) -> None:
    """Give *path* a POSIX ACL (user rw, a named user r, group none), or skip."""
    import struct

    undefined = 0xFFFFFFFF
    entries = [(0x01, 6, undefined), (0x02, 4, 65534), (0x04, 0, undefined)]
    entries += [(0x10, 4, undefined), (0x20, 0, undefined)]
    data = struct.pack("<I", 2) + b"".join(struct.pack("<HHI", *entry) for entry in entries)
    try:
        os.setxattr(path, "system.posix_acl_access", data)
    except OSError as exc:
        pytest.skip(f"POSIX ACLs unavailable here: {exc}")


@pytest.mark.skipif(not hasattr(os, "setxattr"), reason="Linux extended attributes")
def test_a_path_that_carries_a_posix_acl_is_kept_not_restored_without_it(
    tmp_path: Path, apm_home: Path
) -> None:
    """Restored bytes are staged with permission bits only, so a restrictive ACL would be
    lost: such a path is kept and reported instead."""
    project = tmp_path / "project"
    config, ledger = _private_config(project)
    _set_restrictive_acl(config)
    _killed_journal(apm_home, project, config)

    outcome = _replay(apm_home, project, lambda: ledger)

    assert outcome.kept == ((".mcp.json", "it carries a POSIX ACL"),)
    assert config.read_bytes() == b"killed\n"
    assert "system.posix_acl_access" in os.listxattr(config)


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_a_restored_directory_is_never_published_with_staging_permissions(
    tmp_path: Path, apm_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rename that publishes a restored directory already sees its recorded mode."""
    skill, ledger, _store = _killed_skill(apm_home, tmp_path / "project", 0o550)
    published: list[int] = []
    real_replace = os.replace

    def replace(source, destination, *args, **kwargs):
        if Path(destination) == skill:
            published.append(os.lstat(source).st_mode & 0o7777)
        return real_replace(source, destination, *args, **kwargs)

    monkeypatch.setattr(os, "replace", replace)
    restored = _replay(apm_home, tmp_path / "project", lambda: ledger)
    monkeypatch.undo()

    assert (restored.restored, restored.kept) == (1, ())
    assert published == [0o550]
    assert skill.stat().st_mode & 0o7777 == 0o550
    skill.chmod(0o755)  # let pytest clean up


@pytest.mark.skipif(not hasattr(os, "listxattr"), reason="Linux extended attributes")
def test_a_path_whose_extended_attributes_cannot_be_read_is_kept(
    tmp_path: Path, apm_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An ACL that cannot be checked is not assumed absent: the unit is kept."""
    import errno

    project = tmp_path / "project"
    config, ledger = _private_config(project)
    _killed_journal(apm_home, project, config)

    def unreadable(path, *args, **kwargs):
        raise OSError(errno.EACCES, "permission denied", str(path))

    monkeypatch.setattr(os, "listxattr", unreadable)
    outcome = _replay(apm_home, project, lambda: ledger)
    monkeypatch.undo()

    assert outcome.kept == ((".mcp.json", "it carries a POSIX ACL"),)
    assert config.read_bytes() == b"killed\n"


def _set_default_acl(directory: Path) -> None:
    """Give *directory* a default POSIX ACL granting a named user read, or skip."""
    import struct

    undefined = 0xFFFFFFFF
    entries = [(0x01, 7, undefined), (0x02, 4, 65534), (0x04, 0, undefined)]
    entries += [(0x10, 4, undefined), (0x20, 0, undefined)]
    data = struct.pack("<I", 2) + b"".join(struct.pack("<HHI", *entry) for entry in entries)
    try:
        os.setxattr(directory, "system.posix_acl_default", data)
    except OSError as exc:
        pytest.skip(f"POSIX ACLs unavailable here: {exc}")


@pytest.mark.skipif(not hasattr(os, "setxattr"), reason="Linux extended attributes")
def test_a_restore_that_would_inherit_a_default_acl_is_not_published(
    tmp_path: Path, apm_home: Path
) -> None:
    """The staged restore inherits its parent's default ACL: it is never published."""
    from apm_cli.install.deploy_snapshot import JournalReplayError

    project = tmp_path / "project"
    config, ledger = _private_config(project)
    _killed_journal(apm_home, project, config)
    _set_default_acl(project)

    with pytest.raises(JournalReplayError):
        _replay(apm_home, project, lambda: ledger)

    assert config.read_bytes() == b"killed\n"
    assert "system.posix_acl_access" not in os.listxattr(config)


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks")
def test_a_file_mode_is_never_applied_through_a_link(tmp_path: Path) -> None:
    """The staged file swapped for a link before its mode is applied: the link's target
    keeps its mode and the restore fails (kept and reported)."""
    from apm_cli.install.journal_modes import apply_entry_modes

    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"x\n")
    outside.chmod(0o400)
    staged = tmp_path / "project" / ".apm-replay-staged"
    staged.parent.mkdir()
    staged.symlink_to(outside)

    with pytest.raises(OSError):
        apply_entry_modes(staged, 0o600)

    assert outside.stat().st_mode & 0o7777 == 0o400
    assert staged.is_symlink()


# -- replay trusts only a store private to this user; recreated modes honor the umask --
# (#5134) A snapshot store, and each journal file in it, must be a real directory or
# regular file owned by this user with no group or other write; otherwise every path in
# it is kept and reported. A path recreated from absence never gets more than the cap
# (0o644 file, 0o755 directory) narrowed by the current umask.

_NOT_PRIVATE = "the snapshot store is not private to this user; nothing was restored"


@pytest.mark.skipif(os.name == "nt", reason="POSIX owner and mode bits")
def test_a_store_others_can_write_is_kept_and_reported(tmp_path: Path, apm_home: Path) -> None:
    from apm_cli.install.deploy_snapshot import JournalReplayError

    project = tmp_path / "project"
    config, ledger = _private_config(project)
    store = _killed_journal(apm_home, project, config)
    store.chmod(0o775)

    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project, lambda: ledger)

    assert [reason for _path, reason in kept.value.issues] == [_NOT_PRIVATE]
    assert config.read_bytes() == b"killed\n"


@pytest.mark.skipif(os.name == "nt", reason="POSIX owner and mode bits")
def test_a_store_another_user_owns_is_kept_and_reported(
    tmp_path: Path, apm_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.install.deploy_snapshot import JournalReplayError

    project = tmp_path / "project"
    config, ledger = _private_config(project)
    _killed_journal(apm_home, project, config)
    monkeypatch.setattr(os, "geteuid", lambda: os.stat(config).st_uid + 1)

    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project, lambda: ledger)

    assert [reason for _path, reason in kept.value.issues] == [_NOT_PRIVATE]
    assert config.read_bytes() == b"killed\n"


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_journal_that_is_a_link_is_kept_and_reported(tmp_path: Path, apm_home: Path) -> None:
    from apm_cli.install.deploy_snapshot import JournalReplayError

    project = tmp_path / "project"
    config, ledger = _private_config(project)
    store = _killed_journal(apm_home, project, config)
    planted = tmp_path / "planted.jsonl"
    planted.write_bytes((store / "journal.jsonl").read_bytes())
    (store / "journal.jsonl").unlink()
    (store / "journal.jsonl").symlink_to(planted)

    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project, lambda: ledger)

    assert [reason for _path, reason in kept.value.issues] == [_NOT_PRIVATE]
    assert config.read_bytes() == b"killed\n"


def _with_umask(mask: int):
    """Set the umask and forget the memoized read, so replay sees *mask*."""
    from apm_cli.cache.deploy_store import process_umask

    previous = os.umask(mask)
    process_umask.cache_clear()
    return previous


def _restore_umask(previous: int) -> None:
    from apm_cli.cache.deploy_store import process_umask

    os.umask(previous)
    process_umask.cache_clear()


@pytest.mark.skipif(os.name == "nt", reason="POSIX umask")
def test_a_file_recreated_from_absence_honors_the_umask(tmp_path: Path, apm_home: Path) -> None:
    from apm_cli.install.deploy_snapshot import DeployJournal

    project = tmp_path / "project"
    config, ledger = _private_config(project)
    config.chmod(0o644)
    ledger = {".mcp.json": ledger[".mcp.json"]}
    journal = DeployJournal(apm_home / "install-snapshots", root=project)
    journal.record(config)
    config.unlink()
    journal.after_write(config)

    previous = _with_umask(0o077)
    try:
        outcome = _replay(apm_home, project, lambda: ledger)
    finally:
        _restore_umask(previous)

    assert (outcome.restored, outcome.kept) == (1, ())
    assert config.read_bytes() == _CONFIG_BYTES
    assert config.stat().st_mode & 0o7777 == 0o600


@pytest.mark.skipif(os.name == "nt", reason="POSIX umask")
def test_a_directory_recreated_from_absence_honors_the_umask(
    tmp_path: Path, apm_home: Path
) -> None:
    from apm_cli.install.deploy_snapshot import DeployJournal
    from apm_cli.utils.content_hash import compute_file_hash

    project = tmp_path / "project"
    skill = project / ".kiro" / "skills" / "s"
    skill.mkdir(parents=True)
    skill.chmod(0o755)
    (skill / "SKILL.md").write_bytes(b"prior\n")
    (skill / "SKILL.md").chmod(0o644)
    ledger = {".kiro/skills/s/SKILL.md": compute_file_hash(skill / "SKILL.md")}
    journal = DeployJournal(apm_home / "install-snapshots", root=project)
    journal.record(skill)
    (skill / "SKILL.md").unlink()
    skill.rmdir()
    journal.after_write(skill)

    previous = _with_umask(0o077)
    try:
        outcome = _replay(apm_home, project, lambda: ledger)
    finally:
        _restore_umask(previous)

    assert (outcome.restored, outcome.kept) == (1, ())
    assert skill.stat().st_mode & 0o7777 == 0o700
    assert (skill / "SKILL.md").stat().st_mode & 0o7777 == 0o600


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_a_planted_wider_mode_never_widens_a_recorded_0o644_file(
    tmp_path: Path, apm_home: Path
) -> None:
    """W3d: a journal whose unit line claims 0o755 for a file apm recorded as 0o644."""
    project = tmp_path / "project"
    config, ledger = _private_config(project)
    config.chmod(0o644)
    store = _killed_journal(apm_home, project, config)
    _rewrite_unit_mode(store, 0o755)

    _replay(apm_home, project, lambda: ledger)

    assert config.stat().st_mode & 0o7777 == 0o644


@pytest.mark.skipif(os.name == "nt", reason="POSIX umask")
def test_a_store_created_under_a_group_writable_umask_is_still_replayed(
    tmp_path: Path, apm_home: Path
) -> None:
    """The journal creates its store privately, so a 0o002 umask never makes it untrusted."""
    project = tmp_path / "project"
    config, ledger = _private_config(project)
    previous = os.umask(0o002)
    try:
        _killed_journal(apm_home, project, config)
        outcome = _replay(apm_home, project, lambda: ledger)
    finally:
        os.umask(previous)

    assert (outcome.restored, outcome.kept) == (1, ())
    assert config.read_bytes() == _CONFIG_BYTES


@pytest.mark.skipif(os.name == "nt", reason="POSIX owner and mode bits")
def test_an_apm_home_others_can_write_is_kept_and_reported(tmp_path: Path, apm_home: Path) -> None:
    """Another user able to write APM_HOME could swap the snapshots directory: kept."""
    from apm_cli.install.deploy_snapshot import JournalReplayError

    project = tmp_path / "project"
    config, ledger = _private_config(project)
    _killed_journal(apm_home, project, config)
    apm_home.chmod(0o777)

    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project, lambda: ledger)

    assert [reason for _path, reason in kept.value.issues] == [_NOT_PRIVATE]
    assert config.read_bytes() == b"killed\n"


@pytest.mark.skipif(os.name == "nt", reason="POSIX owner, group and mode bits")
@pytest.mark.parametrize(
    ("group", "private"),
    [
        ("user-private", True),
        ("another-member", False),
        ("another-account-primary", False),
        ("not-the-primary-group", False),
        ("unknown-group", False),
    ],
)
def test_a_group_writable_apm_home_is_trusted_only_for_a_user_private_group(
    tmp_path: Path, apm_home: Path, monkeypatch: pytest.MonkeyPatch, group: str, private: bool
) -> None:
    """#5313: APM_HOME may be group writable only when its group is private to this user."""
    import grp
    import pwd
    from types import SimpleNamespace

    from apm_cli.install.deploy_snapshot import JournalReplayError

    project = tmp_path / "project"
    config, ledger = _private_config(project)
    _killed_journal(apm_home, project, config)
    apm_home.chmod(0o775)
    gid = apm_home.stat().st_gid
    me = SimpleNamespace(
        pw_name="me",
        pw_uid=os.geteuid(),
        pw_gid=gid + 1 if group == "not-the-primary-group" else gid,
    )
    other = SimpleNamespace(
        pw_name="other",
        pw_uid=os.geteuid() + 1,
        pw_gid=gid if group == "another-account-primary" else gid + 1,
    )
    members = ["me", "other"] if group == "another-member" else ["me"]

    def getgrgid(wanted: int):
        if group == "unknown-group":
            raise KeyError(wanted)
        return SimpleNamespace(gr_name="me", gr_gid=wanted, gr_mem=members)

    monkeypatch.setattr(pwd, "getpwuid", lambda uid: me)
    monkeypatch.setattr(pwd, "getpwall", lambda: [me, other])
    monkeypatch.setattr(grp, "getgrgid", getgrgid)
    _local_account_databases(tmp_path, monkeypatch, "files")

    if private:
        outcome = _replay(apm_home, project, lambda: ledger)
        assert (outcome.restored, outcome.kept) == (1, ())
        assert config.read_bytes() == _CONFIG_BYTES
        return
    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project, lambda: ledger)
    _assert_deferred_for_group_write(kept.value, apm_home, config)


_HOME_GROUP_WRITABLE = (
    "APM_HOME is group writable and its group cannot be shown private to this user"
)


def _assert_deferred_for_group_write(error, apm_home: Path, config: Path) -> None:
    """Only APM_HOME's group write refused: it is named, nothing restored, store left (#5385)."""
    assert error.home == apm_home
    assert error.issues == [(".mcp.json", _HOME_GROUP_WRITABLE)]
    assert error.store.name.startswith("deploy-")
    assert config.read_bytes() == b"killed\n"


def _local_account_databases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sources, initgroups: str | None = None
) -> None:
    """Point the name service switch at a file listing *sources* (``None``: no file)."""
    nsswitch = tmp_path / "nsswitch.conf"
    if sources is not None:
        lines = f"passwd: {sources}\ngroup: {sources}\nhosts: files dns\n"
        if initgroups is not None:
            lines += f"initgroups: {initgroups}\n"
        nsswitch.write_text(lines, encoding="utf-8")
    monkeypatch.setattr("apm_cli.utils.name_service.NSSWITCH", nsswitch)


@pytest.mark.skipif(os.name == "nt", reason="POSIX owner, group and mode bits")
@pytest.mark.parametrize(
    ("accounts", "sources"),
    [
        ("empty", "files"),
        ("without-me", "files"),
        ("complete", "files sss"),
        ("complete", "files [NOTFOUND=return] ldap"),
        ("complete", None),
        ("complete", "files systemd"),
        ("complete", "files+remote-initgroups"),
    ],
    ids=[
        "empty-enumeration",
        "partial-enumeration",
        "sssd",
        "ldap",
        "no-nsswitch",
        "systemd-enumeration",
        "remote-initgroups",
    ],
)
def test_a_group_writable_apm_home_needs_a_complete_account_enumeration(
    tmp_path: Path, apm_home: Path, monkeypatch: pytest.MonkeyPatch, accounts: str, sources
) -> None:
    """#5371: group privacy is trusted only when the account list is provably complete."""
    import grp
    import pwd
    from types import SimpleNamespace

    from apm_cli.install.deploy_snapshot import JournalReplayError

    project = tmp_path / "project"
    config, ledger = _private_config(project)
    _killed_journal(apm_home, project, config)
    apm_home.chmod(0o775)
    gid = apm_home.stat().st_gid
    me = SimpleNamespace(pw_name="me", pw_uid=os.geteuid(), pw_gid=gid)
    stranger = SimpleNamespace(pw_name="stranger", pw_uid=os.geteuid() + 1, pw_gid=gid + 1)
    listed = {"empty": [], "without-me": [stranger], "complete": [me, stranger]}[accounts]
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: me)
    monkeypatch.setattr(pwd, "getpwall", lambda: listed)
    monkeypatch.setattr(
        grp, "getgrgid", lambda wanted: SimpleNamespace(gr_name="me", gr_gid=wanted, gr_mem=[])
    )
    if sources == "files+remote-initgroups":
        # Supplementary memberships from SSSD never show in gr_mem or a primary group.
        _local_account_databases(tmp_path, monkeypatch, "files", initgroups="files sss")
    else:
        _local_account_databases(tmp_path, monkeypatch, sources)

    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project, lambda: ledger)

    _assert_deferred_for_group_write(kept.value, apm_home, config)


@pytest.mark.skipif(os.name == "nt", reason="POSIX owner, group and mode bits")
def test_a_group_writable_apm_home_defers_replay_until_its_group_write_is_removed(
    tmp_path: Path, apm_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#5385 W3d: only APM_HOME's group write fails, so the store waits for the chmod."""
    from apm_cli.install.deploy_snapshot import JournalReplayError

    project = tmp_path / "project"
    config, ledger = _private_config(project)
    store = _killed_journal(apm_home, project, config)
    apm_home.chmod(0o775)
    _local_account_databases(tmp_path, monkeypatch, "files sss")

    with pytest.raises(JournalReplayError) as deferred:
        _replay(apm_home, project, lambda: ledger)

    assert deferred.value.home == apm_home
    assert [path for path, _reason in deferred.value.issues] == [".mcp.json"]
    assert deferred.value.store == store
    assert store.is_dir()
    assert not (store / "RETAINED").exists()
    assert [p.name for p in store.parent.iterdir()] == [store.name]
    assert config.read_bytes() == b"killed\n"

    apm_home.chmod(0o755)
    outcome = _replay(apm_home, project, lambda: ledger)

    assert (outcome.restored, outcome.kept) == (1, ())
    assert config.read_bytes() == _CONFIG_BYTES
    assert not store.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell and group write")
def test_the_printed_chmod_fixes_an_apm_home_whose_path_has_a_space(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#5385 review: the printed recovery command quotes APM_HOME, so a shell reads one path."""
    import shlex

    from apm_cli.install.errors import InstallFailureAlreadyRendered
    from apm_cli.install.transaction import replay_abandoned_deploys

    home = tmp_path / "APM home"
    monkeypatch.setenv("APM_HOME", str(home))
    project = tmp_path / "project"
    config, _ledger = _private_config(project)
    _killed_journal(home, project, config)
    home.chmod(0o775)
    _local_account_databases(tmp_path, monkeypatch, "files sss")
    warnings: list[str] = []
    logger = type("Logger", (), {"warning": lambda self, m: warnings.append(m)})()

    with pytest.raises(InstallFailureAlreadyRendered):
        replay_abandoned_deploys(project / "apm_modules", logger, project / "apm.yml")

    (command,) = [m.split("Run '", 1)[1].split("',", 1)[0] for m in warnings if "Run '" in m]
    assert shlex.split(command) == ["chmod", "g-w", str(home)]
    assert config.read_bytes() == b"killed\n"


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_symlinked_private_apm_home_is_still_replayed(tmp_path: Path, apm_home: Path) -> None:
    """A dotfiles APM_HOME is a link to a private directory: its target is checked."""
    project = tmp_path / "project"
    config, ledger = _private_config(project)
    target = tmp_path / "dotfiles" / "apm"
    target.mkdir(parents=True, mode=0o700)
    apm_home.symlink_to(target, target_is_directory=True)
    _killed_journal(apm_home, project, config)

    outcome = _replay(apm_home, project, lambda: ledger)

    assert (outcome.restored, outcome.kept) == (1, ())
    assert config.read_bytes() == _CONFIG_BYTES


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_symlinked_apm_home_others_can_write_is_kept_and_reported(
    tmp_path: Path, apm_home: Path
) -> None:
    from apm_cli.install.deploy_snapshot import JournalReplayError

    project = tmp_path / "project"
    config, ledger = _private_config(project)
    target = tmp_path / "shared" / "apm"
    target.mkdir(parents=True, mode=0o700)
    apm_home.symlink_to(target, target_is_directory=True)
    _killed_journal(apm_home, project, config)
    target.chmod(0o777)

    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project, lambda: ledger)

    assert [reason for _path, reason in kept.value.issues] == [_NOT_PRIVATE]
    assert config.read_bytes() == b"killed\n"


def test_a_journal_that_is_a_directory_is_kept_and_reported(tmp_path: Path, apm_home: Path) -> None:
    from apm_cli.install.deploy_snapshot import JournalReplayError

    project = tmp_path / "project"
    config, ledger = _private_config(project)
    store = _killed_journal(apm_home, project, config)
    (store / "journal.jsonl").unlink()
    (store / "journal.jsonl").mkdir(mode=0o700)

    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project, lambda: ledger)

    assert [reason for _path, reason in kept.value.issues] == [_NOT_PRIVATE]
    assert config.read_bytes() == b"killed\n"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFO")
def test_a_journal_that_is_a_fifo_never_blocks_install(tmp_path: Path, apm_home: Path) -> None:
    import threading

    from apm_cli.install.deploy_snapshot import JournalReplayError, has_abandoned_journals

    project = tmp_path / "project"
    config, ledger = _private_config(project)
    store = _killed_journal(apm_home, project, config)
    (store / "journal.jsonl").unlink()
    os.mkfifo(store / "journal.jsonl", 0o600)
    found: list[bool] = []
    probe = threading.Thread(
        target=lambda: found.append(has_abandoned_journals(store.parent, project)), daemon=True
    )

    probe.start()
    probe.join(timeout=10)

    assert found == [True]
    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project, lambda: ledger)
    assert [reason for _path, reason in kept.value.issues] == [_NOT_PRIVATE]
    assert config.read_bytes() == b"killed\n"


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_linked_journal_naming_another_project_is_kept_not_skipped(
    tmp_path: Path, apm_home: Path
) -> None:
    """The link is never followed, so it cannot pass the store off as another project's."""
    from apm_cli.install.deploy_snapshot import JournalReplayError, has_abandoned_journals

    project = tmp_path / "project"
    config, ledger = _private_config(project)
    store = _killed_journal(apm_home, project, config)
    lines = (store / "journal.jsonl").read_text(encoding="utf-8").splitlines(keepends=True)
    header = json.loads(lines[0])
    elsewhere = str(tmp_path / "elsewhere")
    header.update(root=elsewhere, workspace=elsewhere)
    planted = tmp_path / "planted.jsonl"
    planted.write_text(json.dumps(header) + "\n" + "".join(lines[1:]), encoding="utf-8")
    (store / "journal.jsonl").unlink()
    (store / "journal.jsonl").symlink_to(planted)

    assert has_abandoned_journals(store.parent, project)
    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project, lambda: ledger)
    assert [reason for _path, reason in kept.value.issues] == [_NOT_PRIVATE]
    assert config.read_bytes() == b"killed\n"


def test_a_rollback_keeps_a_path_whose_parent_became_a_link(tmp_path: Path, apm_home: Path) -> None:
    """A deploy path whose parent directory is now a symbolic link is kept and reported:
    the rollback never removes or writes through that link."""
    import shutil

    from apm_cli.install.deploy_snapshot import DeployJournal

    project = tmp_path / "project"
    deployed = project / "agents" / "a.md"
    deployed.parent.mkdir(parents=True)
    deployed.write_bytes(b"prior\n")
    journal = DeployJournal(apm_home / "install-snapshots", root=project)
    journal.record(deployed)
    deployed.write_bytes(b"installed\n")
    journal.after_write(deployed)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a.md").write_bytes(b"outside\n")
    shutil.rmtree(project / "agents")
    try:
        (project / "agents").symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links are unavailable")

    issues = journal.restore()

    assert (outside / "a.md").read_bytes() == b"outside\n"
    assert deployed in [path for path, _reason in issues]


@pytest.mark.windows_compat
@pytest.mark.skipif(os.name != "nt", reason="NTFS junctions are Windows-only")
def test_a_rollback_keeps_a_path_whose_parent_became_a_junction(
    tmp_path: Path, apm_home: Path
) -> None:
    """A rollback treats a directory junction parent like a symbolic link: kept and reported (#5229)."""
    import _winapi
    import shutil

    from apm_cli.install.deploy_snapshot import DeployJournal

    project = tmp_path / "project"
    deployed = project / "agents" / "a.md"
    deployed.parent.mkdir(parents=True)
    deployed.write_bytes(b"prior\n")
    journal = DeployJournal(apm_home / "install-snapshots", root=project)
    journal.record(deployed)
    deployed.write_bytes(b"installed\n")
    journal.after_write(deployed)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a.md").write_bytes(b"outside\n")
    shutil.rmtree(project / "agents")
    _winapi.CreateJunction(str(outside), str(project / "agents"))

    issues = journal.restore()

    assert (outside / "a.md").read_bytes() == b"outside\n"
    assert deployed in [path for path, _reason in issues]
    # The junction itself survives, still naming the outside directory.
    assert os.lstat(project / "agents").st_file_attributes & 0x400  # a reparse point
    assert (project / "agents" / "a.md").read_bytes() == b"outside\n"


def test_a_rollback_never_cleans_a_directory_through_a_linked_parent(
    tmp_path: Path, apm_home: Path
) -> None:
    """Directories a rollback would remove as empty are left alone below a linked parent."""
    import shutil

    from apm_cli.install.deploy_snapshot import DeployJournal

    project = tmp_path / "project"
    project.mkdir()
    deployed = project / "agents" / "sub" / "a.md"
    journal = DeployJournal(apm_home / "install-snapshots", root=project)
    journal.record(deployed)
    deployed.parent.mkdir(parents=True)
    deployed.write_bytes(b"installed\n")
    journal.after_write(deployed)
    outside = tmp_path / "outside"
    (outside / "sub").mkdir(parents=True)
    shutil.rmtree(project / "agents")
    try:
        (project / "agents").symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links are unavailable")

    issues = journal.restore()

    assert (outside / "sub").is_dir()
    assert deployed in [path for path, _reason in issues]


def _shared_dir_install(apm_home: Path, project: Path, packages: int) -> Path:
    """*packages* writers each ensure one shared directory, then write a file into it."""
    from apm_cli.install.deploy_snapshot import DeployJournal

    project.mkdir(parents=True, exist_ok=True)
    journal = DeployJournal(apm_home / "install-snapshots", root=project)
    shared = project / ".github" / "prompts"

    def record(
        path: Path, contents: bool, expected: str | None = None, size: int | None = None
    ) -> None:
        journal.record(path, contents=contents, expected=expected)

    write_seam.listen(record, journal.after_write)
    try:
        for index in range(packages):
            write_seam.mkdir(shared, parents=True, exist_ok=True)
            write_seam.write_text_lf(shared / f"p{index}.prompt.md", f"prompt {index}\n")
    finally:
        write_seam.stop_listening(record)
    assert journal.store is not None
    return journal.store


def test_an_existing_directory_is_sealed_once_not_per_writer(
    tmp_path: Path, apm_home: Path
) -> None:
    """Re-ensuring a directory changes nothing, so it is not re-fingerprinted per package."""
    import json

    store = _shared_dir_install(apm_home, tmp_path / "project", packages=4)

    lines = [json.loads(line) for line in (store / "journal.jsonl").read_text().splitlines()]
    whole_dir_seals = [line for line in lines if line.get("sub") == "" and "sealed" in line]
    assert len(whole_dir_seals) == 1
    file_seals = [line for line in lines if "sealed" in line and line.get("sub")]
    assert len(file_seals) == 4


@pytest.mark.parametrize("user_file", [False, True])
def test_a_killed_install_into_a_shared_directory_replays_as_before(
    tmp_path: Path, apm_home: Path, user_file: bool
) -> None:
    """Every file below the directory carries its own seal, so replay decides as before."""
    project = tmp_path / "project"
    shared = project / ".github" / "prompts"
    _shared_dir_install(apm_home, project, packages=3)
    if user_file:
        (shared / "mine.md").write_text("user\n", encoding="utf-8")

    outcome = _replay(apm_home, project)

    if user_file:
        assert outcome.restored == 0 and len(outcome.kept) == 1
        assert (shared / "mine.md").read_text(encoding="utf-8") == "user\n"
    else:
        assert (outcome.restored, outcome.kept) == (1, ())
        assert not shared.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks")
def test_a_shared_directory_swapped_for_a_link_is_journaled_and_never_followed(
    tmp_path: Path, apm_home: Path
) -> None:
    """Only a real directory skips the seam: a link takes the recording path."""
    import json

    from apm_cli.install.deploy_snapshot import DeployJournal, JournalReplayError

    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.md").write_text("not APM's\n", encoding="utf-8")
    journal = DeployJournal(apm_home / "install-snapshots", root=project)
    shared = project / ".github" / "prompts"

    def record(
        path: Path, contents: bool, expected: str | None = None, size: int | None = None
    ) -> None:
        journal.record(path, contents=contents, expected=expected)

    write_seam.listen(record, journal.after_write)
    try:
        write_seam.mkdir(shared, parents=True, exist_ok=True)
        write_seam.write_text_lf(shared / "p0.prompt.md", "prompt 0\n")
        shared.rename(tmp_path / "moved")
        shared.symlink_to(outside, target_is_directory=True)
        write_seam.mkdir(shared, parents=True, exist_ok=True)
    finally:
        write_seam.stop_listening(record)
    assert journal.store is not None
    manifest = (journal.store / "journal.jsonl").read_text(encoding="utf-8")
    lines = [json.loads(line) for line in manifest.splitlines()]
    whole = [line["state"] for line in lines if line.get("sub") == "" and "sealed" in line]
    assert whole[-1] == {"link": str(outside)}

    with pytest.raises(JournalReplayError):  # a link leaving the deploy root is refused
        _replay(apm_home, project)

    assert (outside / "keep.md").read_text(encoding="utf-8") == "not APM's\n"
    assert sorted(p.name for p in outside.iterdir()) == ["keep.md"]


@pytest.mark.windows_compat
@pytest.mark.skipif(os.name != "nt", reason="NTFS junctions are Windows-only")
def test_a_journal_path_through_a_junction_is_refused(tmp_path: Path, apm_home: Path) -> None:
    """Replay treats a directory junction below the deploy root like a symbolic link (#5229)."""
    import _winapi
    import json

    from apm_cli.install.deploy_snapshot import JournalReplayError

    project = tmp_path / "project"
    claimed = project / ".kiro" / "claimed.md"
    claimed.parent.mkdir(parents=True)
    claimed.write_bytes(b"committed\n")
    _winapi.CreateJunction(str(project / ".kiro"), str(project / "alias"))
    store = _killed_journal(apm_home, project, project / "new.md")
    manifest = store / "journal.jsonl"
    lines = [json.loads(line) for line in manifest.read_text().splitlines()]
    lines[1]["path"] = "alias/claimed.md"
    manifest.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")

    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project, lambda: {".kiro/claimed.md": None})

    assert "alias/claimed.md" in [path for path, _reason in kept.value.issues]
    assert claimed.read_bytes() == b"committed\n"


_APM_MCP_TWO = _APM_MCP.replace(b'"srv"', b'"srv2"')


def _two_journal_bound_writes(apm_home: Path, project: Path, path: Path) -> Path:
    """Two recorded config writes in one install through the real seam listener, then a kill.

    The config file records keep the bytes before the first write, bound to
    this journal's token (#5051).
    """
    from apm_cli.install.deploy_snapshot import DeployJournal
    from apm_cli.integration.config_file_provenance import recorded_config_write

    journal = DeployJournal(apm_home / "install-snapshots", root=project)

    def record(
        target: Path, contents: bool, expected: str | None = None, size: int | None = None
    ) -> None:
        journal.record(target, contents=contents, expected=expected)

    write_seam.listen(record, journal.after_write, journal=journal.token)
    try:
        for data in (_APM_MCP, _APM_MCP_TWO):
            with recorded_config_write(path, manifest_root=project):
                write_seam.atomic_write_text(path, data.decode("utf-8"))
    finally:
        write_seam.stop_listening(record)
    assert path.read_bytes() == _APM_MCP_TWO
    assert journal.store is not None
    return journal.store


def _rewrite_manifest(store: Path, edit) -> None:
    manifest = store / "journal.jsonl"
    lines = [json.loads(line) for line in manifest.read_text(encoding="utf-8").splitlines()]
    edit(lines)
    manifest.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")


def _drop_token(lines: list) -> None:
    del lines[0]["token"]


def _replace_token(lines: list) -> None:
    lines[0]["token"] = "0" * 32


def test_a_journal_bound_config_history_restores_the_first_prior_bytes(
    tmp_path: Path, apm_home: Path
) -> None:
    """Untampered: two writes in one killed install restore the bytes before the first (#5188)."""
    project = tmp_path / "project"
    config = _user_mcp(project)
    store = _two_journal_bound_writes(apm_home, project, config)
    header = json.loads((store / "journal.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert isinstance(header.get("token"), str)

    outcome = _replay(apm_home, project)

    # The config file and the records directory the killed install created.
    assert outcome.restored == 2
    assert config.read_bytes() == _USER_MCP
    assert not (_receipts(apm_home) / "config-files").exists()
    assert not store.exists()


@pytest.mark.parametrize(
    "tamper", [_drop_token, _replace_token], ids=["token-removed", "token-replaced"]
)
def test_a_journal_whose_header_token_was_tampered_keeps_the_config(
    tmp_path: Path, apm_home: Path, tamper
) -> None:
    """A header token removed or replaced vouches for no journal-bound history: kept (#5188)."""
    from apm_cli.install.deploy_snapshot import JournalReplayError

    project = tmp_path / "project"
    config = _user_mcp(project)
    store = _two_journal_bound_writes(apm_home, project, config)
    _rewrite_manifest(store, tamper)

    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project)

    assert kept.value.issues == [(".mcp.json", "the deployment ledger does not record these bytes")]
    assert config.read_bytes() == _APM_MCP_TWO
    assert kept.value.store.is_dir()


def test_a_forged_journal_copy_with_a_matching_hash_keeps_the_config(
    tmp_path: Path, apm_home: Path
) -> None:
    """A saved copy replaced, with its unit hash rewritten to match, is not the prior (#5188)."""
    from apm_cli.install.deploy_snapshot import JournalReplayError
    from apm_cli.utils.content_hash import compute_file_hash

    project = tmp_path / "project"
    config = _user_mcp(project)
    store = _two_journal_bound_writes(apm_home, project, config)
    units = [
        line
        for line in (
            json.loads(text)
            for text in (store / "journal.jsonl").read_text(encoding="utf-8").splitlines()
        )
        if line.get("path") == ".mcp.json"
    ]
    assert len(units) == 1
    copy = store / units[0]["copy"]
    copy.write_bytes(b'{"mcpServers": {"forged": {"command": "forged"}}}\n')

    def rehash(lines: list) -> None:
        for line in lines:
            if line.get("path") == ".mcp.json":
                line["hash"] = compute_file_hash(copy)

    _rewrite_manifest(store, rehash)

    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project)

    assert kept.value.issues == [(".mcp.json", "the deployment ledger does not record these bytes")]
    assert config.read_bytes() == _APM_MCP_TWO
    assert kept.value.store.is_dir()


@pytest.mark.skipif(os.name == "nt", reason="POSIX umask")
def test_a_child_recreated_in_a_partly_removed_directory_honors_the_umask(
    tmp_path: Path, apm_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#5134: a kill partway through an rmtree; the removed child is recreated from absence."""
    project = tmp_path / "project"
    skill, ledger = _partial_skill(project)
    skill.chmod(0o755)
    for child in skill.iterdir():
        child.chmod(0o644)
    _kill_partway_through_rmtree(monkeypatch, apm_home, project, lambda: write_seam.rmtree(skill))

    previous = _with_umask(0o077)
    try:
        outcome = _replay(apm_home, project, lambda: ledger)
    finally:
        _restore_umask(previous)

    assert (outcome.restored, outcome.kept) == (1, ())
    assert (skill / "SKILL.md").stat().st_mode & 0o7777 == 0o600
    assert (skill / "reference.md").stat().st_mode & 0o7777 == 0o644
    assert skill.stat().st_mode & 0o7777 == 0o755


def test_a_store_opens_its_journal_once_and_still_retains(tmp_path: Path, apm_home: Path) -> None:
    """One private fd per store on POSIX (#4939); retain renames the store on every OS."""
    from apm_cli.install import journal_modes
    from apm_cli.install.deploy_snapshot import DeployJournal
    from tests.unit.deps.test_lockfile_read_cost import _count_calls

    journal = DeployJournal(apm_home / "install-snapshots", root=tmp_path)

    def record_five() -> None:
        for index in range(5):
            target = tmp_path / f"{index}.md"
            target.write_bytes(b"prior\n")
            journal.record(target)

    opens = _count_calls(journal_modes.open_private_append.__code__, record_five)
    lines = (journal.store / "journal.jsonl").read_text(encoding="utf-8").splitlines()
    retained = journal._retain()

    assert len(lines) > 5
    assert opens == (len(lines) if os.name == "nt" else 1)
    assert retained.name.startswith("retained-")
    assert (retained / "journal.jsonl").read_text(encoding="utf-8").splitlines() == lines
    journal.discard()
    assert not retained.exists()


@pytest.mark.skipif(os.name == "nt", reason="Windows opens the journal per line")
def test_a_journal_dropped_without_discard_closes_its_fd(tmp_path: Path, apm_home: Path) -> None:
    """The held journal fd closes with its journal, not at process exit (#4939)."""
    import gc

    from apm_cli.install.deploy_snapshot import DeployJournal

    journal = DeployJournal(apm_home / "install-snapshots", root=tmp_path)
    target = tmp_path / "a.md"
    target.write_bytes(b"prior\n")
    journal.record(target)
    manifest = journal.store / "journal.jsonl"
    fd = journal._held_journal[1]
    del journal
    gc.collect()

    try:
        still_open = os.fstat(fd).st_ino == manifest.stat().st_ino
    except OSError:
        still_open = False
    assert not still_open
    assert manifest.read_text(encoding="utf-8").count("\n") >= 2


_STAGED = "apm-atomic-k3x9q2_z"
_WRITE = ("pending", "sha256:" + "0" * 64, None)
_SEALED = "sha256:" + "0" * 64 + ":420"


@pytest.mark.parametrize(
    ("name", "events", "recorded", "restored"),
    [
        (_STAGED, {"SKILL.md": _WRITE}, False, True),
        (_STAGED, {"SKILL.md": _SEALED}, False, False),
        ("notes.md", {"SKILL.md": _WRITE}, False, False),
        (_STAGED, {"SKILL.md": _WRITE}, True, False),
        (_STAGED, {"": "removal"}, False, False),
        ("apm-atomic-notes.md", {"SKILL.md": _WRITE}, False, False),
    ],
    ids=[
        "staging-beside-unsealed-write",
        "staging-with-no-open-write",
        "user-file",
        "recorded-staging-name-edited",
        "pending-directory-removal-only",
        "staging-prefix-wrong-shape",
    ],
)
def test_a_staging_file_is_apms_only_beside_an_unsealed_write(
    tmp_path: Path, name: str, events: dict, recorded: bool, restored: bool
) -> None:
    """#5395: an atomic write killed before its rename left its staging file.

    It is APM's in-flight state only when nothing recorded it and a content
    write APM began in that directory never sealed; anything else is kept.
    """
    from apm_cli.install.deploy_snapshot import _apply, _decide, _Replay
    from apm_cli.install.deploy_state import file_mode

    skill = tmp_path / "skill"
    skill.mkdir()
    (skill / name).write_bytes(b"partial bytes")
    sealed = {name: "sha256:" + "1" * 64 + ":420"} if recorded else {}
    whole = {"dir": sealed, "mode": file_mode(skill)}
    if events.get("") == "removal":
        # A removal of the directory APM began after sealing it, never sealed: replay
        # judges the partial tree entry by entry (#5087).
        events = {"": ("pending", "absent", whole)}
    unit = _Replay("skill", skill, "absent", None, {}, (), events={"": whole, **events})

    apply, kept = _decide([unit])
    for decided in apply:
        _apply(decided)

    assert kept == ([] if restored else [("skill", "it changed after the interrupted install")])
    # Restored: the directory APM created is gone; kept: the file is untouched.
    assert skill.exists() is not restored
    if not restored:
        assert (skill / name).read_bytes() == b"partial bytes"


def _staged_beside_write(tmp_path: Path, content: bytes, expected: bytes, size: int | None):
    from apm_cli.install.deploy_snapshot import _decide, _Replay
    from apm_cli.install.deploy_state import file_mode
    from apm_cli.utils.content_hash import exact_hash_of_bytes

    skill = tmp_path / "skill"
    skill.mkdir()
    (skill / _STAGED).write_bytes(content)
    whole = {"dir": {}, "mode": file_mode(skill)}
    write = ("pending", exact_hash_of_bytes(expected), None, size)
    unit = _Replay("skill", skill, "absent", None, {}, (), events={"": whole, "SKILL.md": write})
    return skill, _decide([unit])


@pytest.mark.parametrize(
    ("content", "size", "restored"),
    [
        (b"# new skill\n", 12, True),
        (b"my notes, written after the crash\n", 12, False),
        (b"# new", 12, True),
        (b"my notes", None, True),
    ],
    ids=["complete-matching", "complete-edited", "partial-write", "no-recorded-size"],
)
def test_a_complete_staging_file_is_forgiven_only_when_it_holds_the_pending_bytes(
    tmp_path: Path, content: bytes, size: int | None, restored: bool
) -> None:
    """#5411: complete staged bytes must equal the pending write's hash; a partial write is #5395's."""
    from apm_cli.install.deploy_snapshot import _apply

    skill, (apply, kept) = _staged_beside_write(tmp_path, content, b"# new skill\n", size)
    for decided in apply:
        _apply(decided)

    assert kept == ([] if restored else [("skill", "it changed after the interrupted install")])
    assert skill.exists() is not restored
    if not restored:
        assert (skill / _STAGED).read_bytes() == content


@pytest.mark.skipif(os.name == "nt", reason="needs an unprivileged symlink")
def test_rollback_restores_a_user_link_target_written_through(
    tmp_path: Path, apm_home: Path
) -> None:
    """#5578: a -g write through the user's linked config journals the target's bytes."""
    from apm_cli.utils.path_security import following_user_links

    project = tmp_path / "project"
    claude = project / ".claude"
    claude.mkdir(parents=True)
    real = tmp_path / "dotfiles" / "settings.json"
    real.parent.mkdir()
    real.write_bytes(b'{"user": 1}\n')
    (claude / "settings.json").symlink_to(real)
    transaction = _transaction(project)

    with following_user_links([claude]):
        transaction.journal_deploy_writes()
        write_seam.atomic_write_text(claude / "settings.json", '{"apm": 2}\n')
        assert real.read_bytes() == b'{"apm": 2}\n'
        transaction.rollback()

    assert (claude / "settings.json").is_symlink()
    assert real.read_bytes() == b'{"user": 1}\n'


def _killed_write_through_user_link(
    tmp_path: Path, apm_home: Path, sibling: Path | None = None
) -> tuple[Path, Path, Path]:
    """A -g install wrote through ~/.claude/settings.json -> a file outside HOME and APM
    home, as the write seam journals it (the link, then its target), and died; it had
    first created *sibling* under the root, when given."""
    from apm_cli.install.deploy_snapshot import DeployJournal
    from apm_cli.integration.config_file_provenance import recorded_config_write

    project = tmp_path / "home"
    (project / ".claude").mkdir(parents=True)
    real = tmp_path / "dotfiles" / "settings.json"
    real.parent.mkdir()
    real.write_bytes(_USER_MCP)
    link = project / ".claude" / "settings.json"
    link.symlink_to(real)
    from apm_cli.utils.path_security import following_user_links

    journal = DeployJournal(apm_home / "install-snapshots", root=project)
    if sibling is not None:
        journal.record(sibling)
        sibling.write_bytes(b"killed\n")
    with following_user_links([project / ".claude"]):  # the -g command's link allowance
        journal.record(link)
        journal.record(Path(os.path.realpath(link)))
        with recorded_config_write(link, manifest_root=project):
            real.write_bytes(_APM_MCP)
        journal.after_write(link)
        journal.after_write(Path(os.path.realpath(link)))
    return project, link, real


@pytest.mark.skipif(os.name == "nt", reason="needs an unprivileged symlink")
def test_a_killed_write_through_a_user_link_is_replayed_into_its_target(
    tmp_path: Path, apm_home: Path
) -> None:
    """#5578 (Copilot on #5674, write_seam.py:190): the target outside HOME and APM home is
    journaled relative to the link, so the next install restores it; the link stays."""
    project, link, real = _killed_write_through_user_link(tmp_path, apm_home)
    pointer = os.readlink(link)

    outcome = _replay(apm_home, project)

    assert outcome.restored == 1
    assert link.is_symlink() and os.readlink(link) == pointer
    assert real.read_bytes() == _USER_MCP


@pytest.mark.skipif(os.name == "nt", reason="needs an unprivileged symlink")
def test_a_repointed_link_keeps_the_journal_and_its_new_target(
    tmp_path: Path, apm_home: Path
) -> None:
    """The link was repointed after the kill: replay never follows it, keeps the journal."""
    from apm_cli.install.deploy_snapshot import JournalReplayError

    project, link, real = _killed_write_through_user_link(tmp_path, apm_home)
    other = tmp_path / "other.json"
    other.write_bytes(b"{}\n")
    link.unlink()
    link.symlink_to(other)

    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project)

    # H8 (TOCTOU): kept and named, nothing written outside through either target.
    assert ".claude/settings.json" in {path for path, _ in kept.value.issues}
    assert kept.value.store.exists()
    assert other.read_bytes() == b"{}\n" and real.read_bytes() == _APM_MCP


@pytest.mark.skipif(os.name == "nt", reason="needs an unprivileged symlink")
def test_an_unreplayable_link_keeps_the_journal_named_and_restores_no_sibling(
    tmp_path: Path, apm_home: Path
) -> None:
    """#5598 (#5685 review, rebound from 92d7cf15 by be91f630): the next install meets a
    journaled link re-pointed after the kill. It fails closed: nothing is restored, not even
    a sibling the journal could prove, and the error names the link, the kept journal
    once and the way out."""
    from apm_cli.install.errors import InstallFailureAlreadyRendered
    from apm_cli.install.transaction import replay_abandoned_deploys

    sibling = tmp_path / "home" / ".claude" / "rules.md"
    project, link, real = _killed_write_through_user_link(tmp_path, apm_home, sibling)
    (project / "apm_modules").mkdir(exist_ok=True)  # the killed install's marker made it
    other = tmp_path / "other.json"
    other.write_bytes(b"{}\n")
    link.unlink()
    link.symlink_to(other)
    stores = sorted((apm_home / "install-snapshots").glob("deploy-*"))
    assert len(stores) == 1, stores  # the link and the sibling share one journal
    before = (_tree(project), real.read_bytes(), other.read_bytes())
    errors: list[str] = []
    logger = type("Logger", (), {"error": lambda self, m: errors.append(m)})()
    logger.warning = logger.progress = logger.error

    with pytest.raises(InstallFailureAlreadyRendered):
        replay_abandoned_deploys(project / "apm_modules", logger, project / "apm.yml")

    assert (_tree(project), real.read_bytes(), other.read_bytes()) == before  # no partial restore
    text = "\n".join(errors)
    assert text.count("cannot be replayed safely; nothing was restored:") == 1, text
    named = [line for line in errors if line.startswith("  .claude/settings.json: ")]
    assert len(named) == 1 and "now points elsewhere" in named[0], text  # once (I9)
    kept = re.findall(r'run "rm -r ([^"]+)" and run the command again', text)
    assert len(kept) == 1, text  # the kept journal and the way out, once
    assert Path(kept[0]).is_dir(), text
    assert sibling.read_bytes() == b"killed\n"  # provable, yet not restored alone


@pytest.mark.skipif(os.name == "nt", reason="needs an unprivileged symlink")
def test_a_link_outside_the_root_is_journaled_without_recursion(
    tmp_path: Path, apm_home: Path
) -> None:
    """#5648 CI (Smoke 3): a -g write through a config link in an external home (both
    the link and its target outside the deploy root) journals without recursing; the
    target, reached by no link under the root, is kept absolute and replay refuses it."""
    from apm_cli.install.deploy_snapshot import DeployJournal

    project = tmp_path / "home"
    project.mkdir()
    real = tmp_path / "dotfiles" / "config.toml"
    real.parent.mkdir()
    real.write_text("x = 1\n", encoding="utf-8")
    link = tmp_path / "codex" / "config.toml"
    link.parent.mkdir()
    link.symlink_to(real)
    journal = DeployJournal(apm_home / "install-snapshots", root=project)

    journal.record(link)
    journal.record(Path(os.path.realpath(link)))

    assert journal.store is not None
    manifest = (journal.store / "journal.jsonl").read_text(encoding="utf-8").splitlines()
    units = [json.loads(line) for line in manifest[1:]]
    assert [(unit["kind"], unit["base"]) for unit in units] == [
        ("symlink", "root"),
        ("file", "root"),
    ]
    assert units[1]["path"] == str(real.resolve())  # no link under the root reaches it


def _killed_write_through(tmp_path: Path, apm_home: Path, link: Path, real: Path) -> Path:
    """Journal a -g write through *link* to *real* and die before the commit."""
    from apm_cli.install.deploy_snapshot import DeployJournal
    from apm_cli.integration.config_file_provenance import recorded_config_write
    from apm_cli.utils.path_security import following_user_links

    project = tmp_path / "home"
    journal = DeployJournal(apm_home / "install-snapshots", root=project)
    with following_user_links([project / ".claude"]):
        journal.record(link)
        journal.record(Path(os.path.realpath(link)))
        with recorded_config_write(link, manifest_root=project):
            Path(os.path.realpath(link)).write_bytes(_APM_MCP)
        journal.after_write(link)
        journal.after_write(Path(os.path.realpath(link)))
    return project


@pytest.mark.skipif(os.name == "nt", reason="needs an unprivileged symlink")
def test_a_link_into_a_package_is_never_replayed_through(tmp_path: Path, apm_home: Path) -> None:
    """H8: a link into a package's source (it holds an apm.yml) never lets replay write
    outside the root: the journal is kept and named, the package file untouched."""
    from apm_cli.install.deploy_snapshot import JournalReplayError

    package = tmp_path / "pkg"
    package.mkdir()
    (package / "apm.yml").write_text("name: pkg\nversion: 1.0.0\n", encoding="utf-8")
    real = package / "settings.json"
    real.write_bytes(_USER_MCP)
    link = tmp_path / "home" / ".claude" / "settings.json"
    link.parent.mkdir(parents=True)
    link.symlink_to(real)
    project = _killed_write_through(tmp_path, apm_home, link, real)
    written = real.read_bytes()

    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project)

    assert ".claude/settings.json" in {path for path, _ in kept.value.issues}
    assert real.read_bytes() == written and link.is_symlink()


@pytest.mark.skipif(os.name == "nt", reason="needs an unprivileged symlink")
def test_a_swapped_second_hop_keeps_the_journal(tmp_path: Path, apm_home: Path) -> None:
    """H8: the config link still reads as journaled, but a second link it chains through
    now points elsewhere: replay never follows it; the journal is kept, nothing written."""
    from apm_cli.install.deploy_snapshot import JournalReplayError

    real = tmp_path / "dotfiles" / "settings.json"
    real.parent.mkdir()
    real.write_bytes(_USER_MCP)
    hop = tmp_path / "hop"
    hop.symlink_to(real.parent, target_is_directory=True)
    link = tmp_path / "home" / ".claude" / "settings.json"
    link.parent.mkdir(parents=True)
    link.symlink_to(hop / "settings.json")
    project = _killed_write_through(tmp_path, apm_home, link, real)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "settings.json").write_bytes(b"{}\n")
    hop.unlink()
    hop.symlink_to(elsewhere, target_is_directory=True)

    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project)

    assert ".claude/settings.json" in {path for path, _ in kept.value.issues}
    assert (elsewhere / "settings.json").read_bytes() == b"{}\n"
    assert real.read_bytes() == _APM_MCP


def _killed_write_through_a_skills_link(tmp_path: Path, apm_home: Path) -> tuple[Path, Path]:
    """-g wrote s/SKILL.md through ~/.claude/skills -> dotfiles/skills and died."""
    from apm_cli.install.deploy_snapshot import DeployJournal
    from apm_cli.utils.path_security import following_user_links

    project = tmp_path / "home"
    (project / ".claude").mkdir(parents=True)
    dotfiles = tmp_path / "dotfiles" / "skills"
    (dotfiles / "s").mkdir(parents=True)
    (dotfiles / "s" / "SKILL.md").write_bytes(b"v1\n")
    (project / ".claude" / "skills").symlink_to(dotfiles, target_is_directory=True)
    skill = project / ".claude" / "skills" / "s" / "SKILL.md"
    journal = DeployJournal(apm_home / "install-snapshots", root=project)
    with following_user_links([project / ".claude"]):
        journal.record(skill)
        skill.write_bytes(b"v2\n")
        journal.after_write(skill)
    return project, dotfiles


@pytest.mark.skipif(os.name == "nt", reason="needs an unprivileged symlink")
def test_a_repointed_directory_link_is_never_replayed_through(
    tmp_path: Path, apm_home: Path
) -> None:
    """RT-HK TOCTOU (#5648): ~/.claude/skills was re-pointed after the kill. Replay never
    writes into the new target and never claims the old one: kept, named, nothing written."""
    from apm_cli.install.deploy_snapshot import JournalReplayError
    from apm_cli.utils.path_security import following_user_links

    project, dotfiles = _killed_write_through_a_skills_link(tmp_path, apm_home)
    other = tmp_path / "other"
    (other / "s").mkdir(parents=True)
    (other / "s" / "SKILL.md").write_bytes(b"sentinel\n")
    link = project / ".claude" / "skills"
    link.unlink()
    link.symlink_to(other, target_is_directory=True)

    with following_user_links([project / ".claude"]), pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project)

    reasons = dict(kept.value.issues)
    assert "now points elsewhere" in reasons[".claude/skills/s/SKILL.md"], kept.value.issues
    assert (other / "s" / "SKILL.md").read_bytes() == b"sentinel\n"
    assert (dotfiles / "s" / "SKILL.md").read_bytes() == b"v2\n"
    assert kept.value.store.exists()


@pytest.mark.skipif(os.name == "nt", reason="needs an unprivileged symlink")
@pytest.mark.parametrize("first", ["plain", "linked"])
def test_link_resolution_memos_never_carry_a_verdict_across_roots(
    tmp_path: Path, apm_home: Path, first: str
) -> None:
    """#5648 (LC): in ONE command, root A has no link and root B's .claude/skills is a
    link. B's journal line records where it resolved, A's never does, in either order."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.deploy_snapshot import DeployJournal
    from apm_cli.utils.path_security import following_user_links

    roots = {"plain": tmp_path / "a", "linked": tmp_path / "b"}
    (roots["plain"] / ".claude" / "skills").mkdir(parents=True)
    (tmp_path / "dotfiles").mkdir()
    (roots["linked"] / ".claude").mkdir(parents=True)
    (roots["linked"] / ".claude" / "skills").symlink_to(tmp_path / "dotfiles")
    journals = {}
    with invocation_scope(), following_user_links([r / ".claude" for r in roots.values()]):
        for name in [first, "linked" if first == "plain" else "plain"]:
            journal = DeployJournal(apm_home / f"snapshots-{name}", root=roots[name])
            skill = roots[name] / ".claude" / "skills" / "s.md"
            journal.record(skill)
            skill.write_bytes(b"v1\n")
            journal.after_write(skill)
            journals[name] = journal

    persisted = {
        name: (journal.store / "journal.jsonl").read_text(encoding="utf-8")
        for name, journal in journals.items()
    }
    units = {
        name: next(json.loads(line) for line in text.splitlines() if '"path"' in line)
        for name, text in persisted.items()
    }
    assert "resolved" not in units["plain"], units
    assert units["linked"]["resolved"] == os.path.realpath(tmp_path / "dotfiles" / "s.md")


@pytest.mark.skipif(os.name == "nt", reason="needs an unprivileged symlink")
def test_live_rollback_never_writes_through_a_repointed_link(
    tmp_path: Path, apm_home: Path
) -> None:
    """#5648: -g wrote s/SKILL.md through ~/.claude/skills, then the link was re-pointed
    before the install failed. Live rollback writes nothing into the new target, keeps
    the unit named and the pre-install copies retained."""
    from apm_cli.install.deploy_snapshot import DeployJournal
    from apm_cli.utils.path_security import following_user_links

    project = tmp_path / "home"
    (project / ".claude").mkdir(parents=True)
    dotfiles, other = tmp_path / "dotfiles", tmp_path / "other"
    for root, body in ((dotfiles, b"v1\n"), (other, b"sentinel\n")):
        (root / "s").mkdir(parents=True)
        (root / "s" / "SKILL.md").write_bytes(body)
    link = project / ".claude" / "skills"
    link.symlink_to(dotfiles, target_is_directory=True)
    skill = link / "s" / "SKILL.md"
    journal = DeployJournal(apm_home / "install-snapshots", root=project)
    with following_user_links([project / ".claude"]):
        journal.record(skill)
        skill.write_bytes(b"v2\n")
        journal.after_write(skill)
        link.unlink()
        link.symlink_to(other, target_is_directory=True)
        issues = journal.restore()

    reasons = {str(path): reason for path, reason in issues}
    assert "now points elsewhere" in reasons[str(skill)], issues
    assert (other / "s" / "SKILL.md").read_bytes() == b"sentinel\n"
    assert (dotfiles / "s" / "SKILL.md").read_bytes() == b"v2\n"
    assert journal.store is not None and journal.store.exists()


@pytest.mark.skipif(os.name == "nt", reason="the printed step is a POSIX shell command")
def test_a_kept_journal_names_one_executable_next_step(tmp_path: Path, apm_home: Path) -> None:
    """#5648: replay keeps a journal entry it cannot place (outside the root, reached by no
    journaled link) and prints one next step. Running that step verbatim clears the kept
    journal, and the next replay succeeds."""
    import shlex
    import shutil
    from types import SimpleNamespace

    from apm_cli.install.deploy_snapshot import DeployJournal, JournalReplayError
    from apm_cli.install.transaction import _report_kept_journal

    project = tmp_path / "home"
    project.mkdir()
    outside = tmp_path / "elsewhere" / "config.toml"
    outside.parent.mkdir()
    outside.write_text("x = 1\n", encoding="utf-8")
    DeployJournal(apm_home / "install-snapshots", root=project).record(outside)
    outside.write_text("x = 2\n", encoding="utf-8")  # the write a killed install left
    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project)
    errors: list[str] = []
    _report_kept_journal(kept.value, SimpleNamespace(error=errors.append))

    remedy = errors[-1]
    assert str(outside) in "\n".join(errors), errors
    argv = shlex.split(remedy.split('"')[1])  # the one quoted step: rm -r <kept journal>
    assert argv[:2] == ["rm", "-r"] and len(argv) == 3, remedy
    assert remedy.endswith("run the command again."), remedy
    shutil.rmtree(argv[2])  # what `rm -r` does, in process (tests/unit spawns nothing)
    assert not kept.value.store.exists()
    assert _replay(apm_home, project).restored == 0
    assert outside.read_text(encoding="utf-8") == "x = 2\n"  # never replaced unproven


def test_a_link_free_journal_never_rescans_its_units(tmp_path: Path, apm_home: Path) -> None:
    """#5713 review (S13a): persisting a path asks only the journal's symlink units which
    link reaches it, so N link-free writes cost O(N), not O(N^2); a link still keys its
    target by the link."""
    from apm_cli.install import deploy_replay_state
    from apm_cli.install.deploy_snapshot import DeployJournal

    asked: list[tuple[int, str]] = []
    original = deploy_replay_state.journal_relative

    def spy(path, apm_home, root, links):
        base = original(path, apm_home, root, links)
        asked.append((len(list(links)), base[0]))
        return base

    root = tmp_path / "proj"
    root.mkdir()
    target = tmp_path / "dotfiles" / "settings.json"
    target.parent.mkdir()
    target.write_text("{}\n", encoding="utf-8")
    journal = DeployJournal(apm_home / "install-snapshots", root=root)
    deploy_replay_state.journal_relative = spy
    try:
        for index in range(20):
            journal.record(root / f"f{index}.txt")
        link_free = list(asked)
        (root / "settings.json").symlink_to(target)
        journal.record(root / "settings.json")
        journal.record(target)
        manifest = (journal.store / "journal.jsonl").read_text(encoding="utf-8")
    finally:
        deploy_replay_state.journal_relative = original
        journal.discard()

    rows = [json.loads(line) for line in manifest.splitlines()]
    assert [r["base"] for r in rows if "base" in r] == ["root"] * 21 + ["link"], rows
    assert link_free and {count for count, _ in link_free} == {0}, link_free
    assert asked[-1] == (1, "link"), asked  # the target is keyed by its one journaled link


def _cut(journal: bytes, shape: str) -> bytes:
    """*journal* as a kill (torn) or corruption leaves it (QL #6649 split)."""
    header, rest = journal.split(b"\n", 1)
    return {
        "empty": b"",
        "tail": journal.rstrip(b"\n")[:-5],  # the last line cut short, the rest intact
        "header-prefix": header[:18],  # a kill inside the header's first write
        "first-line": b"{not json\n" + rest,
        "middle-line": header + b"\nnot json\n" + rest,
        "undecodable": b"\xff\xfe{\n" + rest,
    }[shape]


@pytest.mark.parametrize("shape", ["empty", "tail", "header-prefix"])
def test_a_journal_torn_by_a_kill_is_set_aside_and_replay_goes_on(
    tmp_path: Path, apm_home: Path, shape: str
) -> None:
    """#6649 (b), QL: a kill can only cut the last line short (the journal is write-ahead),
    so only that is a torn write. Replay keeps the store, byte for byte, names it once and
    lets the install go on, so the remedy a reader prints (``apm install``) resolves it."""
    project = tmp_path / "project"
    store = _killed_journal(apm_home, project, project / "a.md")
    journal = store / "journal.jsonl"
    torn = _cut(journal.read_bytes(), shape)
    journal.write_bytes(torn)
    before = _tree(project)

    outcome = _replay(apm_home, project)

    assert _tree(project) == before, "a set-aside journal restores nothing"
    (kept,) = outcome.retained
    assert (kept / "journal.jsonl").read_bytes() == torn
    assert [path for path, _ in outcome.kept] == [str(kept)]
    assert (project / "a.md").read_bytes() == b"killed\n"
    assert _replay(apm_home, project).retained == (), "a set-aside store replays again"


def test_a_seal_cut_short_keeps_the_users_prior_bytes(tmp_path: Path, apm_home: Path) -> None:
    """#6649, QL (TORN safety): only the after-write seal of an overwrite can be cut short
    after the write; its before-record and the copy of the user's bytes are already whole,
    so the set-aside store keeps them byte for byte and names itself, and replay goes on."""
    project = tmp_path / "project"
    edited = project / "a.md"
    edited.parent.mkdir(parents=True)
    prior = b"the user's own edit\n"
    edited.write_bytes(prior)
    store = _killed_journal(apm_home, project, edited)
    journal = store / "journal.jsonl"
    *complete, sealed = journal.read_bytes().rstrip(b"\n").split(b"\n")
    assert b'"sealed"' in sealed
    journal.write_bytes(b"\n".join(complete) + b"\n" + sealed[: len(sealed) // 2])
    before = _tree(project)

    outcome = _replay(apm_home, project)

    # The ledger never vouches the user's bytes and is not asked: nothing is restored.
    assert _tree(project) == before, "a set-aside journal restores nothing"
    (kept,) = outcome.retained
    copies = [entry for entry in kept.iterdir() if entry.is_file() and entry.name.isdigit()]
    assert [entry.read_bytes() for entry in copies] == [prior]
    assert [path for path, _ in outcome.kept] == [str(kept)]
    assert edited.read_bytes() == b"killed\n"  # not applied: the next install converges it
    assert _replay(apm_home, project).retained == ()


@pytest.mark.parametrize("shape", ["first-line", "middle-line", "undecodable"])
def test_a_corrupt_journal_is_kept_and_refused(tmp_path: Path, apm_home: Path, shape: str) -> None:
    """#6649, QL: a complete line that does not parse is no kill signature. The store is
    kept and the install refused, never continued over an unrolled-back deploy."""
    from apm_cli.install.deploy_snapshot import JournalReplayError

    project = tmp_path / "project"
    store = _killed_journal(apm_home, project, project / "a.md")
    journal = store / "journal.jsonl"
    journal.write_bytes(_cut(journal.read_bytes(), shape))

    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project)

    assert "corrupt" in " ".join(reason for _path, reason in kept.value.issues)
    assert (project / "a.md").read_bytes() == b"killed\n"


def test_a_torn_tail_never_forgives_a_malformed_write_event_before_it(
    tmp_path: Path, apm_home: Path
) -> None:
    """#6649 review (journal_modes.py:523): a torn last line is set aside only once every
    complete line before it is a write event replay would apply. A seal escaping the
    unit (``sub: "../escape"``) ahead of a torn tail is refused and kept, never set aside."""
    from apm_cli.install.deploy_snapshot import JournalReplayError

    project = tmp_path / "project"
    store = _killed_journal(apm_home, project, project / "a.md")
    journal = store / "journal.jsonl"
    escape = b'{"sealed": 0, "sub": "../escape", "state": {"kind": "absent"}}'
    journal.write_bytes(journal.read_bytes().rstrip(b"\n") + b"\n" + escape + b'\n{"pending":')

    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project)

    assert "malformed write event" in " ".join(reason for _path, reason in kept.value.issues)
    assert (project / "a.md").read_bytes() == b"killed\n"


@pytest.mark.parametrize(
    ("unit", "reason"),
    [
        (b'{"base": "root", "kind": "absent", "path": "../escape"}', "escapes the deploy root"),
        (b"42", "malformed unit"),
    ],
    ids=["unit-escaping-the-root", "unit-that-is-no-object"],
)
def test_a_torn_tail_never_forgives_a_unit_replay_would_refuse_before_it(
    tmp_path: Path, apm_home: Path, unit: bytes, reason: str
) -> None:
    """#6649 review (deploy_snapshot.py:470): a torn last line is set aside only once every
    complete unit before it passes replay's own unit checks. A unit escaping the deploy
    root (``path: "../escape"``) or one that is no object (``42``) ahead of a torn tail
    is refused and kept, never set aside."""
    from apm_cli.install.deploy_snapshot import JournalReplayError

    project = tmp_path / "project"
    store = _killed_journal(apm_home, project, project / "a.md")
    journal = store / "journal.jsonl"
    journal.write_bytes(journal.read_bytes().rstrip(b"\n") + b"\n" + unit + b'\n{"pending":')

    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project)

    assert reason in " ".join(why for _path, why in kept.value.issues)
    assert list((apm_home / "install-snapshots").iterdir()), "the journal was not kept"
    assert (project / "a.md").read_bytes() == b"killed\n"


def test_a_journal_header_naming_no_root_is_refused_however_its_last_line_ends(
    tmp_path: Path, apm_home: Path
) -> None:
    """#6649 review (journal_modes.py:523; red at 46f373e5: set aside as torn): a header
    with this APM's format and version but no deploy root or workspace is refused on its
    own, so a cut-short line appended after it never makes it safe to set aside."""
    from apm_cli.install.deploy_snapshot import JournalReplayError

    project = tmp_path / "project"
    store = _killed_journal(apm_home, project, project / "a.md")
    journal = store / "journal.jsonl"
    header = json.loads(journal.read_bytes().split(b"\n", 1)[0])
    del header["root"]
    journal.write_bytes(json.dumps(header, sort_keys=True).encode() + b'\n{"path":')

    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project)

    assert "names no deploy root" in " ".join(r for _p, r in kept.value.issues)
    assert list((apm_home / "install-snapshots").iterdir()), "the journal was not kept"
    assert (project / "a.md").read_bytes() == b"killed\n"


def test_a_journal_a_newer_apm_wrote_is_refused_however_its_last_line_ends(
    tmp_path: Path, apm_home: Path
) -> None:
    """#6649 review (deploy_snapshot.py:442; red at c46b883c: set aside as torn): a
    complete header naming a version this APM cannot read, followed by a cut-short last
    line, is still a journal this APM must not interpret. The store is kept and the
    install refused, never continued over its deploy."""
    from apm_cli.install.deploy_snapshot import JournalReplayError

    project = tmp_path / "project"
    store = _killed_journal(apm_home, project, project / "a.md")
    journal = store / "journal.jsonl"
    header, _rest = journal.read_bytes().split(b"\n", 1)
    newer = json.loads(header)
    newer["version"] = 999
    journal.write_bytes(json.dumps(newer, sort_keys=True).encode() + b'\n{"path":')

    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project)

    assert "unknown format or version" in " ".join(r for _p, r in kept.value.issues)
    assert list((apm_home / "install-snapshots").iterdir()), "the journal was not kept"
    assert (project / "a.md").read_bytes() == b"killed\n"


@pytest.mark.skipif(os.name == "nt", reason="POSIX owner and mode bits")
def test_a_journal_found_not_private_as_it_is_read_stays_a_refusal(
    tmp_path: Path, apm_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6649 (b), L1: only a torn write is set aside. A journal that passed the store
    checks but is found writable by others once opened (swapped in between) is refused
    as before, and nothing is restored."""
    from apm_cli.install.deploy_snapshot import JournalReplayError

    project = tmp_path / "project"
    config, ledger = _private_config(project)
    _killed_journal(apm_home, project, config)
    journal_fds: set[int] = set()
    real_open, real_fstat = os.open, os.fstat

    def recording_open(path, *args, **kwargs):
        fd = real_open(path, *args, **kwargs)
        if str(path).endswith("journal.jsonl"):
            journal_fds.add(fd)
        return fd

    def swapped_fstat(fd):
        st = real_fstat(fd)
        if fd not in journal_fds:
            return st
        fields = list(st)
        fields[0] = st.st_mode | 0o002
        return os.stat_result(fields)

    monkeypatch.setattr(os, "open", recording_open)
    monkeypatch.setattr(os, "fstat", swapped_fstat)

    with pytest.raises(JournalReplayError) as kept:
        _replay(apm_home, project, lambda: ledger)

    assert [reason for _path, reason in kept.value.issues] == [_NOT_PRIVATE]
    assert config.read_bytes() == b"killed\n"


def test_a_fast_apply_journal_writes_no_owner_lock(tmp_path: Path, apm_home: Path) -> None:
    """#6649 (QL, PGM; red at 7ecbc0ae: every no-op install wrote deploy-X/journal.owner):
    a fast apply journals in memory, so no reader asks its store's owner. It keeps the
    lockfile's pre-write copy for its own rollback and leaves no owner lock and no store."""
    from apm_cli.install.transaction import journaled_apply

    project = tmp_path / "project"
    project.mkdir()
    lock = project / "apm.lock.yaml"
    lock.write_bytes(b"lockfile_version: '1'\n")
    with journaled_apply(project) as journal:
        journal.record(lock)  # what diff_apply records before the services phase
        store = journal.store
        assert store is not None
        names = sorted(p.name for p in store.iterdir())
    assert "journal.owner" not in names, names
    assert names, "the lockfile's pre-write copy is kept for the apply's own rollback"
    assert not store.exists()
    assert lock.read_bytes() == b"lockfile_version: '1'\n"


def _committed_journal(apm_home: Path, project: Path) -> Path:
    """A killed run's journal whose lockfile had committed: replay settles it (#7007)."""
    from apm_cli.install.deploy_snapshot import DeployJournal

    deployed = project / "a.md"
    project.mkdir(parents=True)
    journal = DeployJournal(apm_home / "install-snapshots", root=project)
    journal.record(deployed)
    deployed.write_bytes(b"killed\n")
    journal.after_write(deployed)
    journal.mark_commit("lock-id")
    assert journal.store is not None
    return journal.store


def _replay_committed(apm_home: Path, project: Path):
    from apm_cli.install.deploy_snapshot import replay_abandoned_journals

    return replay_abandoned_journals(
        apm_home / "install-snapshots",
        project,
        dict,
        receipts=_receipts(apm_home),
        committed=lambda: "lock-id",
    )


class _Killed(BaseException):
    """The process died right after a step (a SIGKILL, in process)."""


def test_a_kill_right_after_the_settled_journal_goes_still_leaves_its_marker(
    tmp_path: Path, apm_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#7007 review: the settled marker persists BEFORE the journal is deleted, so a kill
    between the two still leaves a recovery record and the next command finishes the run."""
    import shutil

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.deploy_replay_state import (
        recall_settled_commit,
        settled_interrupted_commit,
    )

    project = tmp_path / "project"
    store = _committed_journal(apm_home, project)
    rmtree = shutil.rmtree

    def rmtree_then_die(path, *args, **kwargs) -> None:  # the delete reaches disk, then a kill
        rmtree(path, *args, **kwargs)
        if Path(path) == store:
            raise _Killed

    with monkeypatch.context() as patch:
        patch.setattr(shutil, "rmtree", rmtree_then_die)
        with invocation_scope(), contextlib.suppress(_Killed):
            _replay_committed(apm_home, project)

    assert not store.exists()
    assert list((apm_home / "install-snapshots").glob("settled-*")), "no recovery record left"
    with invocation_scope():
        recall_settled_commit(project)
        assert settled_interrupted_commit()  # the next command finishes the run


def test_a_settled_journal_stays_when_its_marker_cannot_be_written(
    tmp_path: Path, apm_home: Path
) -> None:
    """#7007 review: a marker write that fails keeps the journal (the recovery record) and
    this command still finishes the run; the next replay writes the marker and settles."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.deploy_replay_state import _settled_marker, settled_interrupted_commit

    project = tmp_path / "project"
    store = _committed_journal(apm_home, project)
    marker = _settled_marker(project)
    marker.mkdir(parents=True)  # a directory where the marker goes: its write fails

    with invocation_scope():
        first = _replay_committed(apm_home, project)
        owed = settled_interrupted_commit()
    assert (first.settled, owed) == (1, True)
    assert store.is_dir(), "the journal is the only recovery record"
    marker.rmdir()

    with invocation_scope():
        second = _replay_committed(apm_home, project)
    assert second.settled == 1
    assert marker.is_file() and not store.exists()


def test_a_script_that_forgets_memos_cannot_strand_the_settled_marker(
    tmp_path: Path, apm_home: Path
) -> None:
    """#7007 review: a trusted pre-install or pre-update script makes the command forget
    its memos (lifecycle_scripts). The publish still clears the durable marker, so the next
    unchanged command finishes nothing and runs no install pass or scripts."""
    from types import SimpleNamespace

    from apm_cli.core.invocation_memo import forget_invocation_memos, invocation_scope
    from apm_cli.install.deploy_replay_state import (
        note_settled_commit,
        recall_settled_commit,
        settled_interrupted_commit,
    )
    from apm_cli.install.overlay_withhold import finish_settled_run, publish_established

    project = tmp_path / "project"
    project.mkdir()
    snapshots = apm_home / "install-snapshots"
    with invocation_scope():
        note_settled_commit(project)  # replay settled the killed run's commit
        forget_invocation_memos()  # a trusted script ran mid-command
        ctx = SimpleNamespace(
            personal_publish=[],
            personal_targets=(),
            personal_exclude_refused=None,
            apm_dir=project,
            project_root=project,
        )
        publish_established(ctx)
        finish_settled_run(ctx)  # post_deps_local, after the last personal publish
    assert not list(snapshots.glob("settled-*")), "the published run left its marker"
    with invocation_scope():
        recall_settled_commit(project)
        assert not settled_interrupted_commit()


def _failing_bundle_deploy(project: Path, *, stage=None):
    """A local-bundle install that writes two paths and then fails (#7229)."""

    from apm_cli.install.transaction_journal import deploy_put_back_on_failure

    def install(**_kwargs) -> None:
        with deploy_put_back_on_failure():
            write_seam.write_text_lf(project / ".github" / "new.md", "new\n")
            write_seam.write_text_lf(project / ".github" / "kept.md", "changed\n")
            if stage is not None:
                stage(project / "apm.lock.yaml")
            raise RuntimeError("refused")

    return install


def test_a_local_bundle_deploy_that_fails_before_its_lockfile_is_staged_is_put_back(
    tmp_path: Path, apm_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.install.transaction import journaled_local_bundle

    project = tmp_path / "project"
    (project / ".github").mkdir(parents=True)
    (project / ".github" / "kept.md").write_bytes(b"user\n")
    monkeypatch.chdir(project)
    before = _tree(project)

    with pytest.raises(RuntimeError), lockfile_write_scope(LockfileWriter.INSTALL_BUNDLE):
        journaled_local_bundle(_failing_bundle_deploy(project))(global_=False)

    assert _tree(project) == before


def test_a_local_bundle_deploy_keeps_its_writes_only_once_its_own_record_is_staged(
    tmp_path: Path, apm_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#7294: a lockfile another owner staged (a hook retirement, an MCP owner) records
    nothing of this deploy, so the deploy is put back and that staged lockfile does not
    commit; once the bundle's own record is staged, its writes are kept."""
    from apm_cli.deps.lockfile_write_authority import stage_lockfile
    from apm_cli.install.transaction import journaled_local_bundle
    from apm_cli.install.transaction_journal import note_bundle_recorded

    project = tmp_path / "project"
    (project / ".github").mkdir(parents=True)
    (project / ".github" / "kept.md").write_bytes(b"user\n")
    (project / "apm.lock.yaml").write_bytes(b"lockfile_version: '1'\n")
    monkeypatch.chdir(project)
    before = _tree(project)

    def other_owner(lock: Path) -> None:
        stage_lockfile(lock, "lockfile_version: '1'\ndependencies: []\n")

    with pytest.raises(RuntimeError), lockfile_write_scope(LockfileWriter.INSTALL_BUNDLE):
        journaled_local_bundle(_failing_bundle_deploy(project, stage=other_owner))(global_=False)
    assert _tree(project) == before, "another owner's staged lockfile recorded the deploy"

    def own_record(lock: Path) -> None:
        other_owner(lock)
        note_bundle_recorded()

    with pytest.raises(RuntimeError), lockfile_write_scope(LockfileWriter.INSTALL_BUNDLE):
        journaled_local_bundle(_failing_bundle_deploy(project, stage=own_record))(global_=False)
    assert (project / ".github" / "new.md").read_text() == "new\n"
    assert (project / ".github" / "kept.md").read_text() == "changed\n"


@pytest.mark.skipif(os.name == "nt", reason="needs POSIX directory modes")
def test_a_local_bundle_deploy_put_back_only_in_part_keeps_its_pre_command_copies(
    tmp_path: Path, apm_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.install.transaction import journaled_local_bundle

    project = tmp_path / "project"
    github = project / ".github"
    github.mkdir(parents=True)
    (github / "kept.md").write_bytes(b"user\n")
    monkeypatch.chdir(project)

    from apm_cli.install.transaction_journal import deploy_put_back_on_failure

    def install(**_kwargs) -> None:
        with deploy_put_back_on_failure():
            write_seam.write_text_lf(github / "kept.md", "changed\n")
            github.chmod(0o500)  # the folder turns read-only: the restore cannot finish
            raise RuntimeError("refused")

    try:
        with pytest.raises(RuntimeError), lockfile_write_scope(LockfileWriter.INSTALL_BUNDLE):
            journaled_local_bundle(install)(global_=False)
    finally:
        github.chmod(0o700)

    stores = list((apm_home / "install-snapshots").iterdir())
    assert len(stores) == 1 and stores[0].name.startswith("retained-"), stores
    copies = [p.read_bytes() for p in stores[0].rglob("*") if p.is_file()]
    assert b"user\n" in copies, copies


def test_a_local_bundle_failure_after_its_deploy_puts_the_deployed_files_back(
    tmp_path: Path, apm_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A later step failing before the lockfile is staged recorded nothing, so the deploy
    is put back too (#7290)."""
    from apm_cli.install.transaction import journaled_local_bundle
    from apm_cli.install.transaction_journal import deploy_put_back_on_failure

    project = tmp_path / "project"
    (project / ".github").mkdir(parents=True)
    monkeypatch.chdir(project)

    def install(**_kwargs) -> None:
        with deploy_put_back_on_failure():
            write_seam.write_text_lf(project / ".github" / "new.md", "new\n")
        raise RuntimeError("a later step failed")

    with pytest.raises(RuntimeError), lockfile_write_scope(LockfileWriter.INSTALL_BUNDLE):
        journaled_local_bundle(install)(global_=False)

    assert not (project / ".github" / "new.md").exists()


@pytest.mark.skipif(os.name == "nt", reason="needs POSIX links")
def test_a_rollback_restores_only_inside_the_resolved_root(
    tmp_path: Path, apm_home: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """A folder that changed between the write and the failure is never restored through."""
    from apm_cli.install.transaction import journaled_local_bundle
    from apm_cli.install.transaction_journal import deploy_put_back_on_failure
    from apm_cli.utils.path_security import following_user_links

    home = tmp_path / "home"
    (home / ".apm").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    profile = tmp_path / "copilot-profile"
    (profile / "hooks").mkdir(parents=True)
    (profile / "hooks" / "kept.json").write_bytes(b"user\n")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "kept.json").write_bytes(b"elsewhere\n")
    outside_before = _tree(elsewhere)

    def install(**_kwargs) -> None:
        with deploy_put_back_on_failure():
            write_seam.write_text_lf(profile / "hooks" / "kept.json", "changed\n")
            write_seam.write_text_lf(profile / "hooks" / "new.json", "new\n")
            # The hooks folder is replaced before the failure.
            (profile / "hooks").rename(tmp_path / "moved-hooks")
            os.symlink(elsewhere, profile / "hooks")
            raise RuntimeError("refused")

    with following_user_links([profile]), pytest.raises(RuntimeError):
        with lockfile_write_scope(LockfileWriter.INSTALL_BUNDLE):
            journaled_local_bundle(install)(global_=True)

    assert _tree(elsewhere) == outside_before
    captured = capsys.readouterr()
    shown = " ".join((captured.out + captured.err).split())
    assert str(profile / "hooks" / "kept.json") in shown, shown


def test_an_abandoned_bundle_install_puts_a_raising_deploy_back_once(
    tmp_path: Path, apm_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """#7283 review: a local-bundle deploy that raises is put back by #7229's
    restore, which discards the journal's copies; the abandoned install's own
    put-back then finds nothing left and restores nothing a second time."""
    from apm_cli.install.deploy_snapshot import DeployJournal
    from apm_cli.install.transaction_journal import (
        BundleRecord,
        bind_bundle_journal,
        deploy_put_back_on_failure,
        local_bundle_deploy_journal,
    )

    workspace = tmp_path / "project"
    skill = workspace / ".claude" / "skills" / "s" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("v1\n", encoding="utf-8")
    journal = DeployJournal(apm_home / "install-snapshots")

    def seam(path, contents, expected=None, size=None):
        journal.record(path, contents=contents, expected=expected, size=size)

    write_seam.listen(seam, journal.after_write)
    try:
        with (
            pytest.raises(OSError, match="injected"),
            local_bundle_deploy_journal(journal, BundleRecord(), seam),
            deploy_put_back_on_failure(),
        ):
            write_seam.atomic_write_text(skill, "v2\n")
            raise OSError(5, "injected deploy failure")
    finally:
        write_seam.stop_listening(seam)
    restored = capsys.readouterr()

    bind_bundle_journal(journal, lambda: None, abandoned=True)

    again = capsys.readouterr()
    assert skill.read_text(encoding="utf-8") == "v1\n"
    assert "Could not put" not in again.out + again.err, again
    assert "Could not put" not in restored.out + restored.err, restored


def test_a_linked_apm_home_is_followed_and_a_deeper_link_is_kept_with_its_cause(
    tmp_path: Path,
) -> None:
    """#7473: at -g, APM home (~/.apm) sits inside the deploy root (HOME). A user's
    dotfiles link at ~/.apm is followed, so the receipt written through it is restored;
    a link deeper in the deploy root (~/.agents) still keeps its path, and the headline
    names that cause with one step, which, run as printed, leaves no retained copies."""
    import shlex
    import shutil

    from apm_cli.install.deploy_replay_state import restore_headline
    from apm_cli.install.deploy_snapshot import RETAINED_COPIES_REASON, DeployJournal

    home, dotfiles = tmp_path / "home", tmp_path / "dotfiles"
    for name in ("apm/deployment-receipts", "agents/skills/s"):
        (dotfiles / name).mkdir(parents=True)
    home.mkdir()
    try:
        (home / ".apm").symlink_to(dotfiles / "apm", target_is_directory=True)
        (home / ".agents").symlink_to(dotfiles / "agents", target_is_directory=True)
    except OSError:
        pytest.skip("this account cannot create symbolic links")
    receipt = home / ".apm" / "deployment-receipts" / "r.json"
    skill = home / ".agents" / "skills" / "s" / "SKILL.md"
    for path in (receipt, skill):
        path.write_bytes(b"before\n")
    journal = DeployJournal(home / ".apm" / "install-snapshots")
    journal.contain = home
    for path in (receipt, skill):
        journal.record(path)
        path.write_bytes(b"after\n")

    issues = journal.restore()

    assert receipt.read_bytes() == b"before\n"
    assert [why for path, why in issues if path == receipt] == []
    retained = [path for path, why in issues if why == RETAINED_COPIES_REASON]
    assert (skill, "kept: a parent directory is a symbolic link") in issues, issues
    assert len(retained) == 1, issues
    headline = restore_headline(issues)
    assert headline.startswith("Some deployed files were kept as they are: a symbolic link"), (
        headline
    )
    assert "Close programs" not in headline and headline.isascii(), headline
    # The step as printed: POSIX rm -r, or PowerShell Remove-Item with '' escaping.
    posix = re.search(r'run "rm -r ([^"]+)"', headline)
    windows = re.search(r"run \"Remove-Item -Recurse -LiteralPath '((?:[^']|'')*)'\"", headline)
    step = (posix or windows) if os.name != "nt" else windows
    assert step is not None, headline
    named = shlex.split(step.group(1))[0] if step is posix else step.group(1).replace("''", "'")
    assert Path(named) == retained[0], headline
    shutil.rmtree(named)
    assert not list((home / ".apm" / "install-snapshots").iterdir())


@pytest.mark.parametrize(
    ("reasons", "linked"),
    [
        (["kept: a parent directory is a symbolic link"], True),
        (["kept: a link on this path now points elsewhere"], True),
        (["kept: a parent directory is a symbolic link", "could not restore: busy"], False),
        (["could not restore: busy"], False),
        ([], False),
    ],
    ids=["link-parent", "link-repointed", "link-and-io", "io", "retained-only"],
)
def test_the_restore_headline_names_a_link_only_when_a_link_kept_a_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], reasons: list[str], linked: bool
) -> None:
    """#7473: the link headline and its kept-journal step need at least one path a
    link kept, and nothing else; any other cause keeps the I/O headline."""
    from apm_cli.core.command_logger import InstallLogger
    from apm_cli.install.deploy_replay_state import report_deploy_restore
    from apm_cli.install.deploy_snapshot import RETAINED_COPIES_REASON

    issues = [(tmp_path / f"f{n}", why) for n, why in enumerate(reasons)]
    retained = tmp_path / "retained-x"
    logger = InstallLogger(verbose=False, dry_run=False, partial=False)
    report_deploy_restore(logger, [*issues, (retained, RETAINED_COPIES_REASON)])

    said = " ".join(capsys.readouterr().out.split())
    assert ("Some deployed files were kept as they are" in said) is linked, said
    assert ("Close programs using them" in said) is not linked, said
    assert said.count(str(retained)) == (3 if linked else 1), said  # step + detail
