"""LOCKFILE-WRITER-RETRY-REMEDY across commands, with a persistent lock-write fault.

prune fails after removing a package and prints its remedy; the writer scope then
retries the lockfile commit (#6383), which fails again. The command keeps its exit
code and its last line is a remedy, never a bare ``Error:`` line. uninstall and
``targets remove`` reach the fault at their success-path commit instead: pinned,
they keep their single lockfile error line and their exit code.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.lifecycle.known import KnownFailure
from tests.utils.apm_launcher import apm_command
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise("P-OWN-lockfile-write-authority"),
]

_FAULT = {"APM_TEST_FAIL_LOCK_REPLACE": "1"}
_RETRY_ENDS_BARE = KnownFailure(
    tracking="#6976",
    reason="a failed lockfile retry after a reported failure ends on a bare Error line",
    match=r"bare Error line",
)


def _project(tmp_path: Path, targets: tuple[str, ...]):
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=os.environ)
    environment = isolated.subprocess_env()
    factory = LocalPackageFactory(isolated.work_root)
    consumer = factory.create("consumer", targets=targets)
    for name in ("gone", "kept"):
        source = factory.create(name, targets=("copilot",))
        factory.add_instruction(source, name, f"---\napplyTo: '**'\n---\n# {name} instruction\n")
        factory.add_relative_dependency(consumer, source)
    runner = ApmLifecycleRunner(apm_command(instrumented=True))
    installed = runner.run(
        ("install", "--target", "copilot", "--no-policy"),
        cwd=consumer.root,
        env=environment,
        scenario_id="retry-remedy-install",
    )
    assert installed.returncode == 0, installed.stdout + installed.stderr
    return consumer, environment, runner


def _stderr_lines(result) -> list[str]:
    return [line for line in result.stderr.splitlines() if line.strip()]


@_RETRY_ENDS_BARE.mark()
def test_a_prune_whose_lockfile_retry_fails_ends_with_a_remedy(tmp_path: Path) -> None:
    consumer, environment, runner = _project(tmp_path, ())
    manifest = load_yaml(consumer.manifest_path)
    manifest["dependencies"]["apm"] = [
        entry for entry in manifest["dependencies"]["apm"] if "gone" not in str(entry)
    ]
    dump_yaml(manifest, consumer.manifest_path)

    failed = runner.run(
        ("prune",), cwd=consumer.root, env={**environment, **_FAULT}, scenario_id="retry-prune"
    )

    lines = _stderr_lines(failed)
    evidence = (failed.returncode, failed.stdout, failed.stderr)
    assert failed.returncode == 1, evidence
    assert "Failed to update apm.lock.yaml" in failed.stderr, evidence
    assert not any(line.startswith("Error:") for line in lines), f"bare Error line: {evidence}"
    assert lines and "run 'apm " in lines[-1], f"the last line is not a remedy: {evidence}"


def test_an_uninstall_whose_lockfile_commit_fails_keeps_its_one_error_line(
    tmp_path: Path,
) -> None:
    """Pinned: uninstall reaches the fault at its success-path commit, not a retry."""
    consumer, environment, runner = _project(tmp_path, ())

    failed = runner.run(
        ("uninstall", "../gone"),
        cwd=consumer.root,
        env={**environment, **_FAULT},
        scenario_id="retry-uninstall",
    )

    evidence = (failed.returncode, failed.stdout, failed.stderr)
    assert failed.returncode == 1, evidence
    named = [line for line in _stderr_lines(failed) if "apm.lock.yaml" in line]
    assert len(named) == 1, evidence


def test_a_targets_remove_whose_lockfile_commit_fails_restores_silently(tmp_path: Path) -> None:
    """Pinned: targets remove's journal and apm.yml restore add no line and keep exit 1."""
    consumer, environment, runner = _project(tmp_path, ("copilot",))
    manifest = consumer.manifest_path.read_bytes()
    lock = (consumer.root / "apm.lock.yaml").read_bytes()

    failed = runner.run(
        ("targets", "remove", "copilot"),
        cwd=consumer.root,
        env={**environment, **_FAULT},
        scenario_id="retry-targets-remove",
    )

    evidence = (failed.returncode, failed.stdout, failed.stderr)
    assert failed.returncode == 1, evidence
    named = [line for line in _stderr_lines(failed) if "apm.lock.yaml" in line]
    assert len(named) == 1, evidence
    assert consumer.manifest_path.read_bytes() == manifest, evidence
    assert (consumer.root / "apm.lock.yaml").read_bytes() == lock, evidence
