"""APMLifecycle: a lost hook ownership record is never blamed on the settings file (#7233).

PROMISE: outcome.printed_remedy_converges, and audit calls a file modified only
when it can tell that APM's part of it changed (source: issue #7233)
CELL: OP=audit SRC=local PRIM=hook SCOPE=project DEPLOYED=record-missing|unreadable
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from apm_cli.integration.hook_integrator import _APM_HOOKS_SIDECAR, _MERGE_HOOK_TARGETS
from apm_cli.integration.targets import KNOWN_TARGETS
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-outcome.printed_remedy_converges"),
]

_TARGETS = sorted(_MERGE_HOOK_TARGETS)
_SCRIPT = "#!/bin/sh\nexit 0\n"


@dataclass(frozen=True)
class _World:
    root: Path
    env: dict[str, str]
    runner: ApmLifecycleRunner
    config: str
    record: str

    def run(self, *args: str) -> CommandResult:
        return self.runner.run(args, cwd=self.root, env=self.env)

    def lose_record(self, state: str) -> None:
        path = self.root / self.record
        if state == "missing":
            path.unlink()
        else:
            path.write_text("{bad", encoding="utf-8")


def _world(tmp_path: Path, apm_binary_path: Path, target: str) -> _World:
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    package = isolated.work_root / "hookpkg"
    hooks = package / ".apm" / "hooks"
    hooks.mkdir(parents=True)
    (package / "apm.yml").write_text("name: hookpkg\nversion: 1.0.0\n", encoding="utf-8")
    (hooks / "run.sh").write_text(_SCRIPT, encoding="utf-8")
    entry = {"matcher": "Bash", "hooks": [{"type": "command", "command": "./run.sh"}]}
    (hooks / "hooks.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [entry]}}), encoding="utf-8"
    )
    project = LocalPackageFactory(isolated.work_root).create("consumer", targets=(target,))
    manifest = project.root / "apm.yml"
    manifest.write_text(
        f"name: consumer\nversion: 1.0.0\ntargets: [{target}]\n"
        "dependencies:\n  apm:\n    - ../hookpkg\n",
        encoding="utf-8",
    )
    root_dir = KNOWN_TARGETS[target].root_dir
    world = _World(
        root=project.root,
        env=isolated.subprocess_env(),
        runner=ApmLifecycleRunner((str(apm_binary_path),)),
        config=f"{root_dir}/{_MERGE_HOOK_TARGETS[target].config_filename}",
        record=f"{root_dir}/{_APM_HOOKS_SIDECAR}",
    )
    installed = world.run("install")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert (world.root / world.record).is_file()
    clean = world.run("audit", "--ci")
    assert clean.returncode == 0, clean.stdout + clean.stderr
    return world


def _drift(world: _World) -> dict[str, str]:
    result = world.run("audit", "--ci", "--no-fail-fast", "--format", "json")
    assert result.returncode == 1, result.stdout + result.stderr
    return {row["path"]: row["kind"] for row in json.loads(result.stdout)["drift"]["drift"]}


@pytest.mark.parametrize("state", ["missing", "unreadable"])
@pytest.mark.parametrize("target", _TARGETS)
def test_a_lost_hook_record_is_named_and_the_printed_remedy_restores_it(
    tmp_path: Path, apm_binary_path: Path, target: str, state: str
) -> None:
    world = _world(tmp_path, apm_binary_path, target)
    config_bytes = (world.root / world.config).read_bytes()
    record_bytes = (world.root / world.record).read_bytes()
    world.lose_record(state)

    audit = world.run("audit", "--ci")

    output = audit.stdout + audit.stderr
    assert audit.returncode == 1, output
    assert output.isascii()
    assert f"modified: {world.config}" not in output
    assert f"    - {world.config}\n" not in output
    assert f"the entry edited in {world.config}" not in output
    assert "export-patch" not in output
    reason = f"{world.record} (record {state}: APM cannot verify its hook entries in {world.config}"
    assert reason in output
    assert "apm install" in output
    assert world.config not in _drift(world)
    assert (world.root / world.config).read_bytes() == config_bytes

    if state == "unreadable":
        named = f"(unreadable: {world.record}), so bundle hooks there cannot be attributed"
        assert named in output  # the existing "cannot be read" line stays
        assert f"Move {world.record} aside, then run 'apm install'" in output
        (world.root / world.record).rename(world.root / "moved-aside.json")
    else:
        assert "Run 'apm install' to re-sync deployed files with the lockfile." in output
    restored = world.run("install")
    assert restored.returncode == 0, restored.stdout + restored.stderr
    assert (world.root / world.record).read_bytes() == record_bytes
    assert (world.root / world.config).read_bytes() == config_bytes
    after = world.run("audit", "--ci")
    assert after.returncode == 0, after.stdout + after.stderr


def _not_a_list(record: Path) -> None:
    record.write_text(json.dumps({"PreToolUse": "x"}), encoding="utf-8")


def _owner_not_text(record: Path) -> None:
    rows = json.loads(record.read_text(encoding="utf-8"))
    rows["PreToolUse"][0]["_apm_source"] = 5
    record.write_text(json.dumps(rows), encoding="utf-8")


def _directory(record: Path) -> None:
    record.unlink()
    record.mkdir()


@pytest.mark.parametrize("damage", [_not_a_list, _owner_not_text, _directory])
def test_a_record_apm_cannot_use_is_named_not_the_settings_file(
    tmp_path: Path, apm_binary_path: Path, damage: Callable[[Path], None]
) -> None:
    """A record that parses, or that is no file at all, is as unusable as broken JSON."""
    world = _world(tmp_path, apm_binary_path, "claude")
    record = world.root / world.record
    damage(record)

    assert _drift(world) == {world.record: "modified"}
    audit = world.run("audit")
    output = audit.stdout + audit.stderr
    assert f"{world.record} (record unreadable: " in output, output
    assert f"Move {world.record} aside, then run 'apm install'" in output

    record.rename(world.root / "moved-aside")
    assert world.run("install").returncode == 0
    assert world.run("audit", "--ci").returncode == 0


@pytest.mark.parametrize("state", ["missing", "unreadable"])
def test_a_lost_user_record_names_the_g_step_that_converges(
    tmp_path: Path, apm_binary_path: Path, state: str
) -> None:
    project = _world(tmp_path, apm_binary_path, "claude")
    home = Path(project.env["HOME"])
    user, workspace = replace(project, root=home), replace(project, root=home / ".apm")
    package = str(project.root.parent / "hookpkg")
    assert user.run("install", "-g", package, "--target", "claude").returncode == 0
    user.lose_record(state)

    audit = workspace.run("audit", "--ci")

    output = audit.stdout + audit.stderr
    assert audit.returncode == 1, output
    assert f"modified: {user.config}" not in output
    assert f"{user.record} (record {state}: " in output
    assert "un 'apm install -g' to " in output
    if state == "unreadable":
        assert f"Move {user.record} aside, then run 'apm install -g'" in output
        (home / user.record).rename(home / "moved-aside.json")
    assert user.run("install", "-g").returncode == 0
    assert workspace.run("audit", "--ci").returncode == 0


@pytest.mark.parametrize("target", _TARGETS)
def test_control_an_edited_entry_beside_a_present_record_is_still_modified(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    world = _world(tmp_path, apm_binary_path, target)
    config = world.root / world.config
    text = config.read_text(encoding="utf-8")
    assert "run.sh" in text
    config.write_text(text.replace("run.sh", "other.sh"), encoding="utf-8")

    audit = world.run("audit", "--ci")

    output = audit.stdout + audit.stderr
    assert audit.returncode == 1, output
    assert f"modified: {world.config}" in output
    assert f"the entry edited in {world.config}" in output


@pytest.mark.parametrize("state", ["missing", "unreadable"])
def test_a_lost_record_does_not_hide_an_edited_hook(
    tmp_path: Path, apm_binary_path: Path, state: str
) -> None:
    """A locked hook gone from the settings file shows without a record (#7843)."""
    world = _world(tmp_path, apm_binary_path, "claude")
    world.lose_record(state)
    config = world.root / world.config
    text = config.read_text(encoding="utf-8")
    config.write_text(text.replace("run.sh", "other.sh"), encoding="utf-8")

    audit = world.run("audit", "--ci")

    output = audit.stdout + audit.stderr
    assert audit.returncode == 1, output
    assert f"modified: {world.config}" in output
    assert f"{world.record} (record {state}: " in output


def test_a_lost_record_does_not_hide_a_settings_file_that_is_not_json(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(tmp_path, apm_binary_path, "claude")
    world.lose_record("missing")
    (world.root / world.config).write_text("{broken", encoding="utf-8")

    audit = world.run("audit", "--ci")

    output = audit.stdout + audit.stderr
    assert audit.returncode == 1, output
    assert f"modified: {world.config}" in output
    assert _drift(world)[world.config] == "modified"


def test_a_lost_record_git_does_not_track_still_fails_the_audit(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(tmp_path, apm_binary_path, "claude")
    ignore = world.root / ".gitignore"
    ignore.write_text(f"apm_modules/\n{world.record}\n", encoding="utf-8")
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
    git = ApmLifecycleRunner(("git",))
    for args in (("init", "-q"), ("add", "-A"), (*identity, "commit", "-qm", "init")):
        done = git.run(args, cwd=world.root, env=world.env)
        assert done.returncode == 0, done.stderr
    world.lose_record("missing")

    assert _drift(world) == {world.record: "unintegrated"}
