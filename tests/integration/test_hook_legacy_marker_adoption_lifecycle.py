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


def _seed_partial_record(world: _World, *, use_legacy_marker: bool) -> dict:
    """Drop PreToolUse from the sidecar so PreToolUse is an unowned exact twin,
    keeping only PostToolUse under either the legacy leaf marker or canonical marker."""
    before = json.loads((world.root / world.config).read_text(encoding="utf-8"))
    record_path = world.root / world.record
    rows = json.loads(record_path.read_text(encoding="utf-8"))
    canonical = rows["PostToolUse"][0]["_apm_source"]
    assert canonical != "hookpkg", f"expected canonical marker to differ from leaf: {canonical}"
    del rows["PreToolUse"]
    if use_legacy_marker:
        rows["PostToolUse"][0]["_apm_source"] = "hookpkg"
    record_path.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
    return before


def test_legacy_marker_record_converges_through_install_and_audit(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Starting from a sidecar holding only a legacy marker row, install leaves the
    unowned twin untouched (no duplication) and audit --ci reports no drift."""
    world = _world(tmp_path, apm_binary_path, "claude")
    world.run("install")
    before = _seed_partial_record(world, use_legacy_marker=True)

    world.run("install")
    assert json.loads((world.root / world.config).read_text(encoding="utf-8")) == before
    after_record = json.loads((world.root / world.record).read_text(encoding="utf-8"))
    assert "PreToolUse" not in after_record
    assert "PostToolUse" in after_record

    audit_output = world.run("audit", "--ci")
    assert audit_output.isascii()


def test_canonical_marker_record_control_converges_through_install_and_audit(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: starting from a sidecar holding only the canonical marker row,
    install leaves the unowned twin untouched and audit --ci reports no drift."""
    world = _world(tmp_path, apm_binary_path, "claude")
    world.run("install")
    before = _seed_partial_record(world, use_legacy_marker=False)

    world.run("install")
    assert json.loads((world.root / world.config).read_text(encoding="utf-8")) == before
    after_record = json.loads((world.root / world.record).read_text(encoding="utf-8"))
    assert "PreToolUse" not in after_record
    assert "PostToolUse" in after_record

    audit_output = world.run("audit", "--ci")
    assert audit_output.isascii()


def test_root_local_content_passes_audit_ci_without_path_traversal_error(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A clean project with both root-local hooks (producing a virtual self-entry
    in apm.lock.yaml) and dependency hooks must pass apm audit --ci."""
    world = _world(tmp_path, apm_binary_path, "claude")
    local_hooks = world.root / ".apm" / "hooks"
    local_hooks.mkdir(parents=True)
    (local_hooks / "local.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    local_entry = {"matcher": "Write", "hooks": [{"type": "command", "command": "./local.sh"}]}
    (local_hooks / "hooks.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [local_entry]}}), encoding="utf-8"
    )

    world.run("install")
    lock_text = (world.root / "apm.lock.yaml").read_text(encoding="utf-8")
    assert "local_deployed_files" in lock_text
    config_text = (world.root / world.config).read_text(encoding="utf-8")
    assert "local.sh" in config_text
    assert "echo hi" in config_text

    audit_output = world.run("audit", "--ci")
    assert audit_output.isascii()
