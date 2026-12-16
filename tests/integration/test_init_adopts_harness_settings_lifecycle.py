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

import dataclasses
import json
import os
import select
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockFile
from apm_cli.install.verdict_record import KEY_FILE, RECORDS_DIR
from apm_cli.lens.ci_scope import CI_ENV_VARS
from apm_cli.utils.yaml_io import load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.artifact_snapshot import ArtifactSnapshot, ArtifactSnapshotSet
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_marketplace import local_catalog_env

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
_MARKET_REF = "v1"  # the ref the settings' marketplace source names
_TAG = "v1.0.0"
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
    env: dict | None = None

    def run(self, *args: str, phase: str, ok: bool = True) -> CommandResult:
        argv = (*args, "--global") if self.user and args[0] in ("init", "install") else args
        result = self.runner.run(
            argv,
            scenario_id=f"adopt-{phase}",
            cwd=self.project,
            env=self.env or self.isolated.subprocess_env(),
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
                    _MARKET: {
                        "source": {
                            "source": "github",
                            "repo": "acme/marketplace",
                            "ref": _MARKET_REF,
                        }
                    }
                },
            },
            indent=2,
        )
        + "\n",
        encoding="ascii",
    )
    mcp.parent.mkdir(parents=True, exist_ok=True)
    entry = _SERVER_ENTRY
    if cell == ("copilot", "user"):
        # The shape `copilot mcp add` writes to ~/.copilot/mcp-config.json:
        # https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-mcp-servers
        entry = {"type": "local", **_SERVER_ENTRY, "env": {}, "tools": ["*"]}
    mcp.write_text(json.dumps({"mcpServers": {_SERVER: entry}}, indent=2) + "\n")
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
    """Paths added, removed or changed, minus the lifecycle lock files a write path takes
    and the verified no-op record install keeps in APM home (#4977)."""
    found: set[str] = set()
    for root_id, snapshot in before.snapshots:
        delta = snapshot.diff(after.snapshot(root_id))
        for path in delta.added | delta.removed | delta.changed:
            if not (
                path.endswith(".apm-lifecycle.lock")
                or path == ".apm-local"
                or path.split("/")[:2] in ([".apm", RECORDS_DIR], [".apm", KEY_FILE])
            ):
                found.add(f"{root_id}:{path}")
    return found


def _plugin_refs(deps: dict) -> list[str]:
    """The ``name@marketplace`` of each marketplace plugin in dependencies.apm."""
    return [
        f"{entry['name']}@{entry['marketplace']}"
        for entry in deps.get("apm") or []
        if isinstance(entry, dict) and "marketplace" in entry
    ]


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
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["applied"] is False, report

    plugin = _findings(result, "plugin").get(_PLUGIN)
    assert plugin is not None, result.stdout
    assert plugin["status"] == "supported", plugin
    assert plugin["source"] == f"{_MARKET} (acme/marketplace)", plugin
    assert plugin["harness"] == cell[0], plugin
    assert plugin["ref"] == _MARKET_REF, plugin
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
    assert f"{_PLUGIN}@{_MARKET}" in _plugin_refs(deps), deps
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
    assert report.returncode == 0, report.stderr  # QL (b): an unresolvable item never fails the run
    assert json.loads(report.stdout)["applied"] is False
    orphan = _findings(report, "plugin").get("orphan")
    assert orphan is not None, report.stdout
    assert orphan["status"] == "unresolvable", orphan
    assert "nowhere" in orphan["reason"], orphan

    world.run("init", "--discover", "--apply", "--yes", phase="apply")
    recorded = _plugin_refs(world.dependencies())
    assert f"{_PLUGIN}@{_MARKET}" in recorded, recorded
    assert not any("orphan" in entry for entry in recorded), recorded


