"""`apm init` adopts the plugins and MCP servers that harness settings declare (#5478).

Promise (record on #5478): `apm init --discover` reports each plugin
(`enabledPlugins` with `extraKnownMarketplaces`) and MCP server a harness
settings file declares, through the readers `apm list` uses, with its source
and ref when known; `--apply` records them in apm.yml and never edits the
native settings; an unresolvable plugin is reported with a reason and not
recorded; declining the prompt writes nothing; a re-run is a no-op; after
`apm install`, `apm list` shows them as managed with no init hint. Project
scope and `-g`, for Claude Code and Copilot.

Cell: OP=init-discover|init-apply|install|list SRC=harness-settings
PRIM=plugin|mcp SCOPE=project|user TGT=claude|copilot. Owner: adopt/discovery.py
(report), adopt/materialize.py (apply), lens readers (sources and records).
"""

from __future__ import annotations

import json
import os
import pty
import select
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.artifact_snapshot import ArtifactSnapshot, ArtifactSnapshotSet
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
    pytest.mark.requires_e2e_mode,
    pytest.mark.promise("P-LAW-outcome.init_asks_never_guesses"),
]

_MARKET = "acme"
_PLUGIN = "tools"
_SERVER = "fs"
_SERVER_ENTRY = {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "."]}

# (harness, scope) -> (settings file, MCP file, MCP root key), relative to the
# project (project scope) or HOME (user scope): the files the lens readers read.
_FILES = {
    ("claude", "project"): (".claude/settings.json", ".mcp.json"),
    ("claude", "user"): (".claude/settings.json", ".claude.json"),
    ("copilot", "project"): (".github/copilot/settings.json", ".github/mcp.json"),
    ("copilot", "user"): (".copilot/settings.json", ".copilot/mcp-config.json"),
}
_CELLS = sorted(_FILES)


@dataclass(frozen=True)
class _World:
    isolated: IsolatedApmEnvironment
    project: Path
    base: Path  # project or HOME
    settings: Path
    mcp: Path
    runner: ApmLifecycleRunner
    user: bool

    def run(self, *args: str, phase: str, ok: bool = True) -> CommandResult:
        argv = (*args, "--global") if self.user and args[0] in ("init", "install") else args
        result = self.runner.run(
            argv,
            scenario_id=f"adopt-{phase}",
            cwd=self.project,
            env=self.isolated.subprocess_env(),
        )
        if ok:
            assert result.returncode == 0, f"{phase}\n{result.stdout}\n{result.stderr}"
        for stream in (result.stdout, result.stderr):
            assert stream.isascii(), stream  # I6
        return result

    def artifacts(self) -> ArtifactSnapshotSet:
        return ArtifactSnapshotSet.capture({"project": self.project, "home": self.isolated.home})

    def manifest(self) -> Path:
        return (self.isolated.home / ".apm" if self.user else self.project) / "apm.yml"

    def dependencies(self) -> dict:
        """The manifest's dependencies; none when apply wrote no manifest."""
        path = self.manifest()
        return ((load_yaml(path) or {}).get("dependencies") or {}) if path.exists() else {}


def _world(
    tmp_path: Path, apm_binary_path: Path, cell: tuple[str, str], *, plugins: dict
) -> _World:
    harness, scope = cell
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    project = isolated.work_root / "project"
    project.mkdir(parents=True)
    (project / "apm.yml").write_text(
        f"name: project\nversion: 1.0.0\ntargets: [{harness}]\n", encoding="ascii"
    )
    base = isolated.home if scope == "user" else project
    settings_rel, mcp_rel = _FILES[cell]
    settings, mcp = base / settings_rel, base / mcp_rel
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(
        json.dumps(
            {
                "enabledPlugins": plugins,
                "extraKnownMarketplaces": {
                    _MARKET: {"source": {"source": "github", "repo": "acme/marketplace"}}
                },
            },
            indent=2,
        )
        + "\n",
        encoding="ascii",
    )
    mcp.parent.mkdir(parents=True, exist_ok=True)
    mcp.write_text(json.dumps({"mcpServers": {_SERVER: _SERVER_ENTRY}}, indent=2) + "\n")
    return _World(
        isolated,
        project,
        base,
        settings,
        mcp,
        ApmLifecycleRunner((str(apm_binary_path),)),
        scope == "user",
    )


def _changed(before: ArtifactSnapshotSet, after: ArtifactSnapshotSet) -> set[str]:
    """Paths added, removed or changed, minus the lifecycle lock files a write path takes."""
    found: set[str] = set()
    for root_id, snapshot in before.snapshots:
        delta = snapshot.diff(after.snapshot(root_id))
        for path in delta.added | delta.removed | delta.changed:
            if not (path.endswith(".apm-lifecycle.lock") or path == ".apm-local"):
                found.add(f"{root_id}:{path}")
    return found


def _findings(result: CommandResult, kind: str) -> dict[str, dict]:
    report = json.loads(result.stdout)
    return {f.get("name"): f for f in report["findings"] if f.get("kind") == kind}


