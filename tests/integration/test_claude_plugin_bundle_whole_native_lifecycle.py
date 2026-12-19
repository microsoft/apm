"""A packed Claude plugin installs whole as a native plugin (#6823, #7152).

``apm pack --format claude-plugin`` prints ``apm install <bundle>``. Followed at
project scope or with ``-g``, from the bundle folder or its archive, the plugin
must load in Claude Code the way the same plugin does as a declared dependency:
registered once through the scope's ``.agents/plugins`` catalog (an ``apm-p-`` or
``apm-u-`` marketplace) and enabled in Claude's settings, with its
``${CLAUDE_PLUGIN_ROOT}`` MCP server and hook inside the plugin root and never
written loose. A hook-less bundle declared at user scope is registered too, and
uninstall retires the whole unit.
"""

from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path

import pytest

from tests.integration.test_claude_plugin_bundle_native_lifecycle import (
    _PLUGIN,
    _SERVER,
    _VARIABLE,
    _evidence,
    _registered,
    _rehash,
    _Scope,
    _World,
)
from tests.lifecycle import driver

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-outcome.status_matches_state"),
]

_MARKETPLACE = re.compile(r"^apm-[pu]-[0-9a-f]{8}$")


class _DriverWorld:
    """The roots Law A and Law C watch for one scope: project (or HOME), HOME, APM_HOME."""

    def __init__(self, project: Path, home: Path, apm_home: Path, env: dict[str, str]) -> None:
        self.project, self.home, self.apm_home, self.env = project, home, apm_home, env

    @classmethod
    def of(cls, scope: _Scope) -> _DriverWorld:
        env = scope.world.env
        return cls(scope.cwd, scope.world.home, Path(env["APM_HOME"]), env)


def _hookless(world: _World) -> Path:
    """A packed bundle with one ``${CLAUDE_PLUGIN_ROOT}`` MCP server and no hooks (#7152)."""
    source = world.work / "hookless"
    (source / ".apm" / "skills" / "s").mkdir(parents=True)
    (source / ".apm" / "skills" / "s" / "SKILL.md").write_text(
        "---\nname: s\ndescription: marker\n---\nReply.\n", encoding="utf-8"
    )
    (source / ".apm" / "skills" / "s" / "server.js").write_text("// server\n", "utf-8")
    server = {
        "name": _SERVER,
        "registry": False,
        "transport": "stdio",
        "command": "node",
        "args": [f"{_VARIABLE}/skills/s/server.js"],
    }
    (source / "apm.yml").write_text(
        f"name: {_PLUGIN}\nversion: 1.0.0\nlicense: MIT\ndescription: d\n"
        "targets: [claude]\ndependencies:\n  apm: []\n  mcp:\n"
        f"    - {json.dumps(server)}\n",
        encoding="utf-8",
    )
    for args in (("install", "--no-policy"), ("pack", "--format", "claude-plugin", "-o", "dist")):
        result = world.apm(source, *args)
        assert result.returncode == 0, _evidence(result)
    (bundle,) = sorted((source / "dist").glob(f"{_PLUGIN}-*"))
    assert not (bundle / ".claude-plugin" / "plugin.json").exists()
    return bundle


def _archive(bundle: Path) -> Path:
    """The bundle folder as the ``.zip`` ``apm pack --archive`` ships."""
    archive = bundle.parent / f"{bundle.name}.zip"
    with zipfile.ZipFile(archive, "w") as handle:
        for path in sorted(bundle.rglob("*")):
            handle.write(path, Path(bundle.name) / path.relative_to(bundle))
    return archive


def _marketplace(scope: _Scope) -> str | None:
    """The marketplace that enables ``rh-pack`` in the scope's Claude settings."""
    settings = json.loads(scope.settings.read_text(encoding="utf-8"))
    (key,) = [k for k, v in (settings.get("enabledPlugins") or {}).items() if v is True] or [None]
    return None if key is None else key.split("@", 1)[1]


def _loose_servers(scope: _Scope) -> dict:
    """MCP servers written loose: the project's ``.mcp.json`` or ``~/.claude.json``."""
    path = scope.world.home / ".claude.json" if scope.user else scope.root / ".mcp.json"
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8")).get("mcpServers") or {}


