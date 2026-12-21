"""APMLifecycle: ``apm update -g`` honours the parking install decided (#7419).

PROMISE: install and update reach one outcome for the same state; a parked
plugin contributes nothing, its MCP server included (source: issue #7419,
claude_plugins/admission.native_service_runtimes).
CELL: OP=install-g,update-g-y SRC=local(packed bundle) PRIM=skill+hook+mcp
SCOPE=user TGT=claude ROUTE=native-parked(skills selection) | loose control

Before the fix ``install -g`` withheld the parked plugin's ``echo-srv`` while
``update -g -y`` wrote it into ``~/.claude.json``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.artifact_snapshot import ArtifactSnapshotSet
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-outcome.status_matches_state", "P-INV-I5"),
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
# What update writes beside install's state whatever it reconciles: the rollback
# copy of the manifest and lock (#6330).
_UPDATE_BOOKKEEPING = (".apm/previous/apm.lock.yaml", ".apm/previous/apm.yml")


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


def _claude_servers(home: Path) -> set[str]:
    config = home / ".claude.json"
    if not config.exists():
        return set()
    return set(json.loads(config.read_text(encoding="utf-8")).get("mcpServers") or {})


def _changed(before: ArtifactSnapshotSet, after: ArtifactSnapshotSet) -> set[str]:
    diff = before.snapshot("home").diff(after.snapshot("home"))
    return set(diff.added | diff.removed | diff.changed)


@pytest.mark.parametrize("parked", [True, False], ids=["parked-plugin", "loose-control"])
def test_update_reaches_the_outcome_install_reached_for_the_plugin_mcp_server(
    tmp_path: Path, apm_binary_path: Path, parked: bool
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    home = isolated.home

    def apm(cwd: Path, *args: str) -> CommandResult:
        result = runner.run(args, cwd=cwd, env=env)
        _assert_output_oracles(result)
        return result

    producer = isolated.work_root / "producer"
    _write_producer(producer)
    packed = apm(producer, "pack")
    assert packed.returncode == 0, _evidence(packed)
    # Parked: the packed plugin with a skills selection Claude cannot honour.
    # Control: the same package from source, deployed loose.
    source = producer / "build" / "producer-1.0.0" if parked else producer
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    (home / ".apm").mkdir(parents=True, exist_ok=True)
    (home / ".apm" / "apm.yml").write_text(
        "name: user\nversion: 1.0.0\ntargets: [claude]\n"
        f"dependencies:\n  apm:\n    - path: {source.as_posix()}\n      skills: ['*']\n",
        encoding="utf-8",
    )

    # GIVEN: install -g, run until converged; policy stays on (no --no-policy).
    installed = apm(home, "install", "-g")
    assert installed.returncode == 0, _evidence(installed)
    assert ("Parked native plugin" in installed.stdout + installed.stderr) is parked, _evidence(
        installed
    )
    again = apm(home, "install", "-g")
    assert again.returncode == 0, _evidence(again)
    after_install = ArtifactSnapshotSet.capture({"home": home})
    expected = set() if parked else {_SERVER}
    assert _claude_servers(home) == expected, _evidence(installed)

    # WHEN: update -g -y with nothing upstream to change.
    updated = apm(home, "update", "-g", "-y")
    assert updated.returncode == 0, _evidence(updated)
    after_update = ArtifactSnapshotSet.capture({"home": home})

    # THEN: update reached install's outcome: the parked server is still not written,
    # the control's is still written, and nothing outside update's bookkeeping changed.
    assert _claude_servers(home) == expected, _evidence(updated)
    if parked:
        assert not (home / ".claude.json").exists(), _evidence(updated)
    assert _changed(after_install, after_update) <= set(_UPDATE_BOOKKEEPING), _evidence(updated)


def test_project_update_keeps_the_loose_plugin_server_install_wrote(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: at project scope the same recipe deploys loose, so install, a
    reinstall and update all leave ``.mcp.json`` byte-equal (as on main)."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)

    def apm(cwd: Path, *args: str) -> CommandResult:
        result = runner.run(args, cwd=cwd, env=env)
        _assert_output_oracles(result)
        return result

    producer = isolated.work_root / "producer"
    _write_producer(producer)
    assert apm(producer, "pack").returncode == 0
    project = isolated.work_root / "consumer"
    (project / ".claude").mkdir(parents=True)
    (project / "apm.yml").write_text(
        "name: cons\nversion: 1.0.0\ntargets: [claude]\n"
        "dependencies:\n  apm:\n    - path: ../producer/build/producer-1.0.0\n"
        "      skills: ['*']\n",
        encoding="utf-8",
    )
    config = project / ".mcp.json"

    installed = apm(project, "install")
    assert installed.returncode == 0, _evidence(installed)
    assert "Parked native plugin" not in installed.stdout + installed.stderr, _evidence(installed)
    written = config.read_bytes()
    assert set(json.loads(written)["mcpServers"]) == {_SERVER}, _evidence(installed)

    again = apm(project, "install")
    assert again.returncode == 0, _evidence(again)
    assert config.read_bytes() == written, _evidence(again)
    updated = apm(project, "update", "-y")
    assert updated.returncode == 0, _evidence(updated)
    assert config.read_bytes() == written, _evidence(updated)
