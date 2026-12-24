"""APMLifecycle: a kill at the deploy journal's commit leaves no half-applied install (#6383).

PROMISE: P-LAW-transaction.failed_command_preserves_state -- after ``apm
install`` is killed at a journal phase, the project equals its state before
the command or the state the command converges to, and one rerun converges.
The deploy journal used to name the lockfile it was about to commit before
that lockfile reached disk, so a kill around ``DeployJournal.mark_commit``
(or before the rollback of a failure there) left every deployed file with no
``apm.lock.yaml``. The journal now names, durably, the exact lockfile bytes
just before they are written and marks the commit after; replay settles a
journal killed in between only when the lockfile on disk holds those bytes. A
failed mark puts back the files, the lockfile (byte for byte) and apm.yml,
keeping the journal until all are back.

The kills are deterministic: ``tests/integration/_deploy_kill/sitecustomize.py``
exits right before or after the first call of one journal phase
(``APM_TEST_KILL_PHASE``) and can fail a phase (``APM_TEST_RAISE_PHASE``).
``APM_TEST_MARK_BEFORE_LOCK`` restores the old order: the negative control.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

from apm_cli.utils.content_hash import compute_file_hash
from tests.integration._fault_injection_kit import FaultWorld, build_world, evidence
from tests.integration.test_lockfile_commit_point_lifecycle import _held_at_commit
from tests.lifecycle import driver
from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.skill_selection_world import SkillSelectionWorld

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
    pytest.mark.skipif(os.name == "nt", reason="POSIX process kill"),
]

_KILL_HOOK = Path(__file__).with_name("_deploy_kill")
_KILLED_EXIT = 137
_DEPLOY = "apm_cli.install.deploy_snapshot:DeployJournal"
_MANIFEST = "apm_cli.install.manifest_journal:ManifestJournal"
# APM bookkeeping, not durable project state (as the #5515 O18 lane rules).
_NOISE = frozenset({"apm_modules", ".git", ".apm-local"})


def _world(root: Path, apm_binary_path: Path) -> FaultWorld:
    return build_world(
        root,
        apm_binary_path,
        packages=("alpha",),
        targets=("claude", "copilot"),
        skills=2,
        installed=False,
    )


def _state(world: FaultWorld) -> dict[str, object]:
    """Durable project state; the lockfile parsed, with this world's root erased."""
    return _tree(world.project, str(world.isolated.root))


def _tree(project: Path, root: str) -> dict[str, object]:
    files: dict[str, object] = {}
    for path in sorted(project.rglob("*")):
        rel = path.relative_to(project)
        if _NOISE.intersection(rel.parts) or not path.is_file() or path.is_symlink():
            continue
        raw = path.read_bytes().replace(root.encode(), b"<ROOT>")
        key = rel.as_posix()
        files[key] = yaml.safe_load(raw) if key == "apm.lock.yaml" else raw
    return files


def _install_faulted(world: FaultWorld, *args: str, **faults: str) -> subprocess.CompletedProcess:
    """Run ``apm install [args]`` on the engine with the fault seam on."""
    env = {**world.env, **faults}
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(_KILL_HOOK), env.get("PYTHONPATH", "")) if part
    )
    command = (*driver.driver_command("engine"), "install", "--no-policy", *args)
    return subprocess.run(
        command, cwd=world.project, env=env, capture_output=True, text=True, timeout=300
    )


def _install_killed(world: FaultWorld, *args: str, **faults: str) -> None:
    """Run ``apm install [args]`` with the kill seam; it must be killed."""
    result = _install_faulted(world, *args, **faults)
    assert result.returncode == _KILLED_EXIT, (result.args, result.stdout, result.stderr)


@dataclass
class _Cell:
    """One kill: the project before, after the kill, after one rerun, and converged."""

    before: dict[str, object]
    after: dict[str, object]
    rerun: CommandResult
    rerun_state: dict[str, object]
    converged: dict[str, object]
    lockfile_after_kill: bool
    journal_after_kill: bool


def _cell(tmp_path: Path, apm_binary_path: Path, **faults: str) -> _Cell:
    """Kill a first install with *faults*, then rerun it once; and an uninterrupted control."""
    control = _world(tmp_path / "control", apm_binary_path)
    finished = control.install()
    assert finished.returncode == 0, evidence(finished)
    world = _world(tmp_path / "killed", apm_binary_path)
    before = _state(world)
    _install_killed(world, **faults)
    after = _state(world)
    locked = (world.project / "apm.lock.yaml").is_file()
    journaled = bool(_stores(world))
    rerun = world.install()
    return _Cell(before, after, rerun, _state(world), _state(control), locked, journaled)


@pytest.mark.parametrize("side", ["before", "after"])
def test_a_kill_at_the_deploy_commit_mark_leaves_the_converged_install(
    tmp_path: Path, apm_binary_path: Path, side: str
) -> None:
    cell = _cell(tmp_path, apm_binary_path, APM_TEST_KILL_PHASE=f"{_DEPLOY}.mark_commit:{side}")
    assert cell.lockfile_after_kill, "the lockfile must reach disk before the mark"
    assert cell.after == cell.converged
    assert cell.rerun.returncode == 0, evidence(cell.rerun)
    assert cell.rerun_state == cell.converged


def test_a_kill_before_the_rollback_of_a_failed_commit_leaves_the_converged_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    cell = _cell(
        tmp_path,
        apm_binary_path,
        APM_TEST_RAISE_PHASE=f"{_DEPLOY}.mark_commit",
        APM_TEST_KILL_PHASE=f"{_DEPLOY}.restore:before",
    )
    assert cell.lockfile_after_kill
    assert cell.after == cell.converged
    assert cell.rerun.returncode == 0, evidence(cell.rerun)
    assert cell.rerun_state == cell.converged


