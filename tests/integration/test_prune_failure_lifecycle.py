"""Real Python CLI subprocess contracts for orphan deletion failures.

The interpreter entry point permits an OS audit-hook fault without adding a
production test switch or replacing prune/cleanup logic. Frozen binary coverage
for ordinary pruning lives in test_prune_deployment_ledger_e2e.py.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.core.remediation import PRUNE_INCOMPLETE
from apm_cli.deps.lockfile import LockFile
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_launcher import apm_command, preloaded_env
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.artifact_snapshot import (
    ArtifactSnapshot,
    assert_only_paths_changed,
    assert_unchanged,
)
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.lifecycle_state import LifecycleStateSnapshot
from tests.utils.local_package import LocalPackageFactory

pytestmark = [pytest.mark.integration, pytest.mark.e2e, pytest.mark.lifecycle_smoke]

_FAULT = """\
import errno
import os
import sys
from pathlib import Path

blocked = Path(os.environ["APM_TEST_PRUNE_BLOCKED"]).resolve()
mode = os.environ["APM_TEST_PRUNE_MODE"]

def deny_selected_removal(event, args):
    if event != "shutil.rmtree" or Path(args[0]).resolve() != blocked:
        return
    if mode == "partial":
        # Model a removal that already committed one leaf before EACCES.
        (blocked / "payload.txt").unlink()
    raise PermissionError(errno.EACCES, "injected orphan deletion denial", str(blocked))

