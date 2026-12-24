"""APMLifecycle: ``apm deps list`` shows the targets a native plugin is enabled in (#7418).

PROMISE: deps list reports, per installed package, the targets the lock records
for it; a package installed whole as a native plugin is recorded by its
``native_plugin`` row, not by ``deployments`` rows (source:
src/apm_cli/commands/deps/_inventory.py, issue #7418).
CELL: OP=install,deps-list SRC=local(packed bundle) PRIM=skill+hook+mcp
SCOPE=project|user TGT=claude(explicit|detected) ROUTE=native-whole POLICY=on
CELL: OP=install,deps-list SRC=local PRIM=mcp-only SCOPE=project TGT=claude (unresolvable)

Before the fix the row's Targets cell read ``unknown`` and the legend said none
could be attributed, although install had enabled the plugin for Claude; a row
whose targets cannot be resolved did not say why.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import yaml

from apm_cli.utils.yaml_io import dump_yaml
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
_HEADER = ["Package", "Version", "Source", "Prompts", "Instructions", "Agents", "Skills"]
_HEADER += ["Hooks", "MCPs", "Targets"]
_POLICY = {
    "name": "org-policy",
    "version": "1.0.0",
    "enforcement": "block",
    "dependencies": {"deny": ["blocked-org/**"]},
}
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


def _table_rows(stdout: str) -> dict[str, list[str]]:
    """Every rendered table row, keyed by its first cell."""
    rows: dict[str, list[str]] = {}
    last: list[str] = []
    for line in stdout.splitlines():
        if line.startswith("|") and not line.startswith("|-"):
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            if cells[0] or not last:
                last = rows[cells[0]] = cells
            else:  # a wrapped cell continues on the next rendered line
                last[:] = [f"{a} {b}".strip() for a, b in zip(last, cells, strict=True)]
    return rows


def _other_lines(stdout: str) -> list[str]:
    """Every non-empty line outside the table frame."""
    return [line.strip() for line in stdout.splitlines() if line.strip() and line[0] not in "+|"]


def _policy_args(scope_args: tuple[str, ...], policy: Path) -> tuple[str, ...]:
    """Policy stays on: an explicit org policy at project scope (``--policy`` is
    project-only), the default discovery at user scope; never ``--no-policy``."""
    return scope_args if scope_args else ("--policy", str(policy))


def _world(tmp_path: Path, apm_binary_path: Path):
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)

    def apm(cwd: Path, *args: str) -> CommandResult:
        result = runner.run(args, cwd=cwd, env=env)
        _assert_output_oracles(result)
        return result

    policy = isolated.work_root / "apm-policy.yml"
    dump_yaml(_POLICY, policy)
    return isolated, apm, policy


@pytest.mark.parametrize("declared", [True, False], ids=["explicit", "detected"])
@pytest.mark.parametrize("scope", ["project", "user"])
def test_deps_list_shows_the_targets_a_native_plugin_is_enabled_in(
    tmp_path: Path, apm_binary_path: Path, scope: str, declared: bool
) -> None:
    isolated, apm, policy = _world(tmp_path, apm_binary_path)
    producer = isolated.work_root / "producer"
    _write_producer(producer)
    packed = apm(producer, "pack")
    assert packed.returncode == 0, _evidence(packed)
    bundle = producer / "build" / _BUNDLE
    assert (bundle / "plugin.json").is_file(), _evidence(packed)

    user = scope == "user"
    if user:
        cwd = isolated.home
        apm_dir = cwd / ".apm"
        dependency = bundle.as_posix()
        scope_args: tuple[str, ...] = ("-g",)
    else:
        cwd = isolated.work_root / "consumer"
        apm_dir = cwd
        dependency = f"../producer/build/{_BUNDLE}"
        scope_args = ()
    apm_dir.mkdir(parents=True, exist_ok=True)
    (cwd / ".claude").mkdir(parents=True, exist_ok=True)  # the harness detection finds
    targets_line = f"targets: [{_TARGET}]\n" if declared else ""
    (apm_dir / "apm.yml").write_text(
        f"name: cons\nversion: 1.0.0\n{targets_line}dependencies:\n  apm:\n    - {dependency}\n",
        encoding="utf-8",
    )

    installed = apm(cwd, "install", *_policy_args(scope_args, policy))
    assert installed.returncode == 0, _evidence(installed)

    # GIVEN: install routed the bundle whole as a native plugin enabled for Claude.
    lock = yaml.safe_load((apm_dir / "apm.lock.yaml").read_text(encoding="utf-8"))
    (row,) = [dep for dep in lock["dependencies"] if dep["repo_url"].endswith(_BUNDLE)]
    assert row["native_declared"] == [_TARGET], row
    # The recorded targets: the harness the plugin is enabled in, plus every runtime
    # install wrote the plugin's server for loose (detection may find more harnesses).
    written = {
        record["runtime"]
        for record in lock.get("deployments") or []
        if record["target"] == "mcp" and record["value"] == "echo-srv"
    }
    recorded = sorted({_TARGET, *written})
    if declared:
        assert recorded == [_TARGET], lock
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

    # THEN: the row names the target install enabled; every other cell and line is
    # what main prints for this world.
    assert listed.returncode == 0, _evidence(listed)
    rows = _table_rows(listed.stdout)
    assert rows == {
        "Package": _HEADER,
        f"_local/{_BUNDLE}": [
            f"_local/{_BUNDLE}",
            "1.0.0",
            "local",
            "-",
            "-",
            "-",
            "2",
            "1",
            "1",
            ", ".join(recorded),
        ],
    }, _evidence(listed)
    title = "APM Dependencies (Global)" if user else "APM Dependencies (Project)"
    assert _other_lines(listed.stdout) == [
        title,
        "[i] 1 native plugin(s) activated from .agents/plugins: producer",
    ], _evidence(listed)
    assert "unknown" not in listed.stdout, _evidence(listed)
    assert as_json.returncode == 0, _evidence(as_json)
    (listed_scope,) = json.loads(as_json.stdout)["data"]["scopes"]
    (package,) = [pkg for pkg in listed_scope["packages"] if pkg["name"].endswith(_BUNDLE)]
    assert package["mcp_servers"] == 1, package
    assert package["targets"] == {"evidence": "known", "names": recorded, "notes": []}, package

    # I5: deps list is read-only in both roots.
    assert_snapshot_set_unchanged(before, ArtifactSnapshotSet.capture(roots))


@pytest.mark.parametrize("scope", ["project", "user"])
def test_deps_list_names_the_targets_an_mcp_only_package_was_written_for(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    isolated, apm, policy = _world(tmp_path, apm_binary_path)
    server = isolated.work_root / "mcponly"
    server.mkdir()
    (server / "apm.yml").write_text(_PRODUCER_MANIFEST.replace("producer", "mcponly"), "utf-8")
    user = scope == "user"
    cwd = isolated.home if user else isolated.work_root / "consumer"
    apm_dir = cwd / ".apm" if user else cwd
    scope_args: tuple[str, ...] = ("-g",) if user else ()
    apm_dir.mkdir(parents=True, exist_ok=True)
    (cwd / ".claude").mkdir(parents=True, exist_ok=True)
    dependency = server.as_posix() if user else "../mcponly"
    (apm_dir / "apm.yml").write_text(
        f"name: cons\nversion: 1.0.0\ntargets: [{_TARGET}]\n"
        f"dependencies:\n  apm:\n    - {dependency}\n",
        encoding="utf-8",
    )
    installed = apm(cwd, "install", *_policy_args(scope_args, policy))
    assert installed.returncode == 0, _evidence(installed)

    # GIVEN: the server is written for Claude and recorded for the whole scope, with
    # the package that declared it in mcp_config_provenance.
    lock = yaml.safe_load((apm_dir / "apm.lock.yaml").read_text(encoding="utf-8"))
    (record,) = [row for row in lock["deployments"] if row["value"] == "echo-srv"]
    assert (record["target"], record["runtime"], record["owners"]) == ("mcp", "claude", ["."])
    assert lock["mcp_config_provenance"] == {"echo-srv": "mcponly"}, lock
    roots = {"home": isolated.home} if user else {"home": isolated.home, "project": cwd}
    before = ArtifactSnapshotSet.capture(roots)

    listed = apm(cwd, "deps", "list", *scope_args)
    as_json = apm(cwd, "deps", "list", *scope_args, "-f", "json")

    # THEN: the row names the target its server was written for.
    assert listed.returncode == 0, _evidence(listed)
    assert _table_rows(listed.stdout)["_local/mcponly"] == [
        "_local/mcponly",
        "1.0.0",
        "local",
        "-",
        "-",
        "-",
        "-",
        "-",
        "1",
        _TARGET,
    ], _evidence(listed)
    title = "APM Dependencies (Global)" if user else "APM Dependencies (Project)"
    assert _other_lines(listed.stdout) == [title], _evidence(listed)
    (listed_scope,) = json.loads(as_json.stdout)["data"]["scopes"]
    (package,) = listed_scope["packages"]
    assert package["targets"] == {"evidence": "known", "names": [_TARGET], "notes": []}, package
    assert_snapshot_set_unchanged(before, ArtifactSnapshotSet.capture(roots))


def test_a_row_whose_targets_cannot_be_resolved_says_why(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    isolated, apm, policy = _world(tmp_path, apm_binary_path)
    package = isolated.work_root / "skilly"
    skill = package / ".apm" / "skills" / "s0" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: s0\ndescription: d\n---\nBody\n", encoding="utf-8")
    (package / "apm.yml").write_text("name: skilly\nversion: 1.0.0\n", encoding="utf-8")
    cwd = isolated.work_root / "consumer"
    cwd.mkdir()
    (cwd / "apm.yml").write_text(
        f"name: cons\nversion: 1.0.0\ntargets: [{_TARGET}]\n"
        "dependencies:\n  apm:\n    - ../skilly\n",
        encoding="utf-8",
    )
    installed = apm(cwd, "install", "--policy", str(policy))
    assert installed.returncode == 0, _evidence(installed)

    # GIVEN: the lockfile an older APM wrote: deployed_files, no deployment records.
    lock_path = cwd / "apm.lock.yaml"
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    assert lock.pop("deployments"), lock
    dump_yaml(lock, lock_path)
    roots = {"home": isolated.home, "project": cwd}
    before = ArtifactSnapshotSet.capture(roots)

    listed = apm(cwd, "deps", "list")
    as_json = apm(cwd, "deps", "list", "-f", "json")

    # THEN: the row reads unknown and one line says why, for that row.
    assert listed.returncode == 0, _evidence(listed)
    assert _table_rows(listed.stdout)["_local/skilly"] == [
        "_local/skilly",
        "1.0.0",
        "local",
        "-",
        "-",
        "-",
        "1",
        "-",
        "0",
        "unknown",
    ], _evidence(listed)
    assert _other_lines(listed.stdout) == [
        "APM Dependencies (Project)",
        "Targets for _local/skilly are unknown: apm.lock.yaml records no deployment for it.",
    ], _evidence(listed)
    (listed_scope,) = json.loads(as_json.stdout)["data"]["scopes"]
    (row,) = listed_scope["packages"]
    assert row["targets"] == {"evidence": "unavailable", "names": [], "notes": ["unrecorded"]}
    assert_snapshot_set_unchanged(before, ArtifactSnapshotSet.capture(roots))


def test_deps_list_names_an_mcp_only_destination(tmp_path: Path, apm_binary_path: Path) -> None:
    isolated, apm, policy = _world(tmp_path, apm_binary_path)
    server = isolated.work_root / "mcponly"
    server.mkdir()
    (server / "apm.yml").write_text(_PRODUCER_MANIFEST.replace("producer", "mcponly"), "utf-8")
    cwd = isolated.work_root / "consumer"
    cwd.mkdir()
    (cwd / "apm.yml").write_text(
        "name: cons\nversion: 1.0.0\ntargets: [copilot]\ndependencies:\n  apm:\n    - ../mcponly\n",
        encoding="utf-8",
    )
    # GIVEN: the server written only for IntelliJ, an MCP-only destination.
    installed = apm(cwd, "install", "--runtime", "intellij", "--policy", str(policy))
    assert installed.returncode == 0, _evidence(installed)
    lock = yaml.safe_load((cwd / "apm.lock.yaml").read_text(encoding="utf-8"))
    runtimes = {row["runtime"] for row in lock["deployments"] if row["value"] == "echo-srv"}
    assert runtimes == {"intellij"}, lock
    roots = {"home": isolated.home, "project": cwd}
    before = ArtifactSnapshotSet.capture(roots)

    listed = apm(cwd, "deps", "list")
    as_json = apm(cwd, "deps", "list", "-f", "json")

    assert listed.returncode == 0, _evidence(listed)
    row = _table_rows(listed.stdout)["_local/mcponly"]
    assert row[-1] == "intellij", _evidence(listed)
    assert _other_lines(listed.stdout) == ["APM Dependencies (Project)"], _evidence(listed)
    (listed_scope,) = json.loads(as_json.stdout)["data"]["scopes"]
    (package,) = listed_scope["packages"]
    assert package["targets"] == {"evidence": "known", "names": ["intellij"], "notes": []}
    assert_snapshot_set_unchanged(before, ArtifactSnapshotSet.capture(roots))