def test_a_failed_commit_mark_rolls_back_the_deploy_and_the_lockfile(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A failure once the lockfile is on disk: the files, then the lockfile, go back."""
    world = _world(tmp_path / "w", apm_binary_path)
    before = _state(world)
    failed = _install_faulted(world, APM_TEST_RAISE_PHASE=f"{_DEPLOY}.mark_commit")
    assert failed.returncode == 1, (failed.stdout, failed.stderr)
    assert "Some deployed files could not be restored" not in failed.stdout + failed.stderr
    assert not (world.project / "apm.lock.yaml").exists()
    assert _state(world) == before


def test_naming_the_lockfile_before_it_is_on_disk_breaks_the_law(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Negative control: the pre-#6383 order leaves deployed files with no lockfile."""
    cell = _cell(
        tmp_path,
        apm_binary_path,
        APM_TEST_MARK_BEFORE_LOCK="1",
        APM_TEST_KILL_PHASE=f"{_DEPLOY}.mark_commit:before",
    )
    assert not cell.lockfile_after_kill
    assert cell.after not in (cell.before, cell.converged)
    assert cell.rerun.returncode == 0, evidence(cell.rerun)  # replay still converges
    assert cell.rerun_state == cell.converged


# Commands that read the project without replaying an interrupted install.
_READERS = (("compile",), ("install", "--dry-run", "--no-policy"))


def _bootstrap_world(root: Path, apm_binary_path: Path) -> tuple[FaultWorld, str]:
    """A project with no apm.yml yet: ``apm install <package>`` creates it."""
    world = build_world(root, apm_binary_path, installed=False)
    (world.project / "apm.yml").unlink()
    return world, world.write_package("delta")


_TARGET = ("--target", "claude")  # the world has claude and copilot signals: pick one


@pytest.mark.parametrize("window", ["publish:after", "seal:before", "seal:after"])
def test_a_killed_bootstrap_add_stops_every_reader_until_one_rerun(
    tmp_path: Path, apm_binary_path: Path, window: str
) -> None:
    """A bootstrap writes apm.yml before resolve and deploy: that window is not atomic.

    Every command that reads the project without replaying the record stops,
    changes nothing and names the exact ``apm install <package>``. An install
    entry replays it (#5454): apm.yml goes away again and the same retry is
    named. That replay entry then exits 1 with "No apm.yml found", exactly as a
    bare ``apm install`` does in the project before the add (it has no apm.yml).
    The named retry converges to what an uninterrupted add leaves.
    """
    control, delta = _bootstrap_world(tmp_path / "control", apm_binary_path)
    added = control.install(*_TARGET, delta)
    assert added.returncode == 0, evidence(added)
    converged = _state(control)

    world, _ = _bootstrap_world(tmp_path / "killed", apm_binary_path)
    before = _state(world)
    _install_killed(world, *_TARGET, delta, APM_TEST_KILL_PHASE=f"{_MANIFEST}.{window}")
    half = _state(world)
    retry = f"Run 'apm install --target claude {delta}'"  # a bootstrap repeats its target
    assert "apm.yml" in half, "the kill came before the bootstrap wrote apm.yml"

    for reader in _READERS:
        stopped = world.apm(*reader)
        output = " ".join(f"{stopped.stdout} {stopped.stderr}".split())
        assert stopped.returncode == 1, evidence(stopped)
        assert retry in output, evidence(stopped)
        assert _state(world) == half, f"{reader} changed the half-applied project"

    restored = world.install()
    output = " ".join(f"{restored.stdout} {restored.stderr}".split())
    assert restored.returncode == 1, evidence(restored)  # the pre-state has no apm.yml
    assert "No apm.yml found" in restored.stderr, evidence(restored)
    assert retry in output, evidence(restored)
    assert _state(world) == before

    rerun = world.install(*_TARGET, delta)
    assert rerun.returncode == 0, evidence(rerun)
    assert _state(world) == converged
    world.assert_converges()


@pytest.mark.parametrize("window", ["publish:after", "seal:before", "seal:after"])
def test_a_kill_before_an_add_commits_leaves_apm_yml_as_it_was(
    tmp_path: Path, apm_binary_path: Path, window: str
) -> None:
    """The strict law for an add: apm.yml reaches disk only with the lockfile."""
    control = build_world(tmp_path / "control", apm_binary_path)
    delta = control.write_package("delta")
    added = control.install(delta)
    assert added.returncode == 0, evidence(added)
    converged = _state(control)

    world = build_world(tmp_path / "killed", apm_binary_path)
    world.write_package("delta")
    before = _state(world)
    _install_killed(world, delta, APM_TEST_KILL_PHASE=f"{_MANIFEST}.{window}")
    assert _state(world) in (before, converged)
    rerun = world.install(delta)
    assert rerun.returncode == 0, evidence(rerun)
    assert _state(world) == converged


# Every non-replaying reader of project state (QL R-O18-1), with any argument it takes.
_ALL_READERS = (
    ("audit", "--ci", "--no-policy"),
    ("audit",),
    ("compile",),
    ("list",),
    ("deps", "list"),
    ("outdated",),
    ("pack",),
    ("view", "alpha"),
    ("run", "start"),
    ("lock",),
    ("prune",),
    # uninstall replays the record like install and update (G8 D, #6998); its dry run reads.
    ("uninstall", "--dry-run", "./packages/alpha"),
    ("install", "--dry-run", "--no-policy"),
    ("approve", "alpha"),
    ("deny", "alpha"),
    ("preview", "alpha"),
)
_FAILED_LOCK_WRITE = "apm_cli.deps.lockfile_write_authority:_commit"
_INTERRUPTED = "An interrupted install"


@pytest.mark.parametrize("rerun", [("install", "--no-policy"), ("update", "--yes")])
def test_a_kill_before_the_rollback_of_a_failed_lock_write_is_detected_then_replayed(
    tmp_path: Path, apm_binary_path: Path, rerun: tuple[str, ...]
) -> None:
    """Not atomic (#6403): the lockfile write failed, every file is deployed, rollback not begun.

    Every non-replaying reader stops (exit 1, tree unchanged, names ``apm
    install``); one install or update entry replays the journal, rolls the
    deploy back and converges to the uninterrupted install.
    """
    control = _world(tmp_path / "control", apm_binary_path)
    finished = control.install()
    assert finished.returncode == 0, evidence(finished)
    converged = _state(control)

    world = _world(tmp_path / "killed", apm_binary_path)
    before = _state(world)
    _install_killed(
        world,
        APM_TEST_FAIL_PHASE=_FAILED_LOCK_WRITE,
        APM_TEST_KILL_PHASE=f"{_DEPLOY}.restore:before",
    )
    half = _state(world)
    assert half not in (before, converged), "the kill did not leave the half-applied window"

    for reader in _ALL_READERS:
        stopped = world.apm(*reader)
        output = " ".join(f"{stopped.stdout} {stopped.stderr}".split())
        assert stopped.returncode == 1, evidence(stopped)
        assert _INTERRUPTED in output and "Run 'apm install'" in output, evidence(stopped)
        if reader[0] == "audit":  # a reporter: its own report, plus exactly one advice line
            assert output.count(f"[i] {_INTERRUPTED}") == 1, evidence(stopped)
        assert _state(world) == half, f"{reader} changed the half-applied project"

    # The gate reads exactly the workspace the command reads (QL C): --root, else -g,
    # else the current directory. No ancestor walk: a clean --root inside the broken
    # project, or a subdirectory of it, does not stop; --root naming it does.
    nested = world.project / "docs" / "notes"
    nested.mkdir(parents=True)
    below = world.runner.run(("install", "--dry-run", "--no-policy"), cwd=nested, env=world.env)
    assert _INTERRUPTED not in below.stdout + below.stderr, evidence(below)
    inside = world.runner.run(
        ("install", "--dry-run", "--no-policy", "--root", str(nested)),
        cwd=world.project,
        env=world.env,
    )
    assert _INTERRUPTED not in inside.stdout + inside.stderr, evidence(inside)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    rooted = world.runner.run(
        ("install", "--dry-run", "--no-policy", "--root", str(world.project)),
        cwd=elsewhere,
        env=world.env,
    )
    assert rooted.returncode == 1 and _INTERRUPTED in rooted.stdout + rooted.stderr, evidence(
        rooted
    )
    assert _state(world) == half
    shutil.rmtree(world.project / "docs")

    replayed = world.apm(*rerun)
    output = " ".join(f"{replayed.stdout} {replayed.stderr}".split())
    assert replayed.returncode == 0, evidence(replayed)
    assert "left by an interrupted install" in output, evidence(replayed)
    assert _state(world) == converged


def test_an_uninstall_after_the_kill_replays_then_uninstalls_and_converges(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A non-dry uninstall is a mutating entry (G8 D, #6998; QL ruling): right after the
    same kill it replays the record (rolling the failed install back), then removes the
    package, and ends exactly where an uninterrupted uninstall of the same project ends."""
    control = _world(tmp_path / "control", apm_binary_path)
    removed = control.apm("uninstall", "./packages/alpha")
    assert removed.returncode == 0, evidence(removed)
    converged = _state(control)

    world = _world(tmp_path / "killed", apm_binary_path)
    _install_killed(
        world,
        APM_TEST_FAIL_PHASE=_FAILED_LOCK_WRITE,
        APM_TEST_KILL_PHASE=f"{_DEPLOY}.restore:before",
    )
    assert _state(world) != converged, "the kill did not leave the half-applied window"

    uninstalled = world.apm("uninstall", "./packages/alpha")

    output = " ".join(f"{uninstalled.stdout} {uninstalled.stderr}".split())
    assert uninstalled.returncode == 0, evidence(uninstalled)
    assert "left by an interrupted install" in output, evidence(uninstalled)
    assert "Uninstall complete" in output, evidence(uninstalled)
    assert _state(world) == converged


def test_readers_stay_quiet_after_a_successful_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Negative control: a committed install leaves no journal, so no reader stops."""
    world = _world(tmp_path / "w", apm_binary_path)
    assert world.install().returncode == 0
    for reader in (("audit", "--ci", "--no-policy"), ("list",), ("compile",)):
        result = world.apm(*reader)
        assert result.returncode == 0, evidence(result)
        assert _INTERRUPTED not in result.stdout + result.stderr, evidence(result)


def test_a_journal_whose_lockfile_reached_disk_is_reported_until_install_settles_it(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6649 G2, rule (e) named by QL; it was ``..._is_not_an_unfinished_install`` (readers
    went on). Killed after the lockfile write, before its mark: a dead owner's journal stops
    or is reported by every reader whatever its marks. Audit reports it and fails, as a dead
    record does (#6398), changing nothing; one ``apm install`` settles it with no file
    change, and readers go on."""
    world = _world(tmp_path / "w", apm_binary_path)
    _install_killed(world, APM_TEST_KILL_PHASE=f"{_DEPLOY}.mark_commit:before")
    assert _stores(world)
    half = _state(world)
    audit = world.apm("audit", "--ci", "--no-policy")
    reported = " ".join((audit.stdout + audit.stderr).split())
    assert audit.returncode == 1, evidence(audit)
    assert _INTERRUPTED in reported and "nothing was lost" in reported, evidence(audit)
    assert "'apm install'" in reported, evidence(audit)
    assert _state(world) == half, "audit changed the project"

    settled = world.install()
    assert settled.returncode == 0, evidence(settled)
    assert _state(world) == half, "the one install changed bytes"
    assert _stores(world) == []
    again = world.apm("audit", "--ci", "--no-policy")
    assert again.returncode == 0, evidence(again)
    assert _INTERRUPTED not in again.stdout + again.stderr, evidence(again)
    world.assert_converges()


def test_a_successful_install_leaves_no_journal_so_readers_go_on(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6649 G2 (QL red-team): readers stop on any journal left, so a clean exit must
    leave none: no deploy store, no install record, no marker."""
    world = _world(tmp_path / "w", apm_binary_path)
    installed = world.install()
    assert installed.returncode == 0, evidence(installed)
    assert _stores(world) == []
    assert _records(world) == {}
    assert not (world.project / "apm_modules" / ".apm-install-unfinished").exists()
    listed = world.apm("list")
    assert listed.returncode == 0, evidence(listed)
    assert _INTERRUPTED not in listed.stdout + listed.stderr, evidence(listed)


def test_a_journal_whose_header_cannot_be_read_stops_readers_as_replay_would(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """QL D: the gate uses replay's own store filter. A header replay cannot read names
    no identity, so replay would take the store; readers stop on it, and one install
    entry handles it."""
    world = _world(tmp_path / "w", apm_binary_path)
    _install_killed(world, APM_TEST_KILL_PHASE=f"{_DEPLOY}.mark_commit:before")
    (store,) = _stores(world)
    journal = store / "journal.jsonl"
    journal.write_bytes(b"{not json\n" + journal.read_bytes().split(b"\n", 1)[1])
    half = _state(world)

    listed = world.apm("list")
    assert listed.returncode == 1, evidence(listed)
    assert _INTERRUPTED in listed.stdout + listed.stderr, evidence(listed)
    assert _state(world) == half, "list changed the project"
    assert journal.is_file(), "a reader touched the journal"


def test_audit_ci_reports_an_add_killed_before_its_commit_until_install_replays_it(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The overlay keeps apm.yml off disk until the lockfile commits: an add killed at
    ``publish:after`` leaves apm.yml as it was. Rule (e), #6649 G2 (QL): its install
    record is a dead owner's journal, so audit reports it and fails, as a dead record does
    (#6398), leaving it byte for byte; one ``apm install`` then replays it with no file
    change.
    """
    world = build_world(tmp_path / "killed", apm_binary_path)
    delta = world.write_package("delta")
    before = _state(world)
    _install_killed(world, delta, APM_TEST_KILL_PHASE=f"{_MANIFEST}.publish:after")
    assert _state(world) == before
    journal = _records(world)
    assert journal, "the killed add left no install record"
    audit = world.apm("audit", "--ci", "--no-policy")
    reported = " ".join((audit.stdout + audit.stderr).split())
    assert audit.returncode == 1, evidence(audit)
    assert _INTERRUPTED in reported and "nothing was lost" in reported, evidence(audit)
    assert _state(world) == before, "audit changed the project"
    assert _records(world) == journal, "audit wrote to the install record"

    settled = world.install()
    assert settled.returncode == 0, evidence(settled)
    assert _state(world) == before, "the one install changed bytes"
    assert _records(world) == {}
    again = world.apm("audit", "--ci", "--no-policy")
    assert again.returncode == 0, evidence(again)
    assert _INTERRUPTED not in again.stdout + again.stderr, evidence(again)


@pytest.mark.parametrize(
    ("reader", "stops"),
    [
        (("deps", "list", "-g"), True),
        (("deps", "list", "--all"), True),
        (("deps", "list"), False),
        (("list",), True),
        (("update", "-gy", "--dry-run"), True),
        (("deps", "list", "-gf", "json"), True),
        (("approve", "-g", "delta"), True),
        (("deny", "-g", "delta"), True),
        (("lock", "-g"), True),
        (("lifecycle", "validate"), True),
    ],
    ids=[
        "user-scope",
        "deps-list-all",
        "project-only",
        "other-verb",
        "clustered",
        "clustered-f",
        "approve-g",
        "deny-g",
        "lock-g",
        "lifecycle-validate",
    ],
)
def test_a_killed_user_scope_add_stops_only_readers_of_the_user_workspace(
    tmp_path: Path, apm_binary_path: Path, reader: tuple[str, ...], stops: bool
) -> None:
    """QL C: a ``-g`` bootstrap killed after it wrote ~/.apm/apm.yml stops ``-g`` readers
    (clustered short flags too), ``deps list --all`` and bare ``list``, which reads both
    scopes outside CI; a project reader of a clean project reads as always."""
    world = build_world(tmp_path / "w", apm_binary_path)
    package = str(world.project / world.write_package("delta"))
    _install_killed(
        world,
        "-g",
        "--target",
        "claude",
        package,
        APM_TEST_KILL_PHASE=f"{_MANIFEST}.publish:after",
    )
    assert _records(world), "the user-scope kill left no install record"
    half = _state(world)
    result = world.runner.run(reader, cwd=world.project, env=_outside_ci(world.env))
    output = " ".join(f"{result.stdout} {result.stderr}".split())
    assert ("An interrupted" in output) is stops, evidence(result)
    if stops:
        assert result.returncode == 1, evidence(result)
    assert _state(world) == half, f"{reader} changed the project"


def _outside_ci(env: dict[str, str]) -> dict[str, str]:
    """*env* without the CI flag and provider markers: readers read as on a workstation."""
    from apm_cli.lens.ci_scope import _CI_PROVIDER_MARKERS

    return {k: v for k, v in env.items() if k != "CI" and k not in _CI_PROVIDER_MARKERS}


def test_bare_list_in_ci_reads_only_the_project_past_an_unfinished_user_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """In CI ``list`` reads the project only (``list_cmd._scopes``), so a killed ``-g``
    add does not stop it there; outside CI it does (the user-scope cell)."""
    world = build_world(tmp_path / "w", apm_binary_path)
    package = str(world.project / world.write_package("delta"))
    _install_killed(
        world, "-g", "--target", "claude", package, APM_TEST_KILL_PHASE=f"{_MANIFEST}.publish:after"
    )
    assert _records(world), "the user-scope kill left no install record"
    half = _state(world)

    result = world.runner.run(("list",), cwd=world.project, env={**world.env, "CI": "true"})

    assert "An interrupted" not in result.stdout + result.stderr, evidence(result)
    assert _state(world) == half, "list changed the project"


def _killed_bootstrap(root: Path, apm_binary_path: Path) -> tuple[FaultWorld, str]:
    """A bootstrap ``apm install --target claude <pkg>`` killed after it wrote apm.yml.

    Nothing is locked, so every audit check passes: the record is the only problem.
    """
    world = build_world(root, apm_binary_path, installed=False)
    (world.project / "apm.yml").unlink()
    delta = world.write_package("delta")
    _install_killed(
        world, "--target", "claude", delta, APM_TEST_KILL_PHASE=f"{_MANIFEST}.publish:after"
    )
    assert "apm.yml" in _state(world) and _records(world), "no half-applied bootstrap"
    return world, f"Run 'apm install --target claude {delta}'"


@pytest.mark.parametrize(
    "audit", [("audit", "--ci", "--no-policy"), ("audit",)], ids=["ci", "bare"]
)
def test_audit_fails_when_an_unfinished_bootstrap_is_the_only_problem(
    tmp_path: Path, apm_binary_path: Path, audit: tuple[str, ...]
) -> None:
    """INT ruling on #6398: a dead record alone fails ``audit`` and ``audit --ci``.

    audit exits 1, names the retry once and writes nothing.
    """
    world, retry = _killed_bootstrap(tmp_path / "killed", apm_binary_path)
    half, journal = _state(world), _records(world)

    result = world.apm(*audit)
    reported = " ".join(f"{result.stdout} {result.stderr}".split())
    assert "failed" not in reported, evidence(result)
    assert result.returncode == 1, evidence(result)
    assert reported.count("[i] An interrupted") == 1, evidence(result)
    assert reported.count(retry) == 1, evidence(result)
    assert _state(world) == half, "audit changed the half-applied project"
    assert _records(world) == journal, "audit wrote to the install record"


def test_audit_strip_refuses_a_half_applied_project_and_writes_nothing(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """``audit --strip`` rewrites files: on an unfinished install it stops instead."""
    world, retry = _killed_bootstrap(tmp_path / "killed", apm_binary_path)
    notes = world.project / "notes.md"
    notes.write_bytes("hidden\u200bmark\n".encode())
    half, journal = _state(world), _records(world)

    result = world.apm("audit", "--strip", "--file", str(notes))
    output = " ".join(f"{result.stdout} {result.stderr}".split())
    assert result.returncode == 1, evidence(result)
    assert retry in output, evidence(result)
    assert _state(world) == half, "audit --strip wrote to the half-applied project"
    assert _records(world) == journal, "audit --strip wrote to the install record"


def test_another_operation_holding_the_shared_locks_never_makes_a_dead_record_live(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Liveness is this record's owner, not the lifecycle locks every APM home shares.

    A killed install's reader stops with the advice even while another operation
    (any project) holds the lifecycle locks.
    """
    world, retry = _killed_bootstrap(tmp_path / "killed", apm_binary_path)
    half = _state(world)
    holder = subprocess.Popen(
        (
            sys.executable,  # holds a lock; runs no apm command
            "-c",
            "import sys\n"
            "from apm_cli.install.locking import acquire_lifecycle_lock\n"
            "held = acquire_lifecycle_lock()\n"
            "print('held', flush=True)\n"
            "sys.stdin.read()\n",
        ),
        cwd=tmp_path,
        env=world.env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None and holder.stdout.readline().strip() == "held"
        stopped = world.apm("compile")
    finally:
        holder.communicate(input="", timeout=60)
    output = " ".join(f"{stopped.stdout} {stopped.stderr}".split())
    assert stopped.returncode == 1, evidence(stopped)
    assert retry in output, evidence(stopped)
    assert _state(world) == half, "compile changed the half-applied project"


def test_a_lockfile_rewritten_in_place_after_a_kill_is_never_trusted(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Between the kill and recovery, the lockfile is rewritten in place keeping size,
    mtime and inode. Recovery must not put the pre-install bytes back: it stops and
    names the next step (QL R-O18 hardening, #6383)."""
    world = _world(tmp_path / "w", apm_binary_path)
    assert world.install().returncode == 0
    skill = "alpha-skill-0/SKILL.md"
    source = world.project / "packages" / "alpha" / ".apm" / "skills" / skill
    source.write_text(source.read_text(encoding="ascii") + "updated body\n", encoding="ascii")
    _install_killed(
        world,
        APM_TEST_FAIL_PHASE="apm_cli.deps.lockfile_write_authority:_commit",
        APM_TEST_KILL_PHASE=f"{_DEPLOY}.restore:before",
    )
    deployed = world.project / ".claude" / "skills" / skill
    written = deployed.read_bytes()
    assert b"updated body" in written, "the kill came before the new bytes were deployed"

    lock = world.project / "apm.lock.yaml"
    held = os.stat(lock)
    text = lock.read_text(encoding="utf-8")
    at = text.index("sha256:") + len("sha256:")
    flipped = text[:at] + ("0" if text[at] != "0" else "1") + text[at + 1 :]
    with open(lock, "r+", encoding="utf-8", newline="") as handle:  # in place: same inode
        handle.write(flipped)
    os.utime(lock, ns=(held.st_atime_ns, held.st_mtime_ns))
    rewritten = os.stat(lock)
    assert (rewritten.st_ino, rewritten.st_size, rewritten.st_mtime_ns) == (
        held.st_ino,
        held.st_size,
        held.st_mtime_ns,
    )

    recovery = world.install()
    output = " ".join(f"{recovery.stdout} {recovery.stderr}".split())
    assert recovery.returncode == 1, evidence(recovery)
    assert "run the command again" in output, evidence(recovery)
    assert deployed.read_bytes() == written, "recovery put the pre-install bytes back"
    assert lock.read_text(encoding="utf-8") == flipped

    # The user's decision: run the printed step, then the command again (I-hints).
    step = re.search(r'run "(rm -r [^"]+)"', output)
    assert step is not None, evidence(recovery)
    removed = subprocess.run(step.group(1), shell=True, capture_output=True, text=True)
    assert removed.returncode == 0, removed.stderr
    again = world.install()
    assert again.returncode == 0, evidence(again)
    assert deployed.read_bytes() == written  # the package's new bytes stay deployed
    assert lock.read_text(encoding="utf-8") != flipped, "the lockfile still holds the rewrite"
    hashes = {
        path: digest
        for dep in yaml.safe_load(lock.read_text(encoding="utf-8"))["dependencies"]
        for path, digest in (dep.get("deployed_file_hashes") or {}).items()
    }
    assert hashes[f".claude/skills/{skill}"] == compute_file_hash(deployed)  # vouches the bytes
    world.assert_converges()  # a further install changes no bytes; audit --ci agrees


# -- Review folds (#6398): exact commit evidence, ordered settles, durable abort --


def _stores(world: FaultWorld, prefix: str = "deploy-") -> list[Path]:
    """The deploy journal stores APM home holds for this world."""
    snapshots = world.isolated.config_root / "install-snapshots"
    return sorted(snapshots.glob(f"{prefix}*")) if snapshots.is_dir() else []


def _records(world: FaultWorld) -> dict[str, bytes]:
    """The install-record files APM home holds for this world, by name."""
    return {path.name: path.read_bytes() for path in _stores(world, "manifest-")}


def _drop_dependencies(world: FaultWorld) -> None:
    manifest = world.project / "apm.yml"
    head = manifest.read_text(encoding="ascii").split("dependencies:")[0]
    manifest.write_text(head + "dependencies:\n  apm: []\n", encoding="ascii")


def _change_skills(world: FaultWorld, *indexes: int) -> None:
    for index in indexes:
        source = world.project / "packages/alpha/.apm/skills" / f"alpha-skill-{index}/SKILL.md"
        source.write_text(source.read_text(encoding="ascii") + "updated body\n", encoding="ascii")


def _kept_and_named(result: CommandResult) -> None:
    output = " ".join(f"{result.stdout} {result.stderr}".split())
    assert result.returncode == 1, evidence(result)
    assert "run the command again" in output, evidence(result)


def test_a_kill_after_the_commit_intent_before_the_lockfile_write_rolls_back(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The intent names the lockfile about to be written; the write never happened."""
    cell = _cell(tmp_path, apm_binary_path, APM_TEST_KILL_PHASE=f"{_DEPLOY}._note_intent:after")
    assert not cell.lockfile_after_kill, "the kill came before the lockfile write"
    assert cell.rerun.returncode == 0, evidence(cell.rerun)
    assert "Restored" in cell.rerun.stdout + cell.rerun.stderr, evidence(cell.rerun)
    assert cell.rerun_state == cell.converged


def test_a_kill_before_the_mark_of_a_removal_only_install_settles(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Removing the last dependency deletes files and rewrites the lockfile without them."""
    control = _world(tmp_path / "control", apm_binary_path)
    assert control.install().returncode == 0
    _drop_dependencies(control)
    assert control.install().returncode == 0
    converged = _state(control)

    world = _world(tmp_path / "killed", apm_binary_path)
    assert world.install().returncode == 0
    _drop_dependencies(world)
    _install_killed(world, APM_TEST_KILL_PHASE=f"{_DEPLOY}.mark_commit:before")
    assert _state(world) == converged
    rerun = world.install()
    assert rerun.returncode == 0, evidence(rerun)
    assert _state(world) == converged, "the one rerun changed bytes"
    assert _stores(world) == []
    audit = world.apm("audit", "--ci", "--no-policy")
    assert audit.returncode == 0, evidence(audit)


def test_a_changed_lockfile_claiming_part_of_a_journal_keeps_the_copies(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """One journaled file is claimed with its bytes; another journaled file is not."""
    world = _world(tmp_path / "w", apm_binary_path)
    assert world.install().returncode == 0
    _change_skills(world, 0, 1)
    _install_killed(
        world,
        APM_TEST_FAIL_PHASE="apm_cli.deps.lockfile_write_authority:_commit",
        APM_TEST_KILL_PHASE=f"{_DEPLOY}.restore:before",
    )
    lock = world.project / "apm.lock.yaml"
    data = yaml.safe_load(lock.read_text(encoding="utf-8"))
    for dep in data["dependencies"]:  # the bytes now deployed, claimed but for skill 1
        dep["deployed_files"] = [p for p in dep["deployed_files"] if "alpha-skill-1" not in p]
        dep["deployed_file_hashes"] = {
            path: compute_file_hash(world.project / path)
            for path in dep["deployed_file_hashes"]
            if "alpha-skill-1" not in path
        }
    data["deployments"] = [
        row for row in data["deployments"] if "alpha-skill-1" not in row["value"]
    ]
    for row in data["deployments"]:
        if row["content_hash"]:
            row["content_hash"] = compute_file_hash(world.project / row["value"])
    lock.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    deployed = _state(world)
    assert b"updated body" in deployed[".claude/skills/alpha-skill-1/SKILL.md"]

    _kept_and_named(world.install())
    assert _state(world) == deployed, "recovery put pre-install bytes back"
    assert _stores(world, "retained-"), "the pre-install copies were deleted"


def test_a_lockfile_edited_after_a_kill_past_its_write_is_never_trusted(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(tmp_path / "w", apm_binary_path)
    assert world.install().returncode == 0
    _change_skills(world, 0)
    _install_killed(world, APM_TEST_KILL_PHASE=f"{_DEPLOY}.mark_commit:before")
    lock = world.project / "apm.lock.yaml"
    lock.write_text(lock.read_text(encoding="utf-8") + "# edited\n", encoding="utf-8")
    edited = _state(world)

    _kept_and_named(world.install())
    assert _state(world) == edited
    assert _stores(world, "retained-")


def test_a_kill_in_the_rollback_of_a_failed_deploy_mark_still_replays_apm_yml(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Killed after the files went back, before the lockfile and apm.yml did (#6398)."""
    world = build_world(tmp_path / "w", apm_binary_path)
    delta = world.write_package("delta")
    before = _state(world)
    _install_killed(
        world,
        delta,
        APM_TEST_RAISE_PHASE=f"{_DEPLOY}.mark_commit",
        APM_TEST_KILL_PHASE=f"{_DEPLOY}.restore:after",
    )
    assert _stores(world, "manifest-"), "the manifest record must outlive the deploy mark"
    replayed = world.install()
    output = " ".join(f"{replayed.stdout} {replayed.stderr}".split())
    assert replayed.returncode == 0, evidence(replayed)
    assert f"Run 'apm install {delta}'" in output, evidence(replayed)
    assert _state(world) == before
    assert world.install(delta).returncode == 0
    world.assert_converges()


def test_a_kill_after_the_rollback_of_a_failed_commit_converges_on_one_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The files are back, the new lockfile is not yet: the journal still names that."""
    cell = _cell(
        tmp_path,
        apm_binary_path,
        APM_TEST_RAISE_PHASE=f"{_DEPLOY}.mark_commit",
        APM_TEST_KILL_PHASE=f"{_DEPLOY}.restore:after",
    )
    assert cell.lockfile_after_kill
    assert cell.journal_after_kill, "nothing left records that the install never finished"
    assert cell.rerun.returncode == 0, evidence(cell.rerun)
    assert cell.rerun_state == cell.converged


@pytest.mark.parametrize("newline", [b"\r\n", b"\r"], ids=["crlf", "cr"])
def test_a_failed_commit_mark_puts_the_lockfile_back_byte_for_byte(
    tmp_path: Path, apm_binary_path: Path, newline: bytes
) -> None:
    world = _world(tmp_path / "w", apm_binary_path)
    assert world.install().returncode == 0
    lock = world.project / "apm.lock.yaml"
    prior = lock.read_bytes().replace(b"\n", newline)
    lock.write_bytes(prior)
    _change_skills(world, 0)
    failed = _install_faulted(world, APM_TEST_RAISE_PHASE=f"{_DEPLOY}.mark_commit")
    assert failed.returncode == 1, (failed.stdout, failed.stderr)
    assert lock.read_bytes() == prior


def test_a_failed_deploy_mark_of_a_migrating_update_restores_apm_yml(tmp_path: Path) -> None:
    """``apm update`` rewrites apm.yml (a revision pin) and settles its record at the commit."""
    world = SkillSelectionWorld.create(tmp_path / "w", driver.driver_command("engine"))
    published = world.publish("pkg", skills=["alpha", "beta"])
    old = published.commit
    world.repositories.tag(published.repository, "v1.0.0", old, annotated=True)
    new = world.republish(published, skills=["alpha", "beta"], revision="2")
    world.repositories.tag(published.repository, "v2.0.0", new, annotated=True)
    dependency = {"git": published.slug, "ref": old.sha}
    project = world.project("app", dependencies=[dependency], targets=("claude", "copilot"))
    root = str(world.isolated.root)
    with world.serve() as env:
        world.run(("install",), cwd=project, env=env)
        before = _tree(project, root)
        hook = os.pathsep.join(part for part in (str(_KILL_HOOK), env.get("PYTHONPATH")) if part)
        faulted = {**env, "PYTHONPATH": hook, "APM_TEST_RAISE_PHASE": f"{_DEPLOY}.mark_commit"}
        failed = world.run(("update", "--yes"), cwd=project, env=faulted, expect=None)
        assert failed.returncode == 1, failed.stdout + failed.stderr
        assert _tree(project, root) == before
        rerun = world.run(("update", "--yes"), cwd=project, env=env, expect=None)
        assert rerun.returncode == 0, rerun.stdout + rerun.stderr
        assert _tree(project, root) != before


def test_a_rollback_that_cannot_restore_names_each_path_and_the_kept_copies(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A failed commit mark whose rollback cannot put files back names each path and
    where the pre-install copies are kept, before the command fails (#6383)."""
    world = _world(tmp_path / "w", apm_binary_path)
    failed = _install_faulted(
        world,
        APM_TEST_RAISE_PHASE=f"{_DEPLOY}.mark_commit",
        APM_TEST_FAIL_PHASE=f"{_DEPLOY}._restore_unit",
    )
    output = " ".join(f"{failed.stdout} {failed.stderr}".split())
    assert failed.returncode == 1, (failed.stdout, failed.stderr)
    assert "Some deployed files could not be restored" in output, output
    assert "Deploy restore path" in output and "retained here for recovery" in output, output
    kept = list((world.isolated.config_root / "install-snapshots").glob("retained-*"))
    assert kept, "the pre-install copies were not kept"
    # The report names absolute paths only, never file contents (QL).
    named = re.findall(r"Deploy restore path (\S+?):", failed.stdout + failed.stderr)
    assert named and all(Path(path).is_absolute() for path in named), named
    assert "alpha-skill-0 body" not in output and "alpha-skill-0 reference" not in output, output


def test_a_reader_during_a_running_install_reads_as_it_always_did(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The record of an install still running (held at its commit point) stops no reader."""
    world = build_world(tmp_path / "w", apm_binary_path)
    delta = world.write_package("delta")
    held = _held_at_commit(
        world, apm_binary_path, tmp_path / "held", "install", "--no-policy", delta
    )
    try:
        assert _stores(world, "manifest-"), "the running install keeps a manifest record"
        listed = world.apm("deps", "list")
    finally:
        os.killpg(held.pid, signal.SIGTERM)
        held.communicate(timeout=120)
    output = " ".join(f"{listed.stdout} {listed.stderr}".split())
    assert listed.returncode == 0, evidence(listed)
    assert "interrupted" not in output.lower(), evidence(listed)
    assert "delta" in output, evidence(listed)


# -- QL (a)/(b): a deploy store's owner lock lives inside the store (#6383) --------


def _hold_owner(world: FaultWorld, owner: Path, cwd: Path) -> subprocess.Popen:
    """Another live process holding *owner*'s lock, as a running install would."""
    holder = subprocess.Popen(
        (
            sys.executable,  # holds a lock; runs no apm command
            "-c",
            "import fcntl, os, sys\n"
            f"fd = os.open({str(owner)!r}, os.O_RDWR)\n"
            "fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
            "print('held', flush=True)\n"
            "sys.stdin.read()\n",
        ),
        cwd=cwd,
        env=world.env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert holder.stdout is not None and holder.stdout.readline().strip() == "held"
    return holder


@pytest.mark.parametrize("owner_lock", ["absent", "orphaned", "live"])
def test_a_store_holding_its_owner_lock_is_listed_and_replayed_like_one_without_it(
    tmp_path: Path, apm_binary_path: Path, owner_lock: str
) -> None:
    """QL (a)/(b): the owner lock is ``journal.owner`` inside the store, so APM home lists
    exactly the store and replay takes it whatever the lock's state. Only readers ask
    the lock: an orphaned or absent one stops them, a live one is a running install."""
    control = _world(tmp_path / "control", apm_binary_path)
    assert control.install().returncode == 0
    converged = _state(control)
    world = _world(tmp_path / "killed", apm_binary_path)
    _install_killed(
        world,
        APM_TEST_FAIL_PHASE=_FAILED_LOCK_WRITE,
        APM_TEST_KILL_PHASE=f"{_DEPLOY}.restore:before",
    )
    snapshots = world.isolated.config_root / "install-snapshots"
    (store,) = _stores(world)
    assert sorted(path.name for path in snapshots.glob("deploy-*")) == [store.name]
    assert all(path.is_dir() for path in snapshots.iterdir()), sorted(snapshots.iterdir())
    owner = store / "journal.owner"
    assert owner.is_file(), "the killed install left its owner lock inside its store"
    if owner_lock == "absent":
        owner.unlink()
    half = _state(world)

    holder = _hold_owner(world, owner, tmp_path) if owner_lock == "live" else None
    try:
        read = world.apm("deps", "list")
        assert _state(world) == half, "a reader changed the half-applied project"
        replayed = world.install()
    finally:
        if holder is not None:
            holder.communicate(input="", timeout=60)

    stopped = _INTERRUPTED in read.stdout + read.stderr
    assert stopped is (owner_lock != "live"), evidence(read)
    assert replayed.returncode == 0, evidence(replayed)
    assert "left by an interrupted install" in replayed.stdout + replayed.stderr, evidence(replayed)
    assert _state(world) == converged
    assert list(snapshots.glob("deploy-*")) == [], sorted(snapshots.iterdir())


# -- #6403 staged deploy: strict cells (red until publish lands) and directory controls --


def _dirs(world: FaultWorld) -> set[str]:
    """Every directory in the project outside APM's own bookkeeping."""
    return {
        path.relative_to(world.project).as_posix()
        for path in world.project.rglob("*")
        if path.is_dir()
        and not path.is_symlink()
        and not _NOISE.intersection(path.relative_to(world.project).parts)
    }


def _created_dirs(tmp_path: Path, apm_binary_path: Path) -> list[str]:
    """The directories an uninterrupted install of :func:`_world` creates, shallowest first."""
    control = _world(tmp_path / "control", apm_binary_path)
    before = _dirs(control)
    finished = control.install()
    assert finished.returncode == 0, evidence(finished)
    created = sorted(_dirs(control) - before, key=lambda rel: (rel.count("/"), rel))
    assert created, "the install created no directory to observe"
    return created


def _failed_lock_write(world: FaultWorld) -> None:
    """An install whose lockfile write fails after every file is deployed; it rolls back.

    The injected fault's own message must be in the output: an unrelated earlier error
    also exits non-zero with an unchanged tree and no lockfile, and would prove nothing
    about rollback (#6577 review)."""
    failed = _install_faulted(world, APM_TEST_FAIL_PHASE=_FAILED_LOCK_WRITE)
    assert failed.returncode not in (0, _KILLED_EXIT), (failed.args, failed.stdout, failed.stderr)
    said = failed.stdout + failed.stderr
    assert f"injected failure instead of {_FAILED_LOCK_WRITE}" in said, evidence(failed)


class _PostKillTreeMismatch(Exception):
    """The one known #6403 gap: the tree after the kill differs from the pre-state."""


@pytest.mark.xfail(
    strict=True, raises=_PostKillTreeMismatch, reason="#6403: deploy writes are not staged yet"
)
def test_a_kill_before_the_rollback_of_a_failed_lock_write_leaves_the_pre_state(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Strict (#6403): the lockfile write is publish's first step, so when it fails no
    target was touched, and a kill before the rollback leaves the project as it was.
    Only the post-kill tree mismatch is the expected failure; a missed kill or a lockfile
    that reached disk fails the test outright (#6577 review)."""
    world = _world(tmp_path / "killed", apm_binary_path)
    before, before_dirs = _state(world), _dirs(world)
    _install_killed(
        world,
        APM_TEST_FAIL_PHASE=_FAILED_LOCK_WRITE,
        APM_TEST_KILL_PHASE=f"{_DEPLOY}.restore:before",
    )
    assert not (world.project / "apm.lock.yaml").exists(), "the failed lockfile write landed"
    after = (_state(world), _dirs(world))
    if after != (before, before_dirs):
        raise _PostKillTreeMismatch("the killed rollback left the deploy's files")
    assert after == (before, before_dirs)


def test_a_rolled_back_install_leaves_no_directory_it_created(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Guard (#6403): an in-process rollback removes every directory the install created."""
    world = _world(tmp_path / "failed", apm_binary_path)
    before, before_dirs = _state(world), _dirs(world)
    _failed_lock_write(world)
    assert not (world.project / "apm.lock.yaml").exists(), "the failed lockfile write landed"
    assert (_state(world), _dirs(world)) == (before, before_dirs)


def test_a_rollback_keeps_an_empty_directory_that_existed_before_the_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control (#6403): only directories the install created may go; an empty one the
    project already had stays."""
    kept = _created_dirs(tmp_path, apm_binary_path)[0]
    world = _world(tmp_path / "failed", apm_binary_path)
    (world.project / kept).mkdir(parents=True)
    before = _state(world)
    _failed_lock_write(world)
    assert (world.project / kept).is_dir()
    assert not any((world.project / kept).iterdir())
    assert _state(world) == before


def test_a_rollback_keeps_a_created_directory_the_user_filled_during_the_kill_window(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control (#6403): a directory the install created stays, with what the user put in
    it, when the next install rolls the killed one back and fails its own lockfile write."""
    created = _created_dirs(tmp_path, apm_binary_path)
    world = _world(tmp_path / "killed", apm_binary_path)
    before = _state(world)
    _install_killed(
        world,
        APM_TEST_FAIL_PHASE=_FAILED_LOCK_WRITE,
        APM_TEST_KILL_PHASE=f"{_DEPLOY}.restore:before",
    )
    left = [rel for rel in created if (world.project / rel).is_dir()]
    # Once deploy writes are staged (#6403) this kill window leaves no created folder:
    # the control then moves to the publish-rename-rollback fault point.
    assert left, (
        "no created directory in this kill window; move this control to the publish-rename-rollback fault point"
    )
    filled = left[0]
    note = world.project / filled / "user-notes.md"
    note.write_text("mine\n", encoding="utf-8")
    _failed_lock_write(world)  # replays the killed journal, then rolls its own attempt back
    assert note.read_text(encoding="utf-8") == "mine\n"
    assert _state(world) == {**before, f"{filled}/user-notes.md": b"mine\n"}


# -- QL rulings on the #6467 review: the gate reads where the command reads apm.yml --


def test_compile_with_root_stops_on_the_unfinished_install_of_the_apm_yml_it_reads(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """``--root`` moves where compile deploys, not where it reads apm.yml: an unfinished
    install in the current directory stops it, however clean the root is."""
    world, retry = _killed_bootstrap(tmp_path / "killed", apm_binary_path)
    clean = tmp_path / "elsewhere"
    clean.mkdir()
    half = _state(world)

    result = world.apm("compile", "--root", str(clean))

    output = " ".join(f"{result.stdout} {result.stderr}".split())
    assert result.returncode == 1, evidence(result)
    assert retry in output, evidence(result)
    assert _state(world) == half, "compile changed the half-applied project"
    assert not any(clean.iterdir()), "compile wrote into the root"


@pytest.mark.parametrize("reader", [("lock",), ("update", "--dry-run")], ids=["lock", "update"])
def test_a_reader_that_finds_the_project_above_stops_on_its_unfinished_install(
    tmp_path: Path, apm_binary_path: Path, reader: tuple[str, ...]
) -> None:
    """``lock`` and ``update`` find the project in the closest ancestor holding apm.yml:
    from a subdirectory, that project's unfinished install stops them. The printed step
    names the folder the interrupted install ran in (#6649 review, unfinished_install.py
    :167; red at 77a4d239: run from the subdirectory it read another apm.yml), and doing
    exactly what it says settles the record, so the reader then reads."""
    world, retry = _killed_bootstrap(tmp_path / "killed", apm_binary_path)
    nested = world.project / "docs"
    nested.mkdir()
    half = _state(world)

    result = world.runner.run(reader, cwd=nested, env=world.env)

    output = " ".join(f"{result.stdout} {result.stderr}".split())
    assert result.returncode == 1, evidence(result)
    step = re.search(r"Change to (\S+?), then run '(apm [^']*)'", output)
    assert step is not None, evidence(result)
    assert Path(step[1]) == world.project.resolve(), evidence(result)
    assert retry.removeprefix("Run '") in step[2] + "'", evidence(result)
    assert _state(world) == half, f"{reader} changed the half-applied project"

    remedied = world.runner.run(tuple(shlex.split(step[2])[1:]), cwd=Path(step[1]), env=world.env)

    assert remedied.returncode == 0, evidence(remedied)
    assert _records(world) == {}, evidence(remedied)
    again = world.runner.run(reader, cwd=nested, env=world.env)
    assert "An interrupted" not in again.stdout + again.stderr, evidence(again)


def test_deps_list_all_with_g_stops_on_an_unfinished_project_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """``deps list --all`` reads both scopes even with ``-g``: an unfinished project
    install stops it."""
    world, retry = _killed_bootstrap(tmp_path / "killed", apm_binary_path)
    half = _state(world)

    result = world.apm("deps", "list", "--all", "-g")

    output = " ".join(f"{result.stdout} {result.stderr}".split())
    assert result.returncode == 1, evidence(result)
    assert retry in output, evidence(result)
    assert _state(world) == half, "deps list changed the half-applied project"


@pytest.mark.parametrize("verb", ["approve", "deny"])
def test_a_user_trust_decision_outside_a_project_stops_on_an_unfinished_user_install(
    tmp_path: Path, apm_binary_path: Path, verb: str
) -> None:
    """Outside a project, ``approve --user`` and ``deny --user`` read the user workspace:
    a killed ``-g`` add there stops them before any trust decision is written."""
    world = build_world(tmp_path / "w", apm_binary_path)
    package = str(world.project / world.write_package("delta"))
    _install_killed(
        world, "-g", "--target", "claude", package, APM_TEST_KILL_PHASE=f"{_MANIFEST}.publish:after"
    )
    journal = _records(world)
    assert journal, "the user-scope kill left no install record"
    outside = tmp_path / "outside"
    outside.mkdir()

    result = world.runner.run((verb, "--user", "delta"), cwd=outside, env=world.env)

    output = " ".join(f"{result.stdout} {result.stderr}".split())
    assert result.returncode == 1, evidence(result)
    assert "An interrupted" in output, evidence(result)
    assert _records(world) == journal, f"{verb} wrote to the install record"
    assert not any(outside.iterdir()), f"{verb} wrote outside the project"


def test_deps_why_naming_a_package_update_is_still_gated(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Only the ``deps update`` subcommand replays; ``deps why update`` asks about a
    package named ``update`` and reads the project, so an unfinished install stops it."""
    world, retry = _killed_bootstrap(tmp_path / "killed", apm_binary_path)
    half = _state(world)

    result = world.apm("deps", "why", "update")

    output = " ".join(f"{result.stdout} {result.stderr}".split())
    assert result.returncode == 1, evidence(result)
    assert retry in output, evidence(result)
    assert _state(world) == half, "deps why changed the half-applied project"


@pytest.mark.parametrize(
    "reader", [("deps", "why", "update"), ("deps", "info", "update")], ids=["why", "info"]
)
def test_a_reader_asking_about_a_package_named_update_is_still_gated(
    tmp_path: Path, apm_binary_path: Path, reader: tuple[str, ...]
) -> None:
    """Only the ``deps update`` subcommand replays the record; a reader whose package
    argument is ``update`` reads the project, so an unfinished install stops it.

    With apm.yml staged until the commit (#6467), only a bootstrap still leaves the
    project half-applied at this kill, so the world is the killed bootstrap.
    """
    world, retry = _killed_bootstrap(tmp_path / "killed", apm_binary_path)
    half = _state(world)

    result = world.apm(*reader)

    output = " ".join(f"{result.stdout} {result.stderr}".split())
    assert result.returncode == 1, evidence(result)
    assert retry in output, evidence(result)
    assert _state(world) == half, f"{reader} changed the half-applied project"


def test_a_full_journal_filesystem_at_the_commit_mark_still_rolls_the_whole_add_back(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6398 review (ENOSPC): the commit mark fails, then the abort record fails too (the
    journal filesystem is full). The rollback still runs from the in-memory record, so
    apm.yml, the lockfile and the deployed files go back together; one rerun converges."""
    control = build_world(tmp_path / "control", apm_binary_path)
    delta = control.write_package("delta")
    added = control.install(delta)
    assert added.returncode == 0, evidence(added)
    converged = _state(control)

    world = build_world(tmp_path / "full", apm_binary_path)
    world.write_package("delta")
    before = _state(world)
    failed = _install_faulted(
        world,
        delta,
        APM_TEST_RAISE_PHASE=f"{_DEPLOY}.mark_commit",
        APM_TEST_FAIL_PHASE=f"{_DEPLOY}._note_abort",
    )
    assert failed.returncode not in (0, _KILLED_EXIT), (failed.args, failed.stdout, failed.stderr)
    assert _state(world) == before

    rerun = world.install(delta)
    assert rerun.returncode == 0, evidence(rerun)
    assert _state(world) == converged


@pytest.mark.parametrize("clean_root", [False, True], ids=["compile", "compile-root-clean"])
def test_a_killed_root_bootstrap_stops_readers_of_the_apm_yml_it_wrote(
    tmp_path: Path, apm_binary_path: Path, clean_root: bool
) -> None:
    """``apm install --root D <package>`` from S keys its record by D but writes S/apm.yml:
    a reader of S finds that record by the manifest it names and stops, also when it
    deploys into another, clean root (``compile --root CLEAN`` still reads S/apm.yml)."""
    world = build_world(tmp_path / "killed", apm_binary_path, installed=False)
    (world.project / "apm.yml").unlink()
    delta = world.write_package("delta")
    deploy = tmp_path / "deploy"
    deploy.mkdir()
    _install_killed(
        world,
        "--root",
        str(deploy),
        "--target",
        "claude",
        delta,
        APM_TEST_KILL_PHASE=f"{_MANIFEST}.publish:after",
    )
    assert (world.project / "apm.yml").is_file() and _records(world), "no half-applied bootstrap"
    half = _state(world)
    clean = tmp_path / "clean"
    clean.mkdir()
    reader = ("compile", "--root", str(clean)) if clean_root else ("compile",)

    result = world.apm(*reader)

    output = " ".join(f"{result.stdout} {result.stderr}".split())
    assert result.returncode == 1, evidence(result)
    assert "An interrupted" in output and f"--root {deploy}" in output, evidence(result)
    assert _state(world) == half, "compile changed the half-applied project"
    assert not any(clean.iterdir()), "compile wrote into the clean root"


@pytest.mark.skipif(os.name == "nt", reason="the owner holder uses fcntl")
def test_a_reader_waiting_for_the_lock_while_the_install_dies_is_still_gated(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6467 review: the gate passes while the install that owns the record runs; the
    reader then waits for the lifecycle lock, and the install dies meanwhile. Once the
    reader holds the lock it checks again and stops on what the install left."""
    import time

    world, retry = _killed_bootstrap(tmp_path / "killed", apm_binary_path)
    [record] = [path for path in _stores(world, "manifest-") if path.suffix == ".json"]
    owner = _hold_owner(world, record.with_name(record.name + ".owner"), tmp_path)
    lock = subprocess.Popen(
        (
            sys.executable,  # holds a lock; runs no apm command
            "-c",
            "import sys\n"
            "from apm_cli.install.locking import acquire_lifecycle_lock\n"
            "held = acquire_lifecycle_lock()\n"
            "print('held', flush=True)\n"
            "sys.stdin.read()\n"
            "held.release()\n",
        ),
        cwd=tmp_path,
        env=world.env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert lock.stdout is not None and lock.stdout.readline().strip() == "held"
    half = _state(world)
    reader = subprocess.Popen(
        (str(apm_binary_path), "prune"),
        cwd=world.project,
        env=world.env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    time.sleep(3)  # the gate passed (its owner is alive); prune now waits for the lock
    owner.communicate("", timeout=30)  # the install dies
    lock.communicate("", timeout=30)  # the lock is free

    output, _ = reader.communicate(timeout=120)

    assert reader.returncode == 1, output
    assert retry in " ".join(output.split()), output
    assert _state(world) == half, "prune changed the half-applied project"


def test_an_option_value_with_a_g_never_selects_the_user_scope(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """``-ostaging`` is ``-o staging`` for Click, not ``-g``: ``pack`` reads the project,
    so an unfinished install there stops it."""
    world, retry = _killed_bootstrap(tmp_path / "killed", apm_binary_path)
    half = _state(world)

    result = world.apm("pack", "-ostaging")

    output = " ".join(f"{result.stdout} {result.stderr}".split())
    assert result.returncode == 1, evidence(result)
    assert retry in output, evidence(result)
    assert _state(world) == half, "pack changed the half-applied project"


@pytest.mark.skipif(os.name == "nt", reason="renames a held journal directory")
def test_a_reader_that_found_no_journal_checks_again_once_it_holds_the_lock(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6467 review: an install holding the lifecycle lock has written no journal yet,
    so the gate finds nothing; the reader waits for the lock, and the install leaves
    an unfinished record as it dies. Once the reader holds the lock it stops."""
    import time

    world, retry = _killed_bootstrap(tmp_path / "killed", apm_binary_path)
    snapshots = world.isolated.config_root / "install-snapshots"
    aside = tmp_path / "snapshots-aside"
    snapshots.rename(aside)  # no journal anywhere when the reader starts
    lock = subprocess.Popen(
        (
            sys.executable,  # holds a lock; runs no apm command
            "-c",
            "import sys\n"
            "from apm_cli.install.locking import acquire_lifecycle_lock\n"
            "held = acquire_lifecycle_lock()\n"
            "print('held', flush=True)\n"
            "sys.stdin.read()\n"
            "held.release()\n",
        ),
        cwd=tmp_path,
        env=world.env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert lock.stdout is not None and lock.stdout.readline().strip() == "held"
    reader = subprocess.Popen(
        (str(apm_binary_path), "prune"),
        cwd=world.project,
        env=world.env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    time.sleep(3)  # the gate found no journal; prune now waits for the lock
    aside.rename(snapshots)  # the install died, leaving its record
    half = _state(world)
    lock.communicate("", timeout=30)

    output, _ = reader.communicate(timeout=120)

    assert reader.returncode == 1, output
    assert retry in " ".join(output.split()), output
    assert _state(world) == half, "prune changed the half-applied project"


def _killed_root_bootstrap(tmp_path: Path, apm_binary_path: Path) -> tuple[FaultWorld, Path]:
    """A bootstrap ``apm install --root D <pkg>`` from S, killed after it wrote S/apm.yml."""
    world = build_world(tmp_path / "killed", apm_binary_path, installed=False)
    (world.project / "apm.yml").unlink()
    delta = world.write_package("delta")
    deploy = tmp_path / "deploy"
    deploy.mkdir()
    _install_killed(
        world,
        "--root",
        str(deploy),
        "--target",
        "claude",
        delta,
        APM_TEST_KILL_PHASE=f"{_MANIFEST}.publish:after",
    )
    assert (world.project / "apm.yml").is_file() and _records(world), "no half-applied bootstrap"
    return world, deploy


def test_the_last_root_given_is_the_one_the_gate_checks(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Click keeps the last ``--root``: ``compile --root CLEAN --root D`` deploys into D,
    so the unfinished install keyed by D stops it (here run outside any project)."""
    world, deploy = _killed_root_bootstrap(tmp_path, apm_binary_path)
    clean, elsewhere = tmp_path / "clean", tmp_path / "elsewhere"
    clean.mkdir()
    elsewhere.mkdir()
    half = _state(world)

    result = world.runner.run(
        ("compile", "--root", str(clean), "--root", str(deploy)), cwd=elsewhere, env=world.env
    )

    output = " ".join(f"{result.stdout} {result.stderr}".split())
    assert result.returncode == 1, evidence(result)
    assert "An interrupted" in output, evidence(result)
    assert _state(world) == half, "compile changed the half-applied project"
    assert not any(clean.iterdir()), "compile wrote into the first root"


@pytest.mark.skipif(os.name == "nt", reason="renames a held journal directory")
def test_a_compile_waiting_for_the_lock_checks_again_from_where_it_started(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """``compile --root`` moves into its root before it waits for the lifecycle lock: the
    check it runs once it holds the lock still reads the workspaces as seen from where it
    started (the source project S), a relative root included."""
    import time

    world, retry = _killed_bootstrap(tmp_path / "killed", apm_binary_path)
    clean = tmp_path / "clean"
    clean.mkdir()
    # Local content, so compile passes validation and reaches its lifecycle lock.
    rules = world.project / ".apm" / "instructions" / "style.instructions.md"
    rules.parent.mkdir(parents=True)
    rules.write_text('---\napplyTo: "**"\n---\nKeep answers short.\n', encoding="utf-8")
    snapshots = world.isolated.config_root / "install-snapshots"
    aside = tmp_path / "snapshots-aside"
    snapshots.rename(aside)  # no journal anywhere when compile starts
    lock = subprocess.Popen(
        (
            sys.executable,  # holds a lock; runs no apm command
            "-c",
            "import sys\n"
            "from apm_cli.install.locking import acquire_lifecycle_lock\n"
            "held = acquire_lifecycle_lock()\n"
            "print('held', flush=True)\n"
            "sys.stdin.read()\n"
            "held.release()\n",
        ),
        cwd=tmp_path,
        env=world.env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert lock.stdout is not None and lock.stdout.readline().strip() == "held"
    reader = subprocess.Popen(
        (str(apm_binary_path), "compile", "--root", os.path.relpath(clean, world.project)),
        cwd=world.project,
        env=world.env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    time.sleep(3)  # the gate found no journal; compile now waits for the lock in its root
    aside.rename(snapshots)  # the install died, leaving its record
    half = _state(world)
    lock.communicate("", timeout=30)

    output, _ = reader.communicate(timeout=120)

    assert reader.returncode == 1, output
    assert retry in " ".join(output.split()), output
    assert _state(world) == half, "compile changed the half-applied project"
    assert not any(clean.iterdir()), "compile wrote into its root"
    # The record's retry names the killed install's scope, never the reader's --root
    # (#7721): run as printed from the project, it settles the record there.
    printed = re.search(r"Run '(apm [^']*)'", " ".join(output.split()))
    assert printed is not None, output
    result = world.apm(*shlex.split(printed.group(1))[1:])
    assert result.returncode == 0, evidence(result)
    assert not _records(world), evidence(result)
    assert (world.project / "apm.lock.yaml").is_file(), evidence(result)
    assert not any(clean.iterdir()), "the printed retry deployed into the reader's root"


@pytest.mark.parametrize(
    "reader",
    [
        ("export-patch",),
        ("targets",),
        ("publish",),
        ("lifecycle", "init"),
        ("policy", "explain", "delta"),
        ("compile", "--single-agents", "--output", "-g"),
        ("run", "start", "--param", "--root=/clean"),
        ("run", "start", "--param", "--help"),
        ("marketplace", "init", "--no-gitignore-check"),
    ],
    ids=[
        "export-patch",
        "targets",
        "publish",
        "lifecycle-init",
        "policy-explain",
        "output-value",
        "param-value",
        "param-help",
        "marketplace-init",
    ],
)
def test_every_project_reader_is_gated(
    tmp_path: Path, apm_binary_path: Path, reader: tuple[str, ...]
) -> None:
    """Every command that reads project state without replaying stops on an unfinished
    install before it reads or writes it, and leaves the install record as it was. A value
    an option consumes is not a scope option or a help request: ``--output -g`` is a path
    and ``--param --root=X`` or ``--param --help`` a parameter, so these read the project."""
    world, retry = _killed_bootstrap(tmp_path / "killed", apm_binary_path)
    half, journal = _state(world), _records(world)

    result = world.apm(*reader)

    output = " ".join(f"{result.stdout} {result.stderr}".split())
    assert result.returncode == 1, evidence(result)
    assert retry in output, evidence(result)
    assert _state(world) == half, f"{reader} changed the half-applied project"
    assert _records(world) == journal, f"{reader} changed the install record"


@pytest.mark.parametrize(
    ("audit", "stops"),
    [
        (("audit", "--strip", "--file", "--dry-run"), True),
        (("audit", "--strip", "--file", "--dry-run", "--dry-run"), False),
    ],
    ids=["file-named-dry-run", "dry-run"],
)
def test_audit_strip_writes_nothing_over_an_unfinished_install(
    tmp_path: Path, apm_binary_path: Path, audit: tuple[str, ...], stops: bool
) -> None:
    """#6467 review: ``--file --dry-run`` names a file, so ``audit --strip`` would rewrite
    it: the gate stops it. A real ``--dry-run`` only reports, with the advice."""
    world, retry = _killed_bootstrap(tmp_path / "killed", apm_binary_path)
    hidden = world.project / "--dry-run"
    hidden.write_bytes("hello\u200bworld\n".encode())
    half = _state(world)

    result = world.apm(*audit)

    output = " ".join(f"{result.stdout} {result.stderr}".split())
    assert result.returncode == 1, evidence(result)
    assert retry in output, evidence(result)
    assert _state(world) == half, "audit --strip rewrote a file of the half-applied project"
    assert ("would be modified" in output) is not stops, evidence(result)


def _marker(workspace: Path) -> Path:
    from apm_cli.install.unfinished_marker import MARKER

    return workspace / "apm_modules" / MARKER


def test_a_killed_root_bootstrap_marks_only_its_root_and_the_folder_of_its_apm_yml(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6649: ``apm install --root D <package>`` from S marks D and S (the folder of the
    apm.yml it named), never a parent of S; its rerun replays the record and leaves no
    marker behind."""
    world = build_world(tmp_path / "killed", apm_binary_path, installed=False)
    (world.project / "apm.yml").unlink()
    delta = str(world.project / world.write_package("delta"))  # not relative to --root
    deploy = tmp_path / "deploy"
    deploy.mkdir()
    args = ("--root", str(deploy), "--target", "claude", delta)
    _install_killed(world, *args, APM_TEST_KILL_PHASE=f"{_MANIFEST}.publish:after")
    marked = [_marker(deploy).is_file(), _marker(world.project).is_file()]
    parent = _marker(world.project.parent).exists()

    rerun = world.apm("install", *args)

    assert marked == [True, True]
    assert not parent, "the marker went to a parent of the apm.yml's folder"
    assert rerun.returncode == 0, evidence(rerun)
    assert not _marker(deploy).exists() and not _marker(world.project).exists()


def test_the_next_install_clears_a_marker_a_crash_left_and_readers_ignore_it(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6649: a kill after the journals settled leaves the marker with nothing behind it.
    A reader reads as clean, and the next install entry clears it."""
    world = build_world(tmp_path / "w", apm_binary_path)
    before = _state(world)
    _marker(world.project).write_bytes(b"")

    reader = world.apm("deps", "list")
    rerun = world.install()

    assert reader.returncode == 0, evidence(reader)
    assert "An interrupted" not in f"{reader.stdout} {reader.stderr}", evidence(reader)
    assert rerun.returncode == 0, evidence(rerun)
    assert not _marker(world.project).exists()
    assert _state(world) == before


def test_a_recovered_bootstrap_ending_without_an_apm_yml_leaves_no_marker(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6649 review: the bare ``apm install`` that replays a killed bootstrap ends with
    "No apm.yml found" before any transaction; its replay still unmarks the project, so
    readers go back to reading the project only."""
    world, _ = _killed_bootstrap(tmp_path / "killed", apm_binary_path)
    marked = _marker(world.project).is_file()

    recovered = world.apm("install")

    output = " ".join(f"{recovered.stdout} {recovered.stderr}".split())
    assert marked
    assert recovered.returncode == 1 and "No apm.yml found" in output, evidence(recovered)
    assert not _records(world)
    assert not _marker(world.project).exists()


# -- #6403 staged deploy, Quality's budget: a no-op install touches nothing --


def _entries(root: Path) -> dict[str, tuple[int, int, bool]]:
    """Every entry under *root* but ``.git`` (links not followed): inode, mtime, folder."""
    if not root.is_dir():
        return {}
    found: dict[str, tuple[int, int, bool]] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if ".git" in rel.parts:
            continue  # git may refresh its own index; APM's state there is the overlay's
        status = path.lstat()
        found[rel.as_posix()] = (status.st_ino, status.st_mtime_ns, path.is_dir())
    return found


def test_a_no_op_install_renames_creates_and_stages_nothing(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Guard (#6403, Quality's staged-deploy budget): an install with nothing to change
    renames no file, creates no folder, stages nothing and leaves APM home's journal
    store as it found it. Every entry of the project (apm_modules included) and of
    install-snapshots keeps its inode and mtime, so a rename, a rewrite, a new folder or
    a stage left behind all fail it."""
    world = _world(tmp_path / "noop", apm_binary_path)
    first = world.install()
    assert first.returncode == 0, evidence(first)
    snapshots = world.isolated.config_root / "install-snapshots"
    before = (_entries(world.project), _entries(snapshots))

    again = world.install()

    assert again.returncode == 0, evidence(again)
    after = (_entries(world.project), _entries(snapshots))
    changed = sorted(
        key
        for side_before, side_after in zip(before, after, strict=True)
        for key in side_before.keys() | side_after.keys()
        if side_before.get(key) != side_after.get(key)
    )
    assert not changed, (changed, evidence(again))