sys.addaudithook(deny_selected_removal)
"""


def _runner() -> ApmLifecycleRunner:
    """The shipped apm command (#6295); faults ride on :func:`_fault_env`."""
    return ApmLifecycleRunner(apm_command(instrumented=True))


def _fault_env(environment: dict[str, str], preload: Path, blocked: Path, mode: str):
    """*environment* whose apm child denies removing *blocked* (*mode*: blocked/mixed/partial)."""
    faulted = {**environment, "APM_TEST_PRUNE_BLOCKED": str(blocked), "APM_TEST_PRUNE_MODE": mode}
    return preloaded_env(faulted, _FAULT, preload)


@pytest.mark.windows_compat
@pytest.mark.parametrize("package_marker", ["apm.yml", "SKILL.md"])
@pytest.mark.parametrize("mode", ["blocked", "mixed", "partial"])
def test_prune_failure_reports_partial_state_and_retry_converges(
    tmp_path: Path, mode: str, package_marker: str
) -> None:
    """Failure status tracks actual removals; retry preserves all unowned bytes."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=os.environ)
    environment = isolated.subprocess_env()
    consumer = LocalPackageFactory(isolated.work_root).create("consumer")
    modules = consumer.root / "apm_modules"
    packages = LocalPackageFactory(modules / "orphan-org")
    blocked = packages.create("blocked")
    if package_marker == "SKILL.md":
        blocked.manifest_path.unlink()
        (blocked.root / package_marker).write_text("# Orphan skill\n", encoding="utf-8")
    payload = blocked.root / "payload.txt"
    payload.write_bytes(b"orphan payload\n")
    removed_count = 2 if mode == "mixed" else 0
    if mode == "mixed":
        packages.create("after")
        packages.create("z-last")
    sentinel = modules / "user-notes.txt"
    sentinel.write_bytes(b"unowned module-root note\n")
    (consumer.root / "user-notes.txt").write_bytes(b"unowned project note\n")
    before = ArtifactSnapshot.capture(consumer.root)
    state = LifecycleStateSnapshot.capture(consumer.root)
    runner = _runner()

    failed = runner.run(
        ("prune",),
        cwd=consumer.root,
        env=_fault_env(environment, tmp_path / "preload", blocked.root, mode),
        scenario_id=f"prune-{mode}-denied",
    )
    output = " ".join((failed.stdout + failed.stderr).split())
    assert "Failed to remove orphan-org/blocked" in output
    assert "injected orphan deletion denial" in output
    assert failed.returncode == 1, output
    assert (
        f"Prune incomplete: removed {removed_count} orphaned package(s); "
        "failed to remove 1 package(s)."
    ) in output
    assert PRUNE_INCOMPLETE.sentence() in output
    assert "No packages were removed" not in output
    assert "Pruned " not in output
    after_failure = ArtifactSnapshot.capture(consumer.root)
    difference = before.diff(after_failure)
    expected_removed = set()
    if mode == "mixed":
        expected_removed.update(
            f"apm_modules/orphan-org/{name}{suffix}"
            for name in ("after", "z-last")
            for suffix in ("", "/apm.yml")
        )
    elif mode == "partial":
        expected_removed.add("apm_modules/orphan-org/blocked/payload.txt")
    assert difference.removed == expected_removed
    assert difference.added == difference.changed == frozenset()
    assert LifecycleStateSnapshot.capture(consumer.root) == state
    assert (blocked.root / package_marker).is_file()

    retry_runner = _runner()
    retry, repeat = retry_runner.run_sequence(
        (("prune",), ("prune", "--dry-run")),
        expected_returncodes=(0, 0),
        scenario_id=f"prune-{mode}-retry",
        cwd=consumer.root,
        env=environment,
    )
    assert "Pruned 1 orphaned package(s)" in retry.stdout
    assert "No orphaned packages found" in repeat.stdout
    recovered = ArtifactSnapshot.capture(consumer.root)
    assert not (modules / "orphan-org").exists()
    assert recovered.paths == {
        "apm.yml",
        "apm_modules",
        "apm_modules/user-notes.txt",
        "user-notes.txt",
    }
    assert before.diff(recovered).added == before.diff(recovered).changed == frozenset()
    assert LifecycleStateSnapshot.capture(consumer.root) == state

    repeated = retry_runner.run(
        ("prune",), cwd=consumer.root, env=environment, scenario_id=f"prune-{mode}-repeat"
    )
    assert repeated.returncode == 0, repeated.stdout + repeated.stderr
    assert "No orphaned packages found" in repeated.stdout
    assert_unchanged(recovered, ArtifactSnapshot.capture(consumer.root))
    assert LifecycleStateSnapshot.capture(consumer.root) == state


def test_prune_mixed_failure_reconciles_only_successful_owners(tmp_path: Path) -> None:
    """A real install's failed owner survives while successful owners are pruned."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=os.environ)
    environment = isolated.subprocess_env()
    factory = LocalPackageFactory(isolated.work_root)
    consumer = factory.create("consumer", targets=("copilot",))
    for name in ("after", "blocked", "z-last"):
        source = factory.create(name, targets=("copilot",))
        factory.add_instruction(source, name, f"---\napplyTo: '**'\n---\n# {name} instruction\n")
        factory.add_relative_dependency(consumer, source)
    blocked = consumer.root / "apm_modules/_local/blocked"
    healthy_runner = _runner()
    installed = healthy_runner.run(
        ("install", "--target", "copilot", "--no-policy"),
        cwd=consumer.root,
        env=environment,
        scenario_id="prune-mixed-install",
    )
    assert installed.returncode == 0, installed.stdout + installed.stderr
    manifest = load_yaml(consumer.manifest_path)
    manifest["dependencies"]["apm"] = []
    dump_yaml(manifest, consumer.manifest_path)
    sentinel = consumer.root / ".github/instructions/manual.instructions.md"
    sentinel.write_bytes(b"# Unowned instruction\n")
    before = ArtifactSnapshot.capture(consumer.root)
    state = LifecycleStateSnapshot.capture(consumer.root, targets=("copilot",))
    blocked_records = tuple(
        record
        for record in state.deployment_records
        if record.locator.value == ".github/instructions/blocked.instructions.md"
    )
    assert len(state.deployment_records) == 3
    assert len(blocked_records) == 1

    failed = _runner().run(
        ("prune",),
        cwd=consumer.root,
        env=_fault_env(environment, tmp_path / "preload", blocked, "blocked"),
        scenario_id="prune-mixed-owned-denial",
    )
    output = " ".join((failed.stdout + failed.stderr).split())
    assert failed.returncode == 1, output
    assert (
        "Prune incomplete: removed 2 orphaned package(s); failed to remove 1 package(s)." in output
    )
    after = ArtifactSnapshot.capture(consumer.root)
    retained = LifecycleStateSnapshot.capture(consumer.root, targets=("copilot",))
    lock = LockFile.read(consumer.root / "apm.lock.yaml")
    assert lock is not None
    assert set(lock.dependencies) == set(blocked_records[0].owners)
    assert retained.deployment_records == blocked_records
    assert retained.manifest_bytes == state.manifest_bytes
    assert (
        retained.file(".github/instructions/blocked.instructions.md").content
        == state.file(".github/instructions/blocked.instructions.md").content
    )
    successful_paths = {
        path
        for path in before.paths
        if any(
            path == f"apm_modules/_local/{name}"
            or path.startswith(f"apm_modules/_local/{name}/")
            or path == f".github/instructions/{name}.instructions.md"
            for name in ("after", "z-last")
        )
    }
    assert before.diff(after).removed == successful_paths
    assert_only_paths_changed(before, after, successful_paths | {"apm.lock.yaml"})

    retry = healthy_runner.run(
        ("prune",), cwd=consumer.root, env=environment, scenario_id="prune-mixed-owned-retry"
    )
    assert retry.returncode == 0, retry.stdout + retry.stderr
    assert "Pruned 1 orphaned package(s)" in retry.stdout
    recovered = ArtifactSnapshot.capture(consumer.root)
    recovered_state = LifecycleStateSnapshot.capture(consumer.root, targets=("copilot",))
    assert recovered_state.deployment_records == ()
    # The tracked lockfile stays, empty, as uninstall keeps it (#6976 G1 S11).
    assert recovered_state.lockfile_bytes is not None
    assert b"dependencies: []" in recovered_state.lockfile_bytes
    assert recovered_state.manifest_bytes == state.manifest_bytes
    assert not (consumer.root / "apm_modules/_local").exists()
    assert sentinel.read_bytes() == b"# Unowned instruction\n"
    allowed_retry_paths = {
        path
        for path in after.paths
        if path == "apm_modules/_local"
        or path.startswith("apm_modules/_local/blocked")
        or path in {"apm.lock.yaml", ".github/instructions/blocked.instructions.md"}
    }
    assert_only_paths_changed(after, recovered, allowed_retry_paths)
    repeated = healthy_runner.run(
        ("prune",), cwd=consumer.root, env=environment, scenario_id="prune-mixed-owned-repeat"
    )
    assert repeated.returncode == 0, repeated.stdout + repeated.stderr
    assert_unchanged(recovered, ArtifactSnapshot.capture(consumer.root))
    assert LifecycleStateSnapshot.capture(consumer.root, targets=("copilot",)) == recovered_state


def test_an_incomplete_prune_names_its_remedy_after_the_failure(tmp_path: Path) -> None:
    """#6993 (QL fold): a failed orphan removal prints the PRUNE_INCOMPLETE remedy after
    its [x] line on stderr, as its continuation, never on stdout before it. Negative
    control: the successful retry prints no failure remedy."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=os.environ)
    environment = isolated.subprocess_env()
    consumer = LocalPackageFactory(isolated.work_root).create("consumer")
    blocked = LocalPackageFactory(consumer.root / "apm_modules" / "orphan-org").create("blocked")
    runner = _runner()

    failed = runner.run(
        ("prune",),
        cwd=consumer.root,
        env=_fault_env(environment, tmp_path / "preload", blocked.root, "blocked"),
        scenario_id="prune-incomplete-remedy-order",
    )

    remedy = PRUNE_INCOMPLETE.sentence()
    stderr = " ".join(failed.stderr.split())
    evidence = (failed.returncode, failed.stdout, failed.stderr)
    assert failed.returncode == 1, evidence
    assert remedy not in " ".join(failed.stdout.split()), f"remedy before the failure: {evidence}"
    failure = stderr.find("[x] Prune incomplete: removed 0 orphaned package(s)")
    assert 0 <= failure < stderr.find(remedy), f"remedy not after the [x]: {evidence}"

    retry = runner.run(
        ("prune",), cwd=consumer.root, env=environment, scenario_id="prune-incomplete-retry"
    )
    assert retry.returncode == 0, retry.stdout + retry.stderr
    assert remedy not in " ".join((retry.stdout + retry.stderr).split()), retry.stdout


def test_prune_lock_write_failure_after_removal_names_it_and_retry_converges(
    tmp_path: Path,
) -> None:
    """A failed lockfile write after the removal names what went; the next prune repairs (#5185)."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=os.environ)
    environment = isolated.subprocess_env()
    factory = LocalPackageFactory(isolated.work_root)
    consumer = factory.create("consumer", targets=("copilot",))
    for name in ("gone", "kept"):
        source = factory.create(name, targets=("copilot",))
        factory.add_instruction(source, name, f"---\napplyTo: '**'\n---\n# {name} instruction\n")
        factory.add_relative_dependency(consumer, source)
    runner = _runner()
    installed = runner.run(
        ("install", "--target", "copilot", "--no-policy"),
        cwd=consumer.root,
        env=environment,
        scenario_id="prune-lock-write-install",
    )
    assert installed.returncode == 0, installed.stdout + installed.stderr
    manifest = load_yaml(consumer.manifest_path)
    manifest["dependencies"]["apm"] = [
        entry for entry in manifest["dependencies"]["apm"] if "gone" not in str(entry)
    ]
    dump_yaml(manifest, consumer.manifest_path)
    locked = (consumer.root / "apm.lock.yaml").read_bytes()

    failed = runner.run(
        ("prune",),
        cwd=consumer.root,
        env={**environment, "APM_TEST_FAIL_LOCK_REPLACE": "1"},
        scenario_id="prune-lock-write-failure",
    )

    output = " ".join((failed.stdout + failed.stderr).split())
    assert failed.returncode == 1, output
    assert "Failed to update apm.lock.yaml" in output, output
    assert "Package directories already removed: _local/gone." in output, output
    assert not (consumer.root / "apm_modules/_local/gone").exists()
    assert (consumer.root / "apm.lock.yaml").read_bytes() == locked

    retry = runner.run(
        ("prune",), cwd=consumer.root, env=environment, scenario_id="prune-lock-write-retry"
    )
    assert retry.returncode == 0, retry.stdout + retry.stderr
    lock = LockFile.read(consumer.root / "apm.lock.yaml")
    assert lock is not None
    assert [key for key in lock.dependencies if "gone" in key] == [], sorted(lock.dependencies)
    assert [key for key in lock.dependencies if "kept" in key], sorted(lock.dependencies)
    assert not (consumer.root / ".github/instructions/gone.instructions.md").exists()
    assert (consumer.root / ".github/instructions/kept.instructions.md").is_file()
    repeated = runner.run(
        ("prune",), cwd=consumer.root, env=environment, scenario_id="prune-lock-write-repeat"
    )
    assert repeated.returncode == 0, repeated.stdout + repeated.stderr
    assert "No orphaned packages found" in repeated.stdout


def test_a_failed_prune_lock_write_names_its_remedy_after_the_failure(
    tmp_path: Path,
) -> None:
    """#6993 (TS lock-write row): what already went and the PRUNE_PARTIAL remedy follow
    the [x] line on stderr, as its continuation, never a stdout line glued to the cleanup
    summary before it. Negative control: the successful retry prints no remedy."""
    from apm_cli.core.remediation import PRUNE_PARTIAL

    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=os.environ)
    environment = isolated.subprocess_env()
    factory = LocalPackageFactory(isolated.work_root)
    consumer = factory.create("consumer", targets=("copilot",))
    for name in ("gone", "kept"):
        source = factory.create(name, targets=("copilot",))
        factory.add_instruction(source, name, f"---\napplyTo: '**'\n---\n# {name} instruction\n")
        factory.add_relative_dependency(consumer, source)
    runner = _runner()
    installed = runner.run(
        ("install", "--target", "copilot", "--no-policy"),
        cwd=consumer.root,
        env=environment,
        scenario_id="prune-remedy-order-install",
    )
    assert installed.returncode == 0, installed.stdout + installed.stderr
    manifest = load_yaml(consumer.manifest_path)
    manifest["dependencies"]["apm"] = [
        entry for entry in manifest["dependencies"]["apm"] if "gone" not in str(entry)
    ]
    dump_yaml(manifest, consumer.manifest_path)

    failed = runner.run(
        ("prune",),
        cwd=consumer.root,
        env={**environment, "APM_TEST_FAIL_LOCK_REPLACE": "1"},
        scenario_id="prune-remedy-order-failure",
    )

    remedy = PRUNE_PARTIAL.sentence()
    stderr = " ".join(failed.stderr.split())
    evidence = (failed.returncode, failed.stdout, failed.stderr)
    assert failed.returncode == 1, evidence
    assert remedy not in " ".join(failed.stdout.split()), f"remedy before the failure: {evidence}"
    failure = stderr.find("[x] Failed to update apm.lock.yaml")
    removed = stderr.find("Package directories already removed: _local/gone.")
    assert 0 <= failure < removed < stderr.find(remedy), f"remedy not after the [x]: {evidence}"

    retry = runner.run(
        ("prune",), cwd=consumer.root, env=environment, scenario_id="prune-remedy-order-retry"
    )
    assert retry.returncode == 0, retry.stdout + retry.stderr
    assert remedy not in " ".join((retry.stdout + retry.stderr).split()), retry.stdout


def test_prune_retry_converges_after_a_child_delete_failed_under_a_pruned_parent(
    tmp_path: Path,
) -> None:
    """parent -> child, both orphaned; the child's delete fails, the parent's succeeds.

    The retry must still read the chain and finish: the child never stays
    "retained" forever under a parent with no lock row (#5238).
    """
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=os.environ)
    environment = isolated.subprocess_env()
    factory = LocalPackageFactory(isolated.work_root)
    consumer = factory.create("consumer", targets=("copilot",))
    parent = factory.create("parent", targets=("copilot",))
    child = factory.create("child", targets=("copilot",))
    factory.add_relative_dependency(parent, child)
    factory.add_relative_dependency(consumer, parent)
    healthy = _runner()
    installed = healthy.run(
        ("install", "--target", "copilot", "--no-policy"),
        cwd=consumer.root,
        env=environment,
        scenario_id="prune-child-failure-install",
    )
    assert installed.returncode == 0, installed.stdout + installed.stderr
    manifest = load_yaml(consumer.manifest_path)
    manifest["dependencies"]["apm"] = []
    dump_yaml(manifest, consumer.manifest_path)
    blocked = next((consumer.root / "apm_modules/_local").glob("*/child"))

    failed = _runner().run(
        ("prune",),
        cwd=consumer.root,
        env=_fault_env(environment, tmp_path / "preload", blocked, "blocked"),
        scenario_id="prune-child-failure",
    )
    assert failed.returncode == 1, failed.stdout + failed.stderr

    retry = healthy.run(
        ("prune",), cwd=consumer.root, env=environment, scenario_id="prune-child-failure-retry"
    )
    output = " ".join((retry.stdout + retry.stderr).split())
    assert retry.returncode == 0, output
    assert "Retained" not in output, output
    assert not blocked.exists(), output
    state = LifecycleStateSnapshot.capture(consumer.root, targets=("copilot",))
    assert state.lockfile_bytes is not None, output  # kept, empty (#6976 G1 S11)
    assert b"dependencies: []" in state.lockfile_bytes, output
    repeated = healthy.run(
        ("prune",), cwd=consumer.root, env=environment, scenario_id="prune-child-failure-repeat"
    )
    assert repeated.returncode == 0, repeated.stdout + repeated.stderr
    assert "No orphaned packages found" in repeated.stdout
