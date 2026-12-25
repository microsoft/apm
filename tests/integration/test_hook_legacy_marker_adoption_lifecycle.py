"""APMLifecycle: install and audit judge hook 'recorded' with the same marker set (#7884).

PROMISE: ownership.preserve_unowned and outcome.printed_remedy_converges. When a
package's hook ownership sidecar holds rows only under its legacy marker, install
treats the package as recorded and does not adopt an unowned exact twin; audit
must judge recorded with the same canonical+legacy marker set so a clean install
reports no drift (source: issue #7884).
CELL: OP=install|audit SRC=local PRIM=hook(merged) SCOPE=project PROV=legacy-marker-record
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockFile, get_lockfile_path
from apm_cli.install.drift_replay_support import HookRecordReplay
from apm_cli.install.manifest_reconcile import merge_hook_config_projection_specs
from apm_cli.integration.hook_integrator import _APM_HOOKS_SIDECAR, _MERGE_HOOK_TARGETS
from apm_cli.integration.targets import KNOWN_TARGETS
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise(
        "P-LAW-ownership.preserve_unowned", "P-LAW-outcome.printed_remedy_converges"
    ),
]


@dataclass(frozen=True)
class _World:
    root: Path
    env: dict[str, str]
    runner: ApmLifecycleRunner
    config: str
    record: str
    container: str

    def run(self, *args: str, code: int = 0) -> str:
        result: CommandResult = self.runner.run(args, cwd=self.root, env=self.env)
        output = result.stdout + result.stderr
        assert result.returncode == code, output
        assert output.isascii()
        return output


def _world(tmp_path: Path, apm_binary_path: Path, target: str) -> _World:
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    hooks = isolated.work_root / "hookpkg" / ".apm" / "hooks"
    hooks.mkdir(parents=True)
    (hooks.parents[1] / "apm.yml").write_text("name: hookpkg\nversion: 1.0.0\n", encoding="utf-8")
    (hooks / "run.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    pre = {"matcher": "Bash", "hooks": [{"type": "command", "command": "./run.sh"}]}
    post = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo hi"}]}
    (hooks / "hooks.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [pre], "PostToolUse": [post]}}), encoding="utf-8"
    )
    root = isolated.work_root / "consumer"
    root.mkdir()
    (root / "apm.yml").write_text(
        f"name: consumer\nversion: 1.0.0\ntargets: [{target}]\n"
        "dependencies:\n  apm:\n    - ../hookpkg\n",
        encoding="utf-8",
    )
    root_dir = KNOWN_TARGETS[target].root_dir
    spec = _MERGE_HOOK_TARGETS[target]
    return _World(
        root=root,
        env=isolated.subprocess_env(),
        runner=ApmLifecycleRunner((str(apm_binary_path),)),
        config=f"{root_dir}/{spec.config_filename}",
        record=f"{root_dir}/{_APM_HOOKS_SIDECAR}",
        container=spec.event_container_key,
    )


def _replay_expected_with_record_marker(
    world: _World, scratch_root: Path, *, use_legacy_marker: bool
) -> dict:
    """Build a HookRecordReplay where the live sidecar holds only PostToolUse under
    either the legacy leaf marker ('hookpkg') or the canonical marker, while
    PreToolUse (running ./run.sh) is an unowned exact twin in the live config."""
    target = KNOWN_TARGETS["claude"]
    lock = LockFile.read(get_lockfile_path(world.root))
    assert lock is not None

    # Copy the clean install's config and sidecar into scratch as the replay output.
    for rel in (world.config, world.record):
        dst = scratch_root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes((world.root / rel).read_bytes())

    # On disk: drop PreToolUse from the sidecar so PreToolUse is an unowned exact twin,
    # and keep only PostToolUse under either the legacy marker or the canonical marker.
    record_path = world.root / world.record
    rows = json.loads(record_path.read_text(encoding="utf-8"))
    canonical = rows["PostToolUse"][0]["_apm_source"]
    assert canonical != "hookpkg", f"expected canonical marker to differ from leaf: {canonical}"
    del rows["PreToolUse"]
    if use_legacy_marker:
        rows["PostToolUse"][0]["_apm_source"] = "hookpkg"
    record_path.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")

    tracked = [f for dep in lock.get_all_dependencies() for f in (dep.deployed_files or ())]
    replay = HookRecordReplay(
        scratch_root=scratch_root,
        project_root=world.root,
        specs=merge_hook_config_projection_specs([target]),
        targets=(target,),
        tracked=tracked,
        lockfile=lock,
    )
    return json.loads(replay.expected(world.config).decode("utf-8"))


def test_audit_replay_judges_legacy_marker_recorded_like_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """With rows only under a legacy marker, audit replay must treat the package as
    recorded and omit the unowned PreToolUse twin, matching install's _recorded."""
    world = _world(tmp_path, apm_binary_path, "claude")
    world.run("install")

    expected = _replay_expected_with_record_marker(
        world, tmp_path / "scratch", use_legacy_marker=True
    )

    # PreToolUse is an unowned exact twin and hookpkg IS recorded under its legacy marker,
    # so install does not adopt PreToolUse and audit must not expect a PreToolUse record.
    assert "PreToolUse" not in expected
    assert "PostToolUse" in expected


def test_audit_replay_canonical_marker_control_keeps_existing_result(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: rows under the exact canonical marker keep today's result."""
    world = _world(tmp_path, apm_binary_path, "claude")
    world.run("install")

    expected = _replay_expected_with_record_marker(
        world, tmp_path / "scratch", use_legacy_marker=False
    )

    assert "PreToolUse" not in expected
    assert "PostToolUse" in expected

    # And a subsequent clean install + audit --ci converges with no drift.
    world.run("install")
    world.run("audit", "--ci")


def test_legacy_marker_record_converges_through_install_and_audit(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """End-to-end CLI check: starting from a sidecar holding only a legacy marker row,
    install leaves the unowned twin untouched (no duplication) and audit --ci passes."""
    world = _world(tmp_path, apm_binary_path, "claude")
    world.run("install")
    before = json.loads((world.root / world.config).read_text(encoding="utf-8"))
    record_path = world.root / world.record
    rows = json.loads(record_path.read_text(encoding="utf-8"))
    del rows["PreToolUse"]
    rows["PostToolUse"][0]["_apm_source"] = "hookpkg"
    record_path.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")

    world.run("install")
    assert json.loads((world.root / world.config).read_text(encoding="utf-8")) == before
    world.run("audit", "--ci")
