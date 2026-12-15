"""APMLifecycle: a kill at the deploy journal's commit leaves no half-applied install (#6383).

PROMISE: P-LAW-transaction.failed_command_preserves_state -- after ``apm
install`` is killed at a journal phase, the project equals its state before
the command or the state the command converges to, and one rerun converges.
The deploy journal used to name the lockfile it was about to commit before
that lockfile reached disk, so a kill around ``DeployJournal.mark_commit``
(or before the rollback of a failure there) left every deployed file with no
``apm.lock.yaml``. The lockfile is now written first; the journal is named
after, and replay settles a journal killed in between when the lockfile on
disk vouches for what is deployed.

The kills are deterministic: ``tests/integration/_deploy_kill/sitecustomize.py``
exits right before or after the first call of one journal phase
(``APM_TEST_KILL_PHASE``) and can fail a phase (``APM_TEST_RAISE_PHASE``).
``APM_TEST_MARK_BEFORE_LOCK`` restores the old order: the negative control.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.integration._fault_injection_kit import FaultWorld, build_world, evidence
from tests.lifecycle import driver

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
    root = str(world.isolated.root)
    files: dict[str, object] = {}
    for path in sorted(world.project.rglob("*")):
        rel = path.relative_to(world.project)
        if _NOISE.intersection(rel.parts) or not path.is_file() or path.is_symlink():
            continue
        raw = path.read_bytes().replace(root.encode(), b"<ROOT>")
        key = rel.as_posix()
        files[key] = yaml.safe_load(raw) if key == "apm.lock.yaml" else raw
    return files


def _install_killed(world: FaultWorld, *args: str, **faults: str) -> None:
    """Run ``apm install [args]`` on the engine with the kill seam; it must be killed."""
    env = {**world.env, **faults}
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(_KILL_HOOK), env.get("PYTHONPATH", "")) if part
    )
    command = (*driver.driver_command("engine"), "install", "--no-policy", *args)
    result = subprocess.run(
        command, cwd=world.project, env=env, capture_output=True, text=True, timeout=300
    )
    assert result.returncode == _KILLED_EXIT, (command, result.stdout, result.stderr)


def _law(tmp_path: Path, apm_binary_path: Path, **faults: str) -> list[str]:
    """Problems with the crash law for one kill: empty when it holds."""
    control = _world(tmp_path / "control", apm_binary_path)
    finished = control.install()
    assert finished.returncode == 0, evidence(finished)
    converged = _state(control)

    world = _world(tmp_path / "killed", apm_binary_path)
    before = _state(world)
    _install_killed(world, **faults)
    after = _state(world)
    problems = []
    if after not in (before, converged):
        problems.append(
            "after the kill the project is neither its pre-command nor its converged state: "
            f"{sorted(set(after) ^ set(converged))}"
        )
    rerun = world.install()
    if rerun.returncode != 0:
        problems.append(f"the rerun failed: {evidence(rerun)}")
    elif (rerun_state := _state(world)) != converged:
        differing = sorted(
            k for k in set(rerun_state) | set(converged) if rerun_state.get(k) != converged.get(k)
        )
        problems.append(f"one rerun does not converge: {differing}")
    return problems


@pytest.mark.parametrize("side", ["before", "after"])
def test_a_kill_at_the_deploy_commit_mark_leaves_the_converged_install(
    tmp_path: Path, apm_binary_path: Path, side: str
) -> None:
    problems = _law(tmp_path, apm_binary_path, APM_TEST_KILL_PHASE=f"{_DEPLOY}.mark_commit:{side}")
    assert problems == []


def test_a_kill_before_the_rollback_of_a_failed_commit_leaves_the_converged_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    problems = _law(
        tmp_path,
        apm_binary_path,
        APM_TEST_RAISE_PHASE=f"{_DEPLOY}.mark_commit",
        APM_TEST_KILL_PHASE=f"{_DEPLOY}.restore:before",
    )
    assert problems == []


def test_a_failed_commit_mark_rolls_back_the_lockfile_and_the_deploy(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The rollback of a failure after the lockfile reached disk puts it back too."""
    problems = _law(
        tmp_path,
        apm_binary_path,
        APM_TEST_RAISE_PHASE=f"{_DEPLOY}.mark_commit",
        APM_TEST_KILL_PHASE=f"{_DEPLOY}.discard:after",
    )
    assert problems == []


def test_naming_the_lockfile_before_it_is_on_disk_breaks_the_law(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Negative control: the pre-#6383 order leaves deployed files with no lockfile."""
    problems = _law(
        tmp_path,
        apm_binary_path,
        APM_TEST_MARK_BEFORE_LOCK="1",
        APM_TEST_KILL_PHASE=f"{_DEPLOY}.mark_commit:before",
    )
    assert any(problem.startswith("after the kill") for problem in problems), problems


# Commands that read the project without replaying an interrupted install.
_READERS = (("audit", "--ci", "--no-policy"), ("compile",), ("install", "--dry-run", "--no-policy"))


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
    named. That one rerun converges to what an uninterrupted add leaves.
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
    assert retry in output, evidence(restored)
    assert _state(world) == before

    rerun = world.install(*_TARGET, delta)
    assert rerun.returncode == 0, evidence(rerun)
    assert _state(world) == converged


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
    ("uninstall", "./packages/alpha"),
    ("install", "--dry-run", "--no-policy"),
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
        assert _state(world) == half, f"{reader} changed the half-applied project"

    replayed = world.apm(*rerun)
    output = " ".join(f"{replayed.stdout} {replayed.stderr}".split())
    assert replayed.returncode == 0, evidence(replayed)
    assert "left by an interrupted install" in output, evidence(replayed)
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


def test_a_journal_whose_lockfile_reached_disk_is_not_an_unfinished_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Negative control: killed after the lockfile write, before its mark: readers go on."""
    world = _world(tmp_path / "w", apm_binary_path)
    _install_killed(world, APM_TEST_KILL_PHASE=f"{_DEPLOY}.mark_commit:before")
    assert list((world.isolated.config_root / "install-snapshots").glob("deploy-*"))
    audit = world.apm("audit", "--ci", "--no-policy")
    assert audit.returncode == 0, evidence(audit)
    assert _INTERRUPTED not in audit.stdout + audit.stderr, evidence(audit)
