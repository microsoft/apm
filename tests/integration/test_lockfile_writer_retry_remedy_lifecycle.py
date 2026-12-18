"""LOCKFILE-WRITER-RETRY-REMEDY across commands, with a persistent lock-write fault.

prune fails after removing a package and prints its remedy; the writer scope then
retries the lockfile commit (#6383), which fails again. The command keeps its exit
code and its last line is a remedy, never a bare ``Error:`` line. uninstall and
``targets remove`` reach the fault at their success-path commit instead: they exit 1,
name the failed commit once and end with the same catalog remedy.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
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


def _ends_with_the_commit_remedy(result) -> None:
    from apm_cli.core.remediation import LOCKFILE_COMMIT_FAILED

    lines = _stderr_lines(result)
    evidence = (result.returncode, result.stdout, result.stderr)
    assert not any(line.startswith("Error:") for line in lines), f"bare Error line: {evidence}"
    assert " ".join(" ".join(lines).split()).endswith(LOCKFILE_COMMIT_FAILED.sentence()), evidence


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

    evidence = (failed.returncode, failed.stdout, failed.stderr)
    assert failed.returncode == 1, evidence
    assert "Failed to update apm.lock.yaml" in failed.stderr, evidence
    _ends_with_the_commit_remedy(failed)


def test_an_uninstall_whose_lockfile_commit_fails_ends_with_a_remedy(tmp_path: Path) -> None:
    """uninstall reaches the fault at its success-path commit, not a retry."""
    consumer, environment, runner = _project(tmp_path, ())

    failed = runner.run(
        ("uninstall", "../gone"),
        cwd=consumer.root,
        env={**environment, **_FAULT},
        scenario_id="retry-uninstall",
    )

    evidence = (failed.returncode, failed.stdout, failed.stderr)
    assert failed.returncode == 1, evidence
    named = [line for line in _stderr_lines(failed) if "Could not generate apm.lock.yaml" in line]
    assert len(named) == 1, evidence
    _ends_with_the_commit_remedy(failed)


def test_a_targets_remove_whose_lockfile_commit_fails_ends_with_a_remedy(tmp_path: Path) -> None:
    """targets remove's journal and apm.yml restore still put every byte back."""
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
    named = [line for line in _stderr_lines(failed) if "Could not generate apm.lock.yaml" in line]
    assert len(named) == 1, evidence
    _ends_with_the_commit_remedy(failed)
    assert consumer.manifest_path.read_bytes() == manifest, evidence
    assert (consumer.root / "apm.lock.yaml").read_bytes() == lock, evidence