def _assert_whole_native(scope: _Scope, result) -> Path:
    """Registered once through the scope's ``.agents/plugins`` catalog, nothing loose."""
    assert result.returncode == 0, _evidence(result)
    plugin = _registered(scope.settings)
    assert plugin is not None, _evidence(result)
    assert plugin == (scope.root / ".agents" / "plugins" / _PLUGIN).resolve(), plugin
    assert _MARKETPLACE.match(_marketplace(scope) or ""), _evidence(result)
    servers = json.loads((plugin / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    assert servers[_SERVER]["args"] == [f"{_VARIABLE}/skills/s/server.js"]
    assert _SERVER not in _loose_servers(scope), _evidence(result)
    assert not (scope.root / ".agents" / "bundle-plugins").exists()
    return plugin


_CELLS = pytest.mark.parametrize(
    ("scope_name", "form"),
    [("project", "folder"), ("project", "archive"), ("user", "folder"), ("user", "archive")],
)


@_CELLS
def test_a_packed_plugin_installs_whole_through_the_scope_catalog(
    tmp_path: Path, apm_binary_path: Path, scope_name: str, form: str
) -> None:
    """(i) #6823: the printed `apm install <bundle>` registers the plugin whole."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle, _key = scope.world.pack()
    target = _archive(bundle) if form == "archive" else bundle

    result = scope.install(target)

    plugin = _assert_whole_native(scope, result)
    hooks = json.loads((plugin / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    commands = [h["command"] for e in hooks["SessionStart"] for h in e["hooks"]]
    assert commands == [f"{_VARIABLE}/scripts/start.sh"], hooks
    assert not (scope.root / ".claude" / "skills" / "s").exists(), _evidence(result)


@_CELLS
def test_a_hookless_packed_plugin_starts_its_server_from_the_printed_install(
    tmp_path: Path, apm_binary_path: Path, scope_name: str, form: str
) -> None:
    """(i), root-only ``plugin.json``: with ``-g`` the plugin registers whole; at project
    scope the server Claude starts resolves to the bundle's own script, natively or
    loose, never through a ``${CLAUDE_PLUGIN_ROOT}`` that only a plugin root sets."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle = _hookless(scope.world)
    target = _archive(bundle) if form == "archive" else bundle

    result = scope.install(target)

    assert result.returncode == 0, _evidence(result)
    if scope.user or _registered(scope.settings) is not None:
        plugin = _assert_whole_native(scope, result)
        assert (plugin / "skills" / "s" / "server.js").is_file(), _evidence(result)
        return
    (arg,) = _loose_servers(scope)[_SERVER]["args"]
    assert _VARIABLE not in arg, _evidence(result)
    script = Path(arg.replace("${CLAUDE_PROJECT_DIR:-.}", str(scope.root)))
    assert script.read_text(encoding="utf-8") == "// server\n", arg


@_CELLS
def test_uninstalling_a_whole_native_bundle_retires_its_plugin_and_catalog_entry(
    tmp_path: Path, apm_binary_path: Path, scope_name: str, form: str
) -> None:
    """(iii): uninstall removes the plugin root, its catalog entry and its settings key,
    and the lifecycle driver's laws judge the removal."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle, _key = scope.world.pack()
    target = _archive(bundle) if form == "archive" else bundle
    _assert_whole_native(scope, scope.install(target))
    marketplace = _marketplace(scope)

    removed = driver.run(
        _DriverWorld.of(scope),
        ["uninstall", *scope.flags, str(target)],
        entry_point=(scope.world.binary,),
    )

    assert removed.returncode == 0, _evidence(removed)
    assert not (scope.root / ".agents" / "plugins" / _PLUGIN).exists()
    settings = json.loads(scope.settings.read_text(encoding="utf-8"))
    assert f"{_PLUGIN}@{marketplace}" not in (settings.get("enabledPlugins") or {})
    catalog = scope.root / ".agents" / "plugins" / ".claude-plugin" / "marketplace.json"
    listed = json.loads(catalog.read_text(encoding="utf-8"))["plugins"] if catalog.is_file() else []
    assert _PLUGIN not in [entry["name"] for entry in listed]


@pytest.mark.parametrize("scope_name", ["project", "user"])
def test_a_bundle_that_cannot_be_admitted_exits_non_zero(
    tmp_path: Path, apm_binary_path: Path, scope_name: str
) -> None:
    """(iv): a plugin name a settings key cannot carry is refused, not reported a success."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle, _key = scope.world.pack()
    for relative in ("plugin.json", ".claude-plugin/plugin.json"):
        manifest = json.loads((bundle / relative).read_text(encoding="utf-8"))
        manifest["name"] = "../escape"
        (bundle / relative).write_text(json.dumps(manifest), encoding="utf-8")
    _rehash(bundle, "plugin.json", ".claude-plugin/plugin.json")

    result = scope.install(bundle)

    assert result.returncode != 0, _evidence(result)
    assert _registered(scope.settings) is None
    assert not (scope.root / ".agents" / "plugins").exists()


def test_a_hookless_bundle_declared_at_user_scope_is_registered(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7152: a packed plugin with no hooks (root plugin.json only) declared in the user
    manifest is registered natively, never parked with exit 0."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "user")
    bundle = _hookless(scope.world)
    manifest = scope.manifest.read_text(encoding="utf-8")
    scope.manifest.write_text(
        manifest + f"dependencies:\n  apm:\n    - {bundle}\n", encoding="utf-8"
    )

    result = scope.apm("install", "-g", "--no-policy")

    assert "Parked native plugin" not in result.stdout + result.stderr, _evidence(result)
    _assert_whole_native(scope, result)
