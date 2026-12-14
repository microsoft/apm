"""APMLifecycle: the kept MCP verdict under ``install --root`` and a top-level ``targets:`` drop.

PROMISE: P-INV-I3 -- ``install --frozen`` and ``audit --ci`` give one verdict on a lockfile
MCP claim the manifest no longer selects (#4864 I3): with ``--root DEST`` it is judged in
DEST's native configs, where install wrote them. A runtime apm.yml's top-level ``targets:``
drops is the target-retirement path's: an entry the user edited is refused by install and
frozen install alike, writing nothing; APM's own entry, and a runtime a run's ``--target``
added or narrowed, retire or replay exactly as on main
(source: PR #6091 Gate C threads r4907533810, r4907533844).
CELL: OP=install,install --frozen,audit SRC=self-defined PRIM=mcp SCOPE=project|user
TGT=claude+codex|intellij+copilot GATE=kept(edited)|unedited ROOT=cwd|--root FLAG=none|wider|narrower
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


def _world(
    tmp_path: Path, apm_binary_path: Path, user_scope: bool, targets: list[str]
) -> _Scenario:
    isolated = IsolatedApmEnvironment.create(tmp_path / "native", base_env=dict(os.environ))
    project = isolated.work_root / "consumer"
    project.mkdir()
    root = isolated.config_root if user_scope else project
    dump_yaml({"name": "native-consumer", "version": "1.0.0", "targets": targets}, root / "apm.yml")
    scenario = _Scenario(
        isolated, project, root, user_scope, ApmLifecycleRunner((str(apm_binary_path),))
    )
    scenario.declare([_http()])
    return scenario


def _text(result: CommandResult) -> str:
    return " ".join((result.stdout + result.stderr).split())


@pytest.mark.parametrize("user_scope", [False, True], ids=["project", "user"])
def test_a_top_level_targets_drop_of_an_edited_entry_is_refused_before_any_write(
    tmp_path: Path, apm_binary_path: Path, user_scope: bool
) -> None:
    """apm.yml drops claude after the user edited its entry: install and frozen install both
    refuse with the kept-entry remedy and change no native config and no lockfile byte."""
    scenario = _world(tmp_path, apm_binary_path, user_scope, ["claude", "codex"])
    _success(scenario.run("install", "--no-policy"))
    scenario.edit("claude", "notes", {**scenario.servers("claude")["notes"], "url": _PERSONAL})
    manifest = load_yaml(scenario.root / "apm.yml")
    manifest["targets"] = ["codex"]
    dump_yaml(manifest, scenario.root / "apm.yml")
    lock_path = scenario.root / "apm.lock.yaml"

    refused = scenario.run("install", "--no-policy")
    before = {target: scenario.path(target).read_bytes() for target in ("claude", "codex")}
    lock_before = lock_path.read_bytes()
    frozen = scenario.run("install", "--frozen", "--no-policy")

    for result in (refused, frozen):
        assert result.returncode == 1, _text(result)
        assert "Preserved MCP connection(s) notes" in _text(result), _text(result)
        assert "to confirm no kept MCP entry remains" in _text(result), _text(result)
    assert scenario.lock().mcp_target_servers == {"claude": ["notes"], "codex": ["notes"]}
    assert {target: scenario.path(target).read_bytes() for target in before} == before
    assert lock_path.read_bytes() == lock_before
    assert _PERSONAL in scenario.path("claude").read_text(encoding="utf-8")


@pytest.mark.parametrize("user_scope", [False, True], ids=["project", "user"])
def test_a_narrower_target_flag_replays_what_apm_yml_still_selects(
    tmp_path: Path, apm_binary_path: Path, user_scope: bool
) -> None:
    """apm.yml selects claude and codex; ``install --frozen --target codex`` scopes the run and
    judges nothing dropped: frozen, audit and install all exit 0 and claude's entry stays."""
    scenario = _world(tmp_path, apm_binary_path, user_scope, ["claude", "codex"])
    _success(scenario.install(targets="claude,codex"))
    claude = scenario.path("claude").read_bytes()

    frozen = scenario.install("--frozen", targets="codex")
    rc, report = _audit_json(scenario)
    plain = scenario.run("install", "--no-policy")

    assert frozen.returncode == 0, _text(frozen)
    assert "kept MCP entr" not in _text(frozen), _text(frozen)
    assert rc == 0, _failed(report)
    assert plain.returncode == 0, _text(plain)
    assert scenario.path("claude").read_bytes() == claude


@pytest.mark.parametrize("user_scope", [False, True], ids=["project", "user"])
def test_a_runtime_a_wider_target_flag_added_retires_on_the_next_install(
    tmp_path: Path, apm_binary_path: Path, user_scope: bool
) -> None:
    """apm.yml selects claude; ``--target claude,codex`` also writes codex. Audit and a frozen
    install without the flag report no kept entry, and a plain install retires APM's own
    codex entry and claim."""
    scenario = _world(tmp_path, apm_binary_path, user_scope, ["claude"])
    _success(scenario.install(targets="claude,codex"))
    assert "notes" in scenario.servers("codex")

    rc, report = _audit_json(scenario)
    frozen = scenario.run("install", "--frozen", "--no-policy")
    plain = scenario.run("install", "--no-policy")

    assert rc == 0, _failed(report)
    assert frozen.returncode == 0, _text(frozen)
    assert "kept MCP entr" not in _text(frozen), _text(frozen)
    assert plain.returncode == 0, _text(plain)
    assert "notes" not in scenario.servers("codex")
    assert scenario.lock().mcp_target_servers == {"claude": ["notes"]}


def test_a_target_flag_keeps_the_runtimes_it_names_selected(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """apm.yml selects claude only; ``--target intellij,claude,copilot`` deploys and records
    all three, and a frozen replay with the same flag exits 0 and writes nothing."""
    scenario = _world(tmp_path, apm_binary_path, False, ["claude"])
    flag = "intellij,claude,copilot"
    _success(scenario.install(targets=flag))
    claimed = scenario.lock().mcp_target_servers
    assert {"intellij", "claude", "copilot"} <= set(claimed), claimed
    lock_before = (scenario.root / "apm.lock.yaml").read_bytes()

    frozen = scenario.install("--frozen", targets=flag)

    assert frozen.returncode == 0, _text(frozen)
    assert "kept MCP entr" not in _text(frozen), _text(frozen)
    assert (scenario.root / "apm.lock.yaml").read_bytes() == lock_before
