"""APMLifecycle: ``apm deps list`` shows the targets a native plugin is enabled in (#7418).

PROMISE: deps list reports, per installed package, the targets the lock records
for it; a package installed whole as a native plugin is recorded by its
``native_plugin`` row, not by ``deployments`` rows (source:
src/apm_cli/commands/deps/_inventory.py, issue #7418).
CELL: OP=install,deps-list SRC=local(packed bundle) PRIM=skill+hook+mcp
SCOPE=project|user TGT=claude ROUTE=native-whole

Before the fix the row's Targets cell read ``unknown`` and the legend said none
could be attributed, although install had enabled the plugin for Claude.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import yaml

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.artifact_snapshot import ArtifactSnapshotSet, assert_snapshot_set_unchanged
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-outcome.status_matches_state", "P-INV-I5"),
]

_TARGET = "claude"
_BUNDLE = "producer-1.0.0"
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


def _targets_cell(stdout: str) -> str:
    rows = [line for line in stdout.splitlines() if _BUNDLE in line and line.startswith("|")]
    assert len(rows) == 1, stdout
    return rows[0].strip("|").split("|")[-1].strip()


@pytest.mark.parametrize("scope", ["project", "user"])
def test_deps_list_shows_the_targets_a_native_plugin_is_enabled_in(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)

    def apm(cwd: Path, *args: str) -> CommandResult:
        result = runner.run(args, cwd=cwd, env=env)
        _assert_output_oracles(result)
        return result

    producer = isolated.work_root / "producer"
    _write_producer(producer)
    packed = apm(producer, "pack")
    assert packed.returncode == 0, _evidence(packed)
    bundle = producer / "build" / _BUNDLE
    assert (bundle / "plugin.json").is_file(), _evidence(packed)

    user = scope == "user"
    if user:
        cwd = isolated.home
        (cwd / ".claude").mkdir(parents=True, exist_ok=True)
        apm_dir = cwd / ".apm"
        apm_dir.mkdir(parents=True, exist_ok=True)
        dependency = bundle.as_posix()
        scope_args: tuple[str, ...] = ("-g",)
    else:
        cwd = isolated.work_root / "consumer"
        apm_dir = cwd
        apm_dir.mkdir()
        dependency = f"../producer/build/{_BUNDLE}"
        scope_args = ()
    (apm_dir / "apm.yml").write_text(
        f"name: cons\nversion: 1.0.0\ntargets: [{_TARGET}]\n"
        f"dependencies:\n  apm:\n    - {dependency}\n",
        encoding="utf-8",
    )

    installed = apm(cwd, "install", *scope_args)
    assert installed.returncode == 0, _evidence(installed)

    # GIVEN: install routed the bundle whole as a native plugin enabled for Claude.
    lock = yaml.safe_load((apm_dir / "apm.lock.yaml").read_text(encoding="utf-8"))
    (row,) = [dep for dep in lock["dependencies"] if dep["repo_url"].endswith(_BUNDLE)]
    assert row["native_declared"] == [_TARGET], row
    plugin_root = (isolated.home if user else cwd) / row["native_plugin"]["root"]
    assert (plugin_root / ".mcp.json").is_file(), row  # the plugin carries its MCP server
    assert not [record for record in lock.get("deployments") or [] if "producer" in str(record)]

    roots = {"home": isolated.home}
    if not user:
        roots["project"] = cwd
    before = ArtifactSnapshotSet.capture(roots)

    # WHEN: the read-only inventory runs, as text and as JSON.
    listed = apm(cwd, "deps", "list", *scope_args)
    as_json = apm(cwd, "deps", "list", *scope_args, "-f", "json")

    # THEN: the row names the target install enabled; nothing reads "unknown".
    assert listed.returncode == 0, _evidence(listed)
    assert _targets_cell(listed.stdout) == _TARGET, _evidence(listed)
    assert "unknown" not in listed.stdout, _evidence(listed)
    assert "can't be attributed" not in listed.stdout, _evidence(listed)
    assert as_json.returncode == 0, _evidence(as_json)
    (listed_scope,) = json.loads(as_json.stdout)["data"]["scopes"]
    (package,) = [pkg for pkg in listed_scope["packages"] if pkg["name"].endswith(_BUNDLE)]
    assert package["mcp_servers"] == 1, package
    assert package["targets"] == {"evidence": "known", "names": [_TARGET], "notes": []}, package

    # I5: deps list is read-only in both roots.
    assert_snapshot_set_unchanged(before, ArtifactSnapshotSet.capture(roots))
