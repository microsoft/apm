"""APMLifecycle: the kept MCP verdict under ``install --root`` and a top-level ``targets:`` drop.

PROMISE: P-INV-I3 -- ``install --frozen`` and ``audit --ci`` give one verdict on a lockfile
MCP claim the manifest no longer selects (#4864 I3): with ``--root DEST`` it is judged in
DEST's native configs, where install wrote them, and a runtime dropped from apm.yml's
top-level ``targets:`` is judged like a per-server drop; frozen refuses before any write
(source: PR #6091 Gate C threads r4907533810, r4907533844).
CELL: OP=install,install --frozen,audit SRC=self-defined PRIM=mcp SCOPE=project|user
TGT=claude+codex GATE=kept(edited) ROOT=cwd|--root
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockFile
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration.test_native_mcp_collision_lifecycle import (
    _PERSONAL,
    _audit_json,
    _failed,
    _http,
    _kept_state,
    _Scenario,
    _success,
)
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I3"),
]


@dataclass
class _RootScenario(_Scenario):
    """``install --root DEST``: sources at *root*, native configs and the lockfile at *project*."""

    def run(self, *args: str) -> CommandResult:
        environment = self.isolated.subprocess_env(
            overrides={"CLAUDE_CONFIG_DIR": "", "CODEX_HOME": str(self.isolated.home / ".codex")}
        )
        return self.runner.run(
            (args[0], "--root", str(self.project), *args[1:]),
            cwd=self.root,
            env=environment,
            scenario_id="native-mcp-collision-root",
        )

    def lock(self) -> LockFile:
        lock = LockFile.read(self.project / "apm.lock.yaml")
        assert lock is not None
        return lock


def test_frozen_install_under_root_judges_the_kept_entry_in_the_deploy_root(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4864 Gate C (a): with ``--root DEST`` the kept verdict reads DEST's native configs,
    where install wrote them, not the source directory's; frozen refuses before any write."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "native", base_env=dict(os.environ))
    source, dest = isolated.work_root / "source", isolated.work_root / "dest"
    source.mkdir()
    dump_yaml(
        {"name": "root-consumer", "version": "1.0.0", "targets": ["claude", "codex"]},
        source / "apm.yml",
    )
    scenario = _RootScenario(
        isolated, dest, source, False, ApmLifecycleRunner((str(apm_binary_path),))
    )
    _kept_state(scenario, "edited", "claude")
    before = scenario.path("claude").read_bytes()
    lock_before = (dest / "apm.lock.yaml").read_bytes()

    frozen = scenario.install("--frozen")

    output = frozen.stdout + frozen.stderr
    assert frozen.returncode == 1, output
    assert "[x] Frozen install refused (kept-mcp-entries): nothing was written." in output
    assert "Kept MCP server 'notes' in .mcp.json (claude)" in output, output
    assert not (source / ".mcp.json").exists(), output
    assert scenario.path("claude").read_bytes() == before
    assert (dest / "apm.lock.yaml").read_bytes() == lock_before


@pytest.mark.parametrize("user_scope", [False, True], ids=["project", "user"])
def test_a_top_level_targets_drop_gets_the_kept_verdict(
    tmp_path: Path, apm_binary_path: Path, user_scope: bool
) -> None:
    """#4864 Gate C (b): apm.yml's top-level ``targets:`` drops claude after the user edited
    its entry; the server has no per-server targets. The claim on claude is kept: frozen
    install and audit both report kept-mcp-entries alone."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "native", base_env=dict(os.environ))
    project = isolated.work_root / "consumer"
    project.mkdir()
    root = isolated.config_root if user_scope else project
    dump_yaml(
        {"name": "native-consumer", "version": "1.0.0", "targets": ["claude", "codex"]},
        root / "apm.yml",
    )
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    scenario = _Scenario(isolated, project, root, user_scope, runner)
    scenario.declare([_http()])
    _success(scenario.run("install", "--no-policy"))
    scenario.edit("claude", "notes", {**scenario.servers("claude")["notes"], "url": _PERSONAL})
    manifest = load_yaml(scenario.root / "apm.yml")
    manifest["targets"] = ["codex"]
    dump_yaml(manifest, scenario.root / "apm.yml")
    refused = scenario.run("install", "--no-policy")
    refused_output = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode == 1, refused_output
    assert "Preserved MCP connection(s) notes" in refused_output, refused_output
    assert scenario.lock().mcp_target_servers == {"claude": ["notes"], "codex": ["notes"]}
    before = scenario.path("claude").read_bytes()

    frozen = scenario.run("install", "--frozen", "--no-policy")
    rc, report = _audit_json(scenario)

    output = frozen.stdout + frozen.stderr
    assert frozen.returncode == 1, output
    assert "[x] Frozen install refused (kept-mcp-entries): nothing was written." in output
    assert rc == 1, report
    assert set(_failed(report)) == {"kept-mcp-entries"}, _failed(report)
    assert scenario.path("claude").read_bytes() == before


def test_a_target_flag_keeps_the_runtimes_it_names_selected(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4864 Gate C (b): the kept verdict follows the command's effective targets.
    apm.yml selects claude only; ``--target intellij,claude,copilot`` deploys and
    records all three. A frozen replay with the same ``--target`` judges none of
    them dropped: it exits 0 and writes nothing."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "native", base_env=dict(os.environ))
    project = isolated.work_root / "consumer"
    project.mkdir()
    dump_yaml(
        {"name": "native-consumer", "version": "1.0.0", "targets": ["claude"]}, project / "apm.yml"
    )
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    scenario = _Scenario(isolated, project, project, False, runner)
    scenario.declare([_http()])
    flag = "intellij,claude,copilot"
    _success(scenario.install(targets=flag))
    claimed = scenario.lock().mcp_target_servers
    assert {"intellij", "claude", "copilot"} <= set(claimed), claimed
    lock_before = (project / "apm.lock.yaml").read_bytes()

    frozen = scenario.install("--frozen", targets=flag)

    output = frozen.stdout + frozen.stderr
    assert frozen.returncode == 0, output
    assert "kept MCP entr" not in output and "Kept MCP server" not in output, output
    assert (project / "apm.lock.yaml").read_bytes() == lock_before
