"""Installed-CLI contract: a lockfile format this APM cannot read names the upgrade (#5549).

A lockfile whose ``lockfile_version`` this APM cannot read must fail closed
(req-lk-004, #4233) with an ``[x]`` diagnostic whose one way out is upgrading
APM (``apm self-update``). It never advises moving the lockfile aside: that
throws away what a newer APM recorded (#5549, promise 4). The failed command
changes nothing.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.integration._lockfile_compat_kit import assert_no_move_aside
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.artifact_snapshot import ArtifactSnapshot
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "req-lk-004", "P-INV-I7", "P-INV-I8", "P-LAW-transaction.failed_command_preserves_state"
    ),
]


def _durable(root: Path, skip: tuple[str, ...] = (".git",)) -> dict[str, tuple[str, str | None]]:
    """Every path under *root* (kind and content hash; links as their target) outside *skip*."""
    return {
        entry.relative_path: (entry.kind, entry.fingerprint)
        for entry in ArtifactSnapshot.capture(root).entries
        if not any(
            entry.relative_path == s or entry.relative_path.startswith(f"{s}/") for s in skip
        )
    }


_FUTURE = "99"


@pytest.mark.parametrize(
    "args",
    [
        ("install", "--no-policy"),
        ("install", "--frozen", "--no-policy"),
        ("lock",),
        ("audit", "--ci"),
    ],
    ids=lambda args: " ".join(args),
)
def test_unsupported_lockfile_version_names_the_upgrade_remedy(
    tmp_path: Path, apm_binary_path: Path, args: tuple[str, ...]
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    # Wide output keeps each diagnostic, including audit's table cell, on one line.
    env = {**isolated.subprocess_env(), "COLUMNS": "400"}
    project = isolated.work_root / "consumer"
    project.mkdir(parents=True)
    dump_yaml({"name": "consumer", "version": "0.1.0", "target": ["claude"]}, project / "apm.yml")
    lock = project / "apm.lock.yaml"
    dump_yaml({"lockfile_version": _FUTURE, "dependencies": []}, lock)
    before = _durable(project)
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    result = runner.run(args, cwd=project, env=env)

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert re.search(rf"^.*\[x\].*Unsupported lockfile version '{_FUTURE}'", output, re.M), output
    # The one remedy upgrades APM; it cannot run in a hermetic world, so its text is the proof.
    assert "apm self-update" in " ".join(output.split()), output
    assert_no_move_aside(result)
    assert _durable(project) == before
