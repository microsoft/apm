"""APMLifecycle: ``apm update -g`` records a narrowed selection as install does (#7507).

PROMISE: update and install reach one state; after ``update -g`` the next
``install -g`` changes no byte (I2) (source: issue #7507,
install/frozen_selection.frozen_selection_changes).
CELL: OP=install-g,update-g-y,install-g SRC=local PRIM=skill+hook+mcp SCOPE=user
TGT=claude+copilot SELECT=targets:[copilot] added after install | none (control)
POLICY=enforcing(block)
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import yaml

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.artifact_snapshot import ArtifactSnapshotSet
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I2", "P-LAW-outcome.status_matches_state"),
]

_SERVER = "echo-srv"
_PRODUCER_MANIFEST = (
    "name: producer\nversion: 1.0.0\ndescription: Producer\n"
    "dependencies:\n  mcp:\n    - name: echo-srv\n      registry: false\n"
    "      transport: stdio\n      command: echo\n      args: [hi]\n"
)
_HOOKS = {
    "hooks": {
        "PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": "./scripts/check.sh"}]}
        ]
    }
}


def _evidence(result: CommandResult) -> str:
    return (
        f"command={result.command!r}\nexit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


def _assert_output_oracles(result: CommandResult) -> None:
    """I6 ASCII and I9 no duplicate status lines per stream."""
    for stream in (result.stdout, result.stderr):
        assert stream.isascii(), _evidence(result)
        lines = [line.strip() for line in stream.splitlines() if line.lstrip().startswith("[")]
        assert len(lines) == len(set(lines)), _evidence(result)


def _write_producer(root: Path) -> None:
    root.mkdir(parents=True)
    (root / "apm.yml").write_text(_PRODUCER_MANIFEST, encoding="utf-8")
    for name in ("s0", "s1"):
        skill = root / ".apm" / "skills" / name / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(f"---\nname: {name}\ndescription: d\n---\nBody\n", encoding="utf-8")
    hooks = root / ".apm" / "hooks" / "pre.json"
    hooks.parent.mkdir(parents=True)
    hooks.write_text(json.dumps(_HOOKS), encoding="utf-8")
    script = root / "scripts" / "check.sh"
    script.parent.mkdir(parents=True)
    script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    script.chmod(0o755)


_POLICY = (
    "name: org-policy\nversion: 1.0.0\nenforcement: block\n"
    "dependencies:\n  deny: ['blocked-org/**']\n"
)
_PARKED = "Parked native plugin"


@pytest.mark.parametrize("narrowed", [True, False], ids=["narrowed", "control"])
def test_update_records_the_declared_selection_so_install_changes_nothing(
    tmp_path: Path, apm_binary_path: Path, narrowed: bool
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    home = isolated.home

    def apm(*args: str) -> CommandResult:
        result = runner.run(args, cwd=home, env=env)
        _assert_output_oracles(result)
        assert result.returncode == 0, _evidence(result)
        return result

    producer = isolated.work_root / "producer"
    _write_producer(producer)
    for harness in (".claude", ".copilot", ".apm"):
        (home / harness).mkdir(parents=True, exist_ok=True)
    policy = isolated.work_root / "org-policy.yml"
    policy.write_text(
        "name: org-policy\nversion: 1.0.0\nenforcement: block\n"
        "dependencies:\n  deny: ['blocked-org/**']\n",
        encoding="utf-8",
    )
    apm("config", "set", "policy-source", str(policy))
    manifest = home / ".apm" / "apm.yml"
    manifest.write_text(
        "name: user\nversion: 1.0.0\ntargets: [claude, copilot]\n"
        f"dependencies:\n  apm:\n    - path: {producer.as_posix()}\n",
        encoding="utf-8",
    )
    apm("install", "-g")
    if narrowed:
        # GIVEN: the installed dependency is narrowed to Copilot afterwards.
        manifest.write_text(
            manifest.read_text(encoding="utf-8") + "      targets: [copilot]\n",
            encoding="utf-8",
        )

    updated = apm("update", "-g", "-y")

    lock = yaml.safe_load((home / ".apm" / "apm.lock.yaml").read_text(encoding="utf-8"))
    (row,) = lock["dependencies"]
    assert row.get("target_subset") == (["copilot"] if narrowed else None), _evidence(updated)
    if narrowed:
        assert not (home / ".claude" / "skills" / "s0").exists(), _evidence(updated)
    lock_bytes = (home / ".apm" / "apm.lock.yaml").read_bytes()
    after_update = ArtifactSnapshotSet.capture({"home": home})

    # THEN: install finds nothing to change, lockfile and deployed files included.
    installed = apm("install", "-g")
    assert (home / ".apm" / "apm.lock.yaml").read_bytes() == lock_bytes, _evidence(installed)
    assert "Cleaned" not in installed.stdout, _evidence(installed)
    diff = after_update.snapshot("home").diff(
        ArtifactSnapshotSet.capture({"home": home}).snapshot("home")
    )
    changed = diff.added | diff.removed | diff.changed
    # Only an empty target root may reappear: cleanup prunes an emptied ~/.claude and
    # install re-creates Claude's root, as install alone does after the narrowing.
    assert changed <= {".claude"}, changed
    if changed:
        assert not any((home / ".claude").iterdir()), _evidence(installed)