@pytest.mark.parametrize("cell", _CELLS, ids=[f"{h}-{s}" for h, s in _CELLS])
def test_discover_reports_declared_plugins_and_mcp_servers_with_their_source(
    tmp_path: Path, apm_binary_path: Path, cell: tuple[str, str]
) -> None:
    world = _world(tmp_path, apm_binary_path, cell, plugins={f"{_PLUGIN}@{_MARKET}": True})
    before = world.artifacts()

    result = world.run("init", "--discover", "--format", "json", phase="discover")

    plugin = _findings(result, "plugin").get(_PLUGIN)
    assert plugin is not None, result.stdout
    assert plugin["status"] == "supported", plugin
    assert plugin["source"] == f"{_MARKET} (acme/marketplace)", plugin
    assert plugin["harness"] == cell[0], plugin
    server = _findings(result, "mcp").get(_SERVER)
    assert server is not None, result.stdout
    assert server["status"] == "supported", server
    assert server["source"] == world.mcp.relative_to(world.base).as_posix(), server
    assert _changed(before, world.artifacts()) == set(), "discovery writes nothing"  # I5


@pytest.mark.parametrize("cell", _CELLS, ids=[f"{h}-{s}" for h, s in _CELLS])
def test_apply_records_them_and_leaves_native_settings_untouched(
    tmp_path: Path, apm_binary_path: Path, cell: tuple[str, str]
) -> None:
    world = _world(tmp_path, apm_binary_path, cell, plugins={f"{_PLUGIN}@{_MARKET}": True})
    native = (ArtifactSnapshot.capture(world.settings), ArtifactSnapshot.capture(world.mcp))

    world.run("init", "--discover", "--apply", "--yes", phase="apply")

    deps = world.dependencies()
    assert f"{_PLUGIN}@{_MARKET}" in [str(entry) for entry in deps.get("apm") or []], deps
    servers = [e.get("name") if isinstance(e, dict) else e for e in deps.get("mcp") or []]
    assert _SERVER in servers, deps
    for snapshot, path in zip(native, (world.settings, world.mcp), strict=True):
        delta = snapshot.diff(ArtifactSnapshot.capture(path))
        assert not (delta.added or delta.removed or delta.changed), f"{path} bytes changed"

    converged = world.artifacts()
    world.run("init", "--discover", "--apply", "--yes", phase="reapply")
    assert _changed(converged, world.artifacts()) == set(), "a re-run is a no-op"  # I2


def test_an_unresolvable_plugin_is_reported_with_its_reason_and_not_recorded(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(
        tmp_path,
        apm_binary_path,
        ("claude", "project"),
        plugins={f"{_PLUGIN}@{_MARKET}": True, "orphan@nowhere": True},
    )

    report = world.run("init", "--discover", "--format", "json", phase="discover")
    orphan = _findings(report, "plugin").get("orphan")
    assert orphan is not None, report.stdout
    assert orphan["status"] == "unresolvable", orphan
    assert "nowhere" in orphan["reason"], orphan

    world.run("init", "--discover", "--apply", "--yes", phase="apply")
    recorded = [str(e) for e in world.dependencies().get("apm") or []]
    assert f"{_PLUGIN}@{_MARKET}" in recorded, recorded
    assert not any("orphan" in entry for entry in recorded), recorded


def test_declining_the_adoption_prompt_writes_nothing(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(
        tmp_path, apm_binary_path, ("claude", "project"), plugins={f"{_PLUGIN}@{_MARKET}": True}
    )
    before = world.artifacts()
    env = {k: v for k, v in world.isolated.subprocess_env().items() if k not in ("CI",)}
    env.pop("APM_NON_INTERACTIVE", None)
    main, child = pty.openpty()
    proc = subprocess.Popen(
        [str(apm_binary_path), "init", "--discover", "--apply"],
        cwd=world.project,
        env=env,
        stdin=child,
        stdout=child,
        stderr=child,
    )
    os.close(child)
    transcript, deadline, answered = b"", time.monotonic() + 60, False
    while proc.poll() is None and time.monotonic() < deadline:
        ready, _, _ = select.select([main], [], [], 0.5)
        if ready:
            try:
                transcript += os.read(main, 4096)
            except OSError:
                break
        if not answered and b"[y/N]" in transcript:
            os.write(main, b"n\n")
            answered = True
    proc.wait(timeout=30)
    os.close(main)

    assert answered, transcript.decode("ascii", "replace")
    assert b"tools" in transcript, "the prompt shows what it would adopt first"
    assert proc.returncode != 0
    assert _changed(before, world.artifacts()) == set(), "declining writes nothing"  # I5, I7


@pytest.mark.parametrize("scope", ["project", "user"])
def test_list_shows_adopted_mcp_servers_as_managed_without_an_init_hint(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    world = _world(tmp_path, apm_binary_path, ("claude", scope), plugins={})
    world.run("init", "--discover", "--apply", "--yes", phase="apply")
    world.run("install", "--no-policy", phase="install")

    listed = world.run("list", "--format", "json", phase="list")
    items = [i for i in json.loads(listed.stdout)["items"] if i.get("name") == _SERVER]
    assert items, listed.stdout
    assert all(str(i["source"]["layer"]).startswith("apm-") for i in items), items
    text = world.run("list", phase="list-text")
    assert "apm init --discover" not in text.stdout + text.stderr