def test_declining_the_adoption_prompt_writes_nothing(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    pty = pytest.importorskip("pty")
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


def _outside_ci(world: _World) -> _World:
    """``apm list`` reads only the project scope under CI; the user-scope cells list both."""
    env = {k: v for k, v in world.isolated.subprocess_env().items() if k not in CI_ENV_VARS}
    return dataclasses.replace(world, env=env)


@pytest.mark.parametrize("scope", ["project", "user"])
def test_list_shows_an_adopted_mcp_server_as_declared_and_still_the_users(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """QL ruling A: install never takes over the identical native entry, so apm list names
    the declaration and leaves the entry the user's, with no init hint (#5478)."""
    world = _outside_ci(_world(tmp_path, apm_binary_path, ("claude", scope), plugins={}))
    world.run("init", "--discover", "--apply", "--yes", phase="apply")
    world.run("install", phase="install")

    listed = world.run("list", "--format", "json", phase="list")
    native = os.path.realpath(world.mcp)
    items = [
        i
        for i in json.loads(listed.stdout)["items"]
        if i.get("kind") == "mcp"
        and i.get("name") == _SERVER
        and any(os.path.realpath(loc["path"]) == native for loc in i["locations"])
    ]
    assert len(items) == 1, listed.stdout
    (item,) = items
    assert item["source"]["layer"] not in ("apm-project", "apm-user"), item
    assert item["source"]["declared_in"] == ("~/.apm/apm.yml" if scope == "user" else "apm.yml"), (
        item
    )
    (location,) = item["locations"]
    assert location["status"] == "untracked", item
    assert location["package"] is None, item
    text = world.run("list", phase="list-text")
    lines = [line.strip() for line in text.stdout.splitlines()]
    assert any(line.endswith("declared and locked; the entry stays yours") for line in lines), (
        text.stdout
    )
    assert "apm init --discover" not in text.stdout + text.stderr


def _apply_then_install(world: _World, *, native: dict | None = None) -> CommandResult:
    """Adopt the server, optionally rewrite the native entry, then install."""
    world.run("init", "--discover", "--apply", "--yes", phase="apply")
    if native is not None:
        world.mcp.write_text(json.dumps({"mcpServers": {_SERVER: native}}, indent=2) + "\n")
    return world.run("install", phase="install", ok=False)


def test_install_leaves_the_identical_adopted_entry_the_users(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Claude runs a command entry without ``type`` over stdio: the adopted entry is the
    connection APM renders, so install succeeds without a write or a receipt (#5478)."""
    world = _world(tmp_path, apm_binary_path, ("claude", "project"), plugins={})
    native = ArtifactSnapshot.capture(world.mcp)

    installed = _apply_then_install(world)

    assert installed.returncode == 0, installed.stdout + installed.stderr
    delta = native.diff(ArtifactSnapshot.capture(world.mcp))
    assert not (delta.added or delta.removed or delta.changed), ".mcp.json bytes changed"
    lock = LockFile.read(world.project / "apm.lock.yaml")
    assert _SERVER in lock.mcp_servers, lock.mcp_servers
    assert not any(_SERVER in names for names in lock.mcp_target_servers.values()), (
        lock.mcp_target_servers
    )

    converged = world.artifacts()
    world.run("init", "--discover", "--apply", "--yes", phase="reapply")
    world.run("install", phase="reinstall")
    assert _changed(converged, world.artifacts()) == set(), "a re-run is a no-op"  # I2


_SECRET = "s3cr3t-v4lue"


@pytest.mark.parametrize(
    "native",
    [{**_SERVER_ENTRY, "args": ["-y", "other-server"]}, {"type": None, **_SERVER_ENTRY}],
    ids=["differing-args", "null-type"],
)
def test_install_refuses_an_entry_that_is_not_the_adopted_connection(
    tmp_path: Path, apm_binary_path: Path, native: dict
) -> None:
    """A native entry that differs from what apply recorded stays the user's: install
    refuses and keeps the bytes (#3239, #5478)."""
    world = _world(tmp_path, apm_binary_path, ("claude", "project"), plugins={})
    world.run("init", "--discover", "--apply", "--yes", phase="apply")
    world.mcp.write_text(json.dumps({"mcpServers": {_SERVER: native}}, indent=2) + "\n")
    before = ArtifactSnapshot.capture(world.mcp)

    installed = world.run("install", phase="install", ok=False)

    assert installed.returncode != 0, installed.stdout
    delta = before.diff(ArtifactSnapshot.capture(world.mcp))
    assert not (delta.added or delta.removed or delta.changed), ".mcp.json bytes changed"


@pytest.mark.req("req-mf-026")
def test_install_keeps_an_adopted_entry_holding_a_secret_value(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Apply records the server's env by name (``${TOKEN}``); the user's entry holds the
    value, which APM cannot show it wrote, so the entry is left unchanged, the install
    fails, and the diagnostic names the field, never the value (req-mf-026, #5478)."""
    world = _world(tmp_path, apm_binary_path, ("claude", "project"), plugins={})
    entry = {**_SERVER_ENTRY, "env": {"TOKEN": _SECRET}}
    world.mcp.write_text(json.dumps({"mcpServers": {_SERVER: entry}}, indent=2) + "\n")
    world.run("init", "--discover", "--apply", "--yes", phase="apply")
    before = ArtifactSnapshot.capture(world.mcp)

    installed = world.run("install", phase="install", ok=False)

    output = installed.stdout + installed.stderr
    assert installed.returncode != 0, output
    delta = before.diff(ArtifactSnapshot.capture(world.mcp))
    assert not (delta.added or delta.removed or delta.changed), ".mcp.json bytes changed"
    assert "Field env.TOKEN holds a value" in output, output
    assert output.count(_SECRET) == 0


def test_removing_the_adopted_server_leaves_the_users_entry(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """No receipt means no deletion authority: dropping the declaration and installing,
    as ``apm uninstall`` directs, keeps the user's entry byte-identical (#5478)."""
    world = _world(tmp_path, apm_binary_path, ("claude", "project"), plugins={})
    native = ArtifactSnapshot.capture(world.mcp)
    native_bytes = world.mcp.read_bytes()
    assert _apply_then_install(world).returncode == 0

    refused = world.run("uninstall", _SERVER, phase="uninstall", ok=False)
    assert refused.returncode != 0, refused.stdout
    hint = refused.stdout + refused.stderr
    assert "Remove 'fs' under dependencies.mcp in apm.yml" in hint, hint
    assert world.mcp.read_bytes() == native_bytes, "apm uninstall touched the user's entry"
    manifest = load_yaml(world.manifest())
    manifest["dependencies"].pop("mcp")
    world.manifest().write_text(json.dumps(manifest) + "\n", encoding="ascii")
    world.run("install", phase="install-after-removal")

    delta = native.diff(ArtifactSnapshot.capture(world.mcp))
    assert not (delta.added or delta.removed or delta.changed), ".mcp.json bytes changed"
    assert world.mcp.read_bytes() == native_bytes, "removal deleted the user's entry"
    lock = LockFile.read(world.project / "apm.lock.yaml")
    assert _SERVER not in lock.mcp_servers, lock.mcp_servers
    assert not any(lock.mcp_target_servers.values()), lock.mcp_target_servers


def _serve_marketplace(world: _World, tmp_path: Path) -> dict:
    """A hermetic GitHub-shaped marketplace: acme/marketplace lists acme/tools at its tag."""
    repositories = LocalGitRepositoryFactory(
        world.isolated.repository_root, env=world.isolated.subprocess_env()
    )
    plugin = tmp_path / "trees" / "tools"
    (plugin / ".claude-plugin").mkdir(parents=True)
    (plugin / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": _PLUGIN, "version": "1.0.0", "description": "Tools."}) + "\n"
    )
    skill = plugin / "skills" / "tools-skill" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: tools-skill\ndescription: Tools.\n---\n\nUse tools.\n")
    tools = repositories.create("acme__tools", source_tree=plugin)
    repositories.tag(tools, _TAG, repositories.commit(tools, message="tools"))
    catalog = tmp_path / "trees" / "marketplace"
    (catalog / ".claude-plugin").mkdir(parents=True)
    (catalog / ".claude-plugin" / "marketplace.json").write_text(
        json.dumps(
            {
                "name": _MARKET,
                "owner": {"name": "Acme"},
                "plugins": [
                    {
                        "name": _PLUGIN,
                        "source": {"source": "github", "repo": "acme/tools", "ref": _TAG},
                    }
                ],
            },
            indent=2,
        )
        + "\n"
    )
    market = repositories.create("acme__marketplace", source_tree=catalog)
    repositories.tag(market, _MARKET_REF, repositories.commit(market, message="catalog"))
    env = repositories.url_rewrite_subprocess_env_many(
        (
            (tools, "https://github.com/acme/tools"),
            (market, "https://github.com/acme/marketplace"),
        )
    )
    return local_catalog_env(env, tmp_path / "preload")


@pytest.mark.parametrize("cell", _CELLS, ids=[f"{h}-{s}" for h, s in _CELLS])
def test_install_after_apply_locks_them_and_leaves_native_settings_untouched(
    tmp_path: Path,
    apm_binary_path: Path,
    apm_engine_command: tuple[str, ...],
    cell: tuple[str, str],
) -> None:
    """Done-when: a following apm install succeeds and the lockfile records them.

    The catalog transport preload rides on sitecustomize, which a frozen binary never
    loads, so this cell drives the engine command (as the marketplace lifecycles do).
    """
    world = _world(tmp_path, apm_binary_path, cell, plugins={f"{_PLUGIN}@{_MARKET}": True})
    world = dataclasses.replace(
        world,
        env=_serve_marketplace(world, tmp_path),
        runner=ApmLifecycleRunner(apm_engine_command),
    )
    native = (ArtifactSnapshot.capture(world.settings), ArtifactSnapshot.capture(world.mcp))

    world.run("init", "--discover", "--apply", "--yes", phase="apply")
    installed = world.run("install", "--no-policy", phase="install")
    assert installed.returncode == 0, installed.stderr

    lock_path = world.manifest().parent / "apm.lock.yaml"
    assert lock_path.is_file(), installed.stdout
    lock = LockFile.read(lock_path)
    assert any(_PLUGIN in key for key in lock.dependencies), sorted(lock.dependencies)
    assert _SERVER in lock.mcp_servers, lock.mcp_servers
    for snapshot, path in zip(native, (world.settings, world.mcp), strict=True):
        delta = snapshot.diff(ArtifactSnapshot.capture(path))
        assert not (delta.added or delta.removed or delta.changed), f"{path} bytes changed"


_TOKEN = "tok-adopt-sentinel-8c2f41"


@pytest.mark.promise("P-LAW-auth.credentials_isolated")
def test_a_literal_credential_in_harness_settings_never_leaves_the_native_file(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Record 7775267323 (secrets by name only, mask by value): a token in a URL query,
    URL userinfo, an argument, an env value or a marketplace source is never printed,
    reported or written to apm.yml; credential-bearing items are named, not adopted;
    an existing ${VAR} reference is kept verbatim."""
    world = _world(tmp_path, apm_binary_path, ("claude", "project"), plugins={})
    servers = {
        "query": {"type": "http", "url": f"https://mcp.example/mcp?api_key={_TOKEN}"},
        "userinfo": {"type": "http", "url": f"https://user:{_TOKEN}@mcp.example/mcp"},
        "flag": {"command": "srv", "args": ["--token", _TOKEN]},
        "envvalue": {"command": "srv", "env": {"API_TOKEN": _TOKEN}},
        "envdefault": {"command": "srv", "env": {"API_TOKEN": "${TOKEN:-" + _TOKEN + "}"}},
        "querydefault": {"type": "http", "url": "https://mcp.example/mcp?key=${K:-" + _TOKEN + "}"},
        "headerdefault": {
            "type": "http",
            "url": "https://mcp.example/mcp",
            "headers": {"Authorization": "Bearer ${TOKEN-" + _TOKEN + "}"},
        },
        "refs": {
            "type": "http",
            "url": "https://mcp.example/mcp?key=${API_KEY}",
            "headers": {"Authorization": "Bearer ${TOKEN}"},
        },
    }
    world.mcp.write_text(json.dumps({"mcpServers": servers}, indent=2) + "\n")
    settings = json.loads(world.settings.read_text())
    settings["enabledPlugins"] = {"kit@vault": True}
    settings["extraKnownMarketplaces"]["vault"] = {
        "source": {"source": "git", "url": f"https://u:{_TOKEN}@git.example/vault.git"}
    }
    world.settings.write_text(json.dumps(settings, indent=2) + "\n")

    report = world.run("init", "--discover", "--format", "json", phase="discover")
    applied = world.run("init", "--discover", "--apply", "--yes", phase="apply")

    manifest = world.manifest().read_text(encoding="utf-8")
    for text in (report.stdout, report.stderr, applied.stdout, applied.stderr, manifest):
        assert _TOKEN not in text, text
    findings = json.loads(report.stdout)["findings"]
    found = {f["name"]: f for f in findings if f.get("kind") in ("plugin", "mcp")}
    for name, field in (("query", "url"), ("userinfo", "url"), ("flag", "args")):
        assert found[name]["status"] == "unsupported", found[name]
        assert field in found[name]["reason"] and found[name]["dependency"] is None
    assert found["kit"]["status"] == "unsupported", found["kit"]
    # A ${VAR} reference is no credential: the report shows it exactly as apm.yml will.
    assert found["refs"]["dependency"]["url"] == "https://mcp.example/mcp?key=${API_KEY}"
    recorded = {e["name"]: e for e in load_yaml(world.manifest())["dependencies"]["mcp"]}
    assert set(recorded) == {"envvalue", "envdefault", "headerdefault", "refs"}, recorded
    assert recorded["envvalue"]["env"] == {"API_TOKEN": "${API_TOKEN}"}
    # A ${VAR:-literal} default is a literal: recorded by name, never copied.
    assert recorded["envdefault"]["env"] == {"API_TOKEN": "${API_TOKEN}"}
    assert recorded["headerdefault"]["headers"] == {"Authorization": "${Authorization}"}
    assert found["querydefault"]["status"] == "unsupported", found["querydefault"]
    assert recorded["refs"]["url"] == "https://mcp.example/mcp?key=${API_KEY}"
    assert recorded["refs"]["headers"] == {"Authorization": "Bearer ${TOKEN}"}


_OTHER_HARNESSES = (".codex", ".copilot", ".kiro")


def _user_world(tmp_path: Path, apm_binary_path: Path) -> _World:
    """A user-scope world with Claude and three other user harnesses active."""
    world = _outside_ci(_world(tmp_path, apm_binary_path, ("claude", "user"), plugins={}))
    for name in _OTHER_HARNESSES:
        (world.isolated.home / name).mkdir(exist_ok=True)
    return world


def _other_configs(world: _World) -> ArtifactSnapshotSet:
    return ArtifactSnapshotSet.capture(
        {name: world.isolated.home / name for name in _OTHER_HARNESSES}
    )


def test_a_user_scope_server_is_written_only_where_it_was_found(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Record 7775267323: apply gives the adopted server its own targets: (the harness it
    was found in), never the manifest-wide list, so install -g leaves every other user
    harness byte-identical; a server declared later still reaches all of them."""
    world = _user_world(tmp_path, apm_binary_path)
    others = _other_configs(world)

    applied = world.run("init", "--discover", "--apply", "--yes", phase="apply")
    assert "apm.yml dependencies.mcp: fs (targets: claude)" in applied.stdout, applied.stdout
    manifest = load_yaml(world.manifest())
    assert "targets" not in manifest, manifest
    (server,) = manifest["dependencies"]["mcp"]
    assert server["targets"] == ["claude"], server
    world.run("install", phase="install")

    assert _changed(others, _other_configs(world)) == set(), "fs spread to another harness"
    lock = LockFile.read(world.isolated.home / ".apm" / "apm.lock.yaml")
    assert lock.mcp_configs[_SERVER]["targets"] == ["claude"], lock.mcp_configs

    manifest["dependencies"]["mcp"].append(
        {"name": "later", "registry": False, "transport": "stdio", "command": "later-server"}
    )
    world.manifest().write_text(json.dumps(manifest) + "\n", encoding="ascii")
    world.run("install", phase="install-later")
    reached = {
        name
        for name in _OTHER_HARNESSES
        if any(
            "later-server" in path.read_text(encoding="utf-8", errors="replace")
            for path in (world.isolated.home / name).rglob("*")
            if path.is_file()
        )
    }
    assert reached == set(_OTHER_HARNESSES), reached


def test_two_user_scope_servers_each_stay_in_their_own_harness(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A server found only in Claude and another found only in Copilot each keep to the
    harness they came from (record 7775267323)."""
    world = _user_world(tmp_path, apm_binary_path)
    copilot = world.isolated.home / ".copilot" / "mcp-config.json"
    gh = {"type": "local", "command": "gh-server", "args": [], "env": {}, "tools": ["*"]}
    copilot.write_text(json.dumps({"mcpServers": {"gh": gh}}, indent=2) + "\n")

    world.run("init", "--discover", "--apply", "--yes", phase="apply")
    servers = {s["name"]: s for s in load_yaml(world.manifest())["dependencies"]["mcp"]}
    assert servers[_SERVER]["targets"] == ["claude"], servers
    assert servers["gh"]["targets"] == ["copilot"], servers
    world.run("install", phase="install")

    codex_kiro = [world.isolated.home / ".codex", world.isolated.home / ".kiro"]
    for root in codex_kiro:
        for path in root.rglob("*"):
            if path.is_file():
                text = path.read_text(encoding="utf-8", errors="replace")
                assert "gh-server" not in text and "server-filesystem" not in text, path
    assert "server-filesystem" not in copilot.read_text(encoding="utf-8")


def test_a_user_scope_server_no_capable_harness_holds_is_reported_not_recorded(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Record 7775267323: a server found only where APM cannot write user-scope MCP
    (OpenClaw) gets no per-server targets to keep it there, so it is reported unsupported
    by name and left out of apm.yml; install -g never spreads it to another harness."""
    world = _user_world(tmp_path, apm_binary_path)
    openclaw = world.isolated.home / ".openclaw" / "openclaw.json"
    openclaw.parent.mkdir()
    entry = {"command": "claw-only-server", "args": []}
    openclaw.write_text(json.dumps({"mcp": {"servers": {"claw": entry}}}) + "\n")
    others = _other_configs(world)

    applied = world.run("init", "--discover", "--apply", "--yes", phase="apply")

    assert "apm.yml dependencies.mcp: claw" not in applied.stdout, applied.stdout
    assert "MCP server 'claw' was found only in openclaw" in applied.stdout, applied.stdout
    servers = load_yaml(world.manifest())["dependencies"]["mcp"]
    assert [server["name"] for server in servers] == [_SERVER], servers
    world.run("install", phase="install")
    assert _changed(others, _other_configs(world)) == set(), "claw spread to another harness"
    claude = (world.isolated.home / ".claude.json").read_text(encoding="utf-8")
    assert "claw-only-server" not in claude


def test_a_frozen_install_refuses_an_edited_per_server_target(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Editing the adopted server's targets: after install is drift --frozen refuses
    (req-lk-006), with the lockfile unchanged."""
    world = _user_world(tmp_path, apm_binary_path)
    world.run("init", "--discover", "--apply", "--yes", phase="apply")
    world.run("install", phase="install")
    lock_path = world.isolated.home / ".apm" / "apm.lock.yaml"
    before = lock_path.read_bytes()
    manifest = load_yaml(world.manifest())
    manifest["dependencies"]["mcp"][0]["targets"] = ["claude", "codex"]
    world.manifest().write_text(json.dumps(manifest) + "\n", encoding="ascii")

    frozen = world.run("install", "--frozen", phase="frozen", ok=False)

    assert frozen.returncode != 0, frozen.stdout
    assert lock_path.read_bytes() == before


def test_an_adopted_plugin_names_every_harness_install_g_deploys_it_to(
    tmp_path: Path, apm_binary_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    """Record 7775267323: a marketplace plugin dependency has no per-item targets:, so apply
    names the other user harnesses install -g deploys it to, and install -g reaches
    exactly those (a shared skills root counts for each harness reading it)."""
    from apm_cli.integration.targets import KNOWN_TARGETS

    world = _outside_ci(
        _world(
            tmp_path,
            apm_binary_path,
            ("claude", "user"),
            plugins={f"{_PLUGIN}@{_MARKET}": True},
        )
    )
    for name in _OTHER_HARNESSES:
        (world.isolated.home / name).mkdir(exist_ok=True)
    env = {k: v for k, v in _serve_marketplace(world, tmp_path).items() if k not in CI_ENV_VARS}
    # The catalog transport preload rides on sitecustomize, which a frozen binary skips.
    world = dataclasses.replace(world, env=env, runner=ApmLifecycleRunner(apm_engine_command))

    applied = world.run("init", "--discover", "--apply", "--yes", phase="apply")
    prefix = f"[i] plugin {_PLUGIN}@{_MARKET}: apm install --global also deploys it to "
    origin = " (it was found enabled for claude)"
    (line,) = [line for line in applied.stdout.splitlines() if line.startswith(prefix)]
    assert line.endswith(origin), line
    named = line[len(prefix) : -len(origin)].split(", ")
    assert named == ["codex", "copilot", "kiro"], applied.stdout
    world.run("install", "--no-policy", phase="install")

    for harness in named:
        profile = KNOWN_TARGETS[harness].for_scope(user_scope=True)
        skills = profile.primitives["skills"]
        root = world.isolated.home / (skills.deploy_root or profile.root_dir)
        assert (root / skills.subdir / "tools-skill" / "SKILL.md").is_file(), harness
    lock = load_yaml(world.isolated.home / ".apm" / "apm.lock.yaml")
    recorded = {
        record["target"]
        for record in lock.get("deployments") or ()
        if isinstance(record, dict) and "tools-skill" in str(record.get("value"))
    }
    assert recorded and recorded <= set(named), recorded
