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
import shutil
import tarfile
import zipfile
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml, load_yaml_str
from tests.integration._claude_plugin_bundle_kit import (
    _PLUGIN,
    _SERVER,
    _VARIABLE,
    _evidence,
    _plugin_servers,
    _registered,
    _rehash,
    _Scope,
    _unresolved,
    _World,
)
from tests.lifecycle import driver, law_c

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


def _plain_path(world: _World) -> Path:
    """A packed bundle whose MCP server runs from a plain path, never the plugin root."""
    source = world.work / "plain"
    (source / ".apm" / "skills" / "s").mkdir(parents=True)
    (source / ".apm" / "skills" / "s" / "SKILL.md").write_text(
        "---\nname: s\ndescription: marker\n---\nReply.\n", encoding="utf-8"
    )
    server = {
        "name": _SERVER,
        "registry": False,
        "transport": "stdio",
        "command": "node",
        "args": ["--stdio"],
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
    return bundle


def _archive(bundle: Path) -> Path:
    """The bundle folder as the ``.zip`` ``apm pack --archive`` ships."""
    archive = bundle.parent / f"{bundle.name}.zip"
    with zipfile.ZipFile(archive, "w") as handle:
        for path in sorted(bundle.rglob("*")):
            handle.write(path, Path(bundle.name) / path.relative_to(bundle))
    return archive


def _tarball(bundle: Path) -> Path:
    """The bundle folder as the ``.tar.gz`` ``apm pack --archive --archive-format tar.gz`` ships."""
    archive = bundle.parent / f"{bundle.name}.tar.gz"
    with tarfile.open(archive, "w:gz") as handle:
        handle.add(bundle, arcname=bundle.name)
    return archive


def _target(bundle: Path, form: str) -> Path:
    return {"folder": bundle, "archive": _archive(bundle), "tarball": _tarball(bundle)}[form]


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


_FORMS = pytest.mark.parametrize(
    ("scope_name", "form"),
    [(scope, form) for scope in ("project", "user") for form in ("folder", "archive", "tarball")],
)
_CELLS = pytest.mark.parametrize(
    ("scope_name", "form"),
    [("project", "folder"), ("project", "archive"), ("user", "folder"), ("user", "archive")],
)


@_FORMS
def test_a_packed_plugin_installs_whole_through_the_scope_catalog(
    tmp_path: Path, apm_binary_path: Path, scope_name: str, form: str
) -> None:
    """(i) #6823: the printed `apm install <bundle>` registers the plugin whole."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle, _key = scope.world.pack()
    target = _target(bundle, form)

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


@pytest.mark.parametrize("scope_name", ["project", "user"])
def test_a_bundle_that_needs_no_plugin_root_also_installs_natively(
    tmp_path: Path, apm_binary_path: Path, scope_name: str
) -> None:
    """D6 = B (W): one bundle, one installed shape. A Claude plugin bundle whose server
    runs from a plain path needs no plugin root, yet installs exactly as declaring its
    path does: declared in apm.yml and registered whole, with no loose server entry."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle = _plain_path(scope.world)

    result = scope.install(bundle)

    assert result.returncode == 0, _evidence(result)
    assert "Installing local bundle" not in result.stdout, _evidence(result)
    assert str(bundle) in scope.manifest.read_text(encoding="utf-8"), _evidence(result)
    assert _SERVER not in _loose_servers(scope), _evidence(result)
    plugin = _registered(scope.settings)
    assert plugin == (scope.root / ".agents" / "plugins" / _PLUGIN).resolve(), _evidence(result)
    assert _plugin_servers(plugin)[_SERVER]["args"] == ["--stdio"], _evidence(result)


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


def test_uninstalling_in_one_checkout_leaves_another_checkouts_native_plugin_intact(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """I5 (#6847's two-checkouts promise): two projects under one HOME install the same
    bundle natively, each through its own marketplace. Uninstalling it in one retires
    only that one's plugin and declaration: the other project's tree stays byte-equal,
    its plugin stays declared, and its next install, audit and frozen install converge."""
    world = _World(tmp_path / "world", apm_binary_path)
    first, other = _Scope(world, "project", name="first"), _Scope(world, "project", name="other")
    bundle, _key = world.pack()
    _assert_whole_native(first, first.install(bundle))
    _assert_whole_native(other, other.install(bundle))
    kept = _tree(other.root)
    declared = _ours(other.settings)
    assert declared, _tree(other.root)

    removed = first.apm("uninstall", str(bundle))

    assert removed.returncode == 0, _evidence(removed)
    assert not (first.root / ".agents" / "plugins" / _PLUGIN).exists(), _evidence(removed)
    assert _tree(other.root) == kept, _evidence(removed)
    assert _ours(other.settings) == declared
    for argv in (("install",), ("audit", "--ci"), ("install", "--frozen")):
        settled = other.apm(*argv)
        assert settled.returncode == 0, _evidence(settled)
    assert _tree(other.root) == kept
    assert (other.root / ".agents" / "plugins" / _PLUGIN / ".claude-plugin").is_dir()


_FM_HOOKS = (
    "hooks:\n  PreToolUse:\n    - matcher: Bash\n      hooks:\n"
    f"        - type: command\n          command: {_VARIABLE}/skills/s/run.sh\n"
)


def _frontmatter_hooked(world: _World) -> Path:
    """A packed bundle whose only hook is its skill's frontmatter hook, run from the
    plugin root: no hook files, no MCP server."""
    source = world.work / "fmhooked"
    skill = source / ".apm" / "skills" / "s"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: s\ndescription: marker\n---\nReply.\n", encoding="utf-8"
    )
    (skill / "run.sh").write_text("#!/bin/sh\necho hi\n", "utf-8")
    (source / "apm.yml").write_text(
        f"name: {_PLUGIN}\nversion: 1.0.0\nlicense: MIT\ndescription: d\n"
        "targets: [claude]\ndependencies:\n  apm: []\n",
        encoding="utf-8",
    )
    for args in (("install", "--no-policy"), ("pack", "--format", "claude-plugin", "-o", "dist")):
        result = world.apm(source, *args)
        assert result.returncode == 0, _evidence(result)
    (bundle,) = sorted((source / "dist").glob(f"{_PLUGIN}-*"))
    packed = bundle / "skills" / "s" / "SKILL.md"
    text = packed.read_text(encoding="utf-8")
    packed.write_text(text.replace("---\nReply.", f"{_FM_HOOKS}---\nReply.", 1), "utf-8")
    _rehash(bundle, "skills/s/SKILL.md")
    return bundle


def _plain_skills(world: _World) -> Path:
    """A packed bundle that carries only a skill: root plugin.json, no MCP, no hooks."""
    source = world.work / "plainskills"
    (source / ".apm" / "skills" / "s").mkdir(parents=True)
    (source / ".apm" / "skills" / "s" / "SKILL.md").write_text(
        "---\nname: s\ndescription: marker\n---\nReply.\n", encoding="utf-8"
    )
    (source / "apm.yml").write_text(
        f"name: {_PLUGIN}\nversion: 1.0.0\nlicense: MIT\ndescription: d\n"
        "targets: [claude]\ndependencies:\n  apm: []\n",
        encoding="utf-8",
    )
    for args in (("install", "--no-policy"), ("pack", "--format", "claude-plugin", "-o", "dist")):
        result = world.apm(source, *args)
        assert result.returncode == 0, _evidence(result)
    (bundle,) = sorted((source / "dist").glob(f"{_PLUGIN}-*"))
    return bundle


_SHAPES = {
    "hookless-mcp": _hookless,
    "frontmatter-hooks": _frontmatter_hooked,
    "hook-files": lambda world: world.pack()[0],
    "plain-skills": _plain_skills,
}
_USER_CLAUDE = {
    "enabledPlugins": {"mine@my-market": True},
    "extraKnownMarketplaces": {
        "my-market": {"source": {"source": "directory", "path": "/opt/my-market"}}
    },
    "permissions": {"allow": ["Bash(ls)"]},
}
_USER_COPILOT = {"enabledPlugins": {"mine@my-market": True}, "model": "mine"}
_COPILOT = Path(".github") / "copilot" / "settings.json"
_USER_FILES = (".claude/settings.json", ".github/copilot/settings.json", "NOTES.md")


def _seed_user_state(scope: _Scope) -> None:
    """The user's own Claude and Copilot settings entries and a file of their own."""
    scope.settings.write_text(json.dumps(_USER_CLAUDE, indent=2) + "\n", encoding="utf-8")
    (scope.root / _COPILOT).parent.mkdir(parents=True)
    (scope.root / _COPILOT).write_text(json.dumps(_USER_COPILOT, indent=2) + "\n", "utf-8")
    (scope.root / "NOTES.md").write_text("user notes\n", encoding="utf-8")


def _ours(path: Path) -> list[str]:
    """The ``rh-pack@<marketplace>`` keys a settings file declares, enabled or not."""
    declared = json.loads(path.read_text(encoding="utf-8")).get("enabledPlugins") or {}
    return [key for key in declared if key.startswith(f"{_PLUGIN}@")]


def _tree(root: Path) -> dict[str, bytes | None]:
    """Every file (its bytes) and directory (None) under *root*, outside ``.git``."""
    return {
        path.relative_to(root).as_posix(): None if path.is_dir() else path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.relative_to(root).parts[0] != ".git"
    }


def _residue(before: dict, after: dict) -> dict[str, bytes | str | None]:
    """What an install+uninstall leaves: each path whose bytes differ, or that went."""
    return {
        rel: after.get(rel, "<removed>")
        for rel in sorted(set(before) | set(after))
        if before.get(rel, "<absent>") != after.get(rel, "<absent>")
    }


def _as_plugin_folder(bundle: Path, into: Path) -> Path:
    """The same plugin as a local Claude plugin folder, the route 1.0.0 already loads
    natively at project scope: the bundle without its pack lock, manifest under
    ``.claude-plugin/``."""
    shutil.copytree(bundle, into)
    (into / "apm.lock.yaml").unlink()
    (into / ".claude-plugin").mkdir(exist_ok=True)
    if (into / "plugin.json").is_file():
        (into / "plugin.json").replace(into / ".claude-plugin" / "plugin.json")
    return into


# Shapes 1.0.0 already loads natively at project scope (as a declared dependency): their
# comparator is the same plugin as a local plugin folder. The others load loose on 1.0.0:
# their comparator is the same bundle declared with skills: ["*"], the loose route.
_NATIVE_ON_MAIN = frozenset({"hook-files"})
_MCP_KEYS = ("mcp_servers", "mcp_target_servers")


def _comparable(rel: str, value: bytes | str | None) -> object:
    """A residue value as the comparison sees it: the lock without its MCP rows (judged
    absolutely, never by comparison) and APM's random install id as a placeholder."""
    if rel == ".apm-local/installation":
        return "<install id>"
    if rel == "apm.lock.yaml" and isinstance(value, bytes):
        lock = load_yaml_str(value.decode("utf-8")) or {}
        return {key: item for key, item in lock.items() if key not in _MCP_KEYS}
    return value


def _comparator_residue(tmp_path: Path, binary: Path, bundle: Path, shape: str) -> dict:
    """What the 1.0.0 route for the same plugin leaves after install and uninstall."""
    twin = _Scope(_World(tmp_path / "twin", binary), "project")
    if shape in _NATIVE_ON_MAIN:
        target = _as_plugin_folder(bundle, twin.world.work / "plugin")
    else:
        target = twin.world.work / "bundle"
        shutil.copytree(bundle, target)
        dependency = json.dumps({"path": str(target), "skills": ["*"]})
        twin.manifest.write_text(
            twin.manifest.read_text(encoding="utf-8")
            + f"dependencies:\n  apm:\n    - {dependency}\n",
            encoding="utf-8",
        )
    _seed_user_state(twin)
    before = _tree(twin.root)
    if shape in _NATIVE_ON_MAIN:
        installed = twin.install(target)
    else:
        installed = twin.apm("install", "--no-policy", "--target", "claude")
    assert installed.returncode == 0, _evidence(installed)
    native = _registered(twin.settings) is not None
    assert native == (shape in _NATIVE_ON_MAIN), _evidence(installed)
    removed = twin.apm("uninstall", str(target))
    assert removed.returncode == 0, _evidence(removed)
    return _residue(before, _tree(twin.root))


@pytest.mark.parametrize("shape", sorted(_SHAPES))
def test_uninstalling_a_project_native_bundle_leaves_no_more_than_the_1_0_0_route(
    tmp_path: Path, apm_binary_path: Path, shape: str
) -> None:
    """D6=B (#7186): at project scope a packed bundle with a root plugin.json registers
    natively in Claude's and Copilot's settings, from APM's copy that carries the
    materialized .claude-plugin/plugin.json. `apm uninstall <bundle>` retires the unit
    whole and leaves no more than the route 1.0.0 takes for the same plugin leaves:
    the same bundle declared loose, or the same plugin as a local plugin folder where
    1.0.0 already loads it natively. The plugin copy, its materialized manifest, the
    catalog entry, both settings entries and the lock entry go; the user's own settings
    entries in both files and their file stay byte-identical; HOME is untouched."""
    scope = _Scope(_World(tmp_path / "bundle", apm_binary_path), "project")
    bundle = _SHAPES[shape](scope.world)
    home = _tree(scope.world.home)
    expected = _comparator_residue(tmp_path, apm_binary_path, bundle, shape)

    _seed_user_state(scope)
    before = _tree(scope.root)
    installed = scope.install(bundle)
    plugin = _registered(scope.settings)
    assert plugin == (scope.root / ".agents" / "plugins" / _PLUGIN).resolve(), _evidence(installed)
    manifest = plugin / ".claude-plugin" / "plugin.json"
    root_manifest = bundle / "plugin.json"
    assert manifest.read_bytes() == root_manifest.read_bytes(), _evidence(installed)
    assert _ours(scope.root / _COPILOT) == _ours(scope.settings), _evidence(installed)
    assert len(_ours(scope.settings)) == 1, _evidence(installed)
    removed = driver.run(
        _DriverWorld.of(scope), ["uninstall", str(bundle)], entry_point=(scope.world.binary,)
    )
    after = _tree(scope.root)

    assert removed.returncode == 0, _evidence(removed)
    residue = _residue(before, after)
    extra = sorted(set(residue) - set(expected))
    assert extra == [], (extra, _evidence(removed))
    differing = [
        rel for rel in residue if _comparable(rel, residue[rel]) != _comparable(rel, expected[rel])
    ]
    assert differing == [], [(rel, residue[rel], expected[rel]) for rel in differing]
    for rel in _USER_FILES:
        assert after[rel] == before[rel], rel
    assert not [rel for rel in after if rel.startswith(".agents/plugins/")], sorted(after)
    lock = load_yaml(scope.root / "apm.lock.yaml") or {}
    assert lock.get("dependencies") in ([], None), lock
    assert _PLUGIN not in json.dumps(lock.get("deployments") or []), lock
    assert str(bundle) not in after["apm.yml"].decode("utf-8"), _evidence(removed)
    assert _tree(scope.world.home) == home, _evidence(removed)


def test_a_native_uninstall_keeps_the_users_own_agents_folder(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """D6=B (#7186): uninstall prunes only what it emptied. With the user's own skill
    under .agents/ before the install, `apm uninstall <bundle>` removes .agents/plugins
    and keeps .agents/ and the user's skill with their bytes."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle = _hookless(scope.world)
    mine = scope.root / ".agents" / "skills" / "mine" / "SKILL.md"
    mine.parent.mkdir(parents=True)
    mine.write_text("---\nname: mine\ndescription: mine\n---\nMine.\n", encoding="utf-8")
    before = _tree(scope.root / ".agents")
    installed = scope.install(bundle)
    assert _registered(scope.settings) is not None, _evidence(installed)

    removed = driver.run(
        _DriverWorld.of(scope), ["uninstall", str(bundle)], entry_point=(scope.world.binary,)
    )

    assert removed.returncode == 0, _evidence(removed)
    assert not (scope.root / ".agents" / "plugins").exists(), _evidence(removed)
    assert _tree(scope.root / ".agents") == before, _evidence(removed)


_USER_SERVER = {"mcpServers": {"mine": {"command": "mine-server", "args": ["--stdio"]}}}


def _mcp_configs(scope: _Scope) -> list[Path]:
    """The MCP configs Claude reads for the scope: the project's or the user's."""
    return [scope.world.home / ".claude.json"] if scope.user else [scope.root / ".mcp.json"]


def _naming(scope: _Scope, needle: str) -> list[str]:
    """JSON files under the scope root, outside APM's stores and the bundle source,
    whose text names *needle*."""
    skip = _apm_and_source_roots(scope)
    found = []
    for path in sorted(scope.root.rglob("*.json")):
        rel = path.relative_to(scope.root).as_posix()
        if rel.startswith((".git/", "apm_modules/")) or any(
            path.resolve().is_relative_to(root) for root in skip
        ):
            continue
        if needle in path.read_text(encoding="utf-8", errors="replace"):
            found.append(rel)
    return found


@pytest.mark.parametrize("shape", ["hook-files", "hookless-mcp"])
@pytest.mark.parametrize("scope_name", ["project", "user"])
def test_uninstalling_a_native_bundle_leaves_no_trace_of_its_mcp_server(
    tmp_path: Path, apm_binary_path: Path, scope_name: str, shape: str
) -> None:
    """#7186 D6=B: a native plugin's MCP server leaves with the plugin. After
    `apm uninstall <bundle>` no lock row (mcp_servers, mcp_target_servers) and no MCP
    config names it, and the user's own server entries keep their bytes."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle = _SHAPES[shape](scope.world)
    configs = _mcp_configs(scope)
    for config in configs:
        config.write_text(json.dumps(_USER_SERVER, indent=2) + "\n", encoding="utf-8")
    before = {config: config.read_bytes() for config in configs}
    installed = scope.install(bundle)
    plugin = _registered(scope.settings)
    assert plugin is not None, _evidence(installed)
    servers = json.loads((plugin / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    assert list(servers) == [_SERVER], servers

    removed = driver.run(
        _DriverWorld.of(scope),
        ["uninstall", *scope.flags, str(bundle)],
        entry_point=(scope.world.binary,),
    )

    assert removed.returncode == 0, _evidence(removed)
    lock_path = scope.manifest.parent / "apm.lock.yaml"
    lock = load_yaml(lock_path) or {} if lock_path.is_file() else {}
    rows = {key: lock.get(key) for key in _MCP_KEYS if lock.get(key)}
    assert _SERVER not in json.dumps(rows), rows
    assert _naming(scope, f'"{_SERVER}"') == [], _evidence(removed)
    for config, data in before.items():
        assert config.read_bytes() == data, config


def _apm_and_source_roots(scope: _Scope) -> tuple[Path, ...]:
    """APM_HOME and the bundle sources beside the project: never the project itself,
    which lives in the same work folder."""
    project = scope.root.resolve()
    sources = tuple(
        child.resolve() for child in scope.world.work.iterdir() if child.resolve() != project
    )
    return (*sources, Path(scope.world.env["APM_HOME"]).resolve())


_APPROVE = re.compile(r"Re-approve: (apm approve (?:-g )?\S+)")
_PENDING_KEY = re.compile(r"^\s*apm approve (?:-g )?'([^']+)'\s*$", re.M)


def _approval(scope: _Scope, text: str) -> tuple[list[str], str]:
    """The approve command a held install asks for, and the listing that names it.

    The native plugin's printed re-approve when the bundle took the declared route;
    a bundle held at its first install takes 1.0.0's local-bundle route instead
    (#7186), whose exact-content key ``apm approve --pending`` prints.
    """
    pending = scope.apm("approve", *scope.flags, "--pending")
    listed = " ".join((pending.stdout + pending.stderr).split())
    assert pending.returncode == 0, _evidence(pending)
    found = _APPROVE.findall(text)
    if found:
        return found[0].split()[1:], listed
    (key,) = _PENDING_KEY.findall(pending.stdout)
    return ["approve", *scope.flags, key], listed


def _load(scope: _Scope, bundle: Path, *again: str):
    """Load the approved bundle as the install asked: a plain install once it is
    declared, else the bundle install again (*again*, by default ``scope.install``),
    which then declares it natively."""
    if str(bundle) in scope.manifest.read_text(encoding="utf-8"):
        return scope.apm("install", *scope.flags, "--no-policy")
    return scope.apm(*again) if again else scope.install(bundle)


def _hook_references(scope: _Scope) -> list[str]:
    """Paths under *scope*'s root that Claude or Copilot read and that name the hook:
    APM's own stores (apm_modules, .apm-local, APM_HOME) and the bundle's source aside."""
    found = []
    skip = _apm_and_source_roots(scope)
    for path in sorted(scope.root.rglob("*")):
        rel = path.relative_to(scope.root).as_posix()
        if not path.is_file() or rel.startswith((".git/", "apm_modules/", ".apm-local/")):
            continue
        if path.name in (
            "apm.yml",
            "apm.lock.yaml",
            ".gitattributes",
        ) and path.parent.resolve() in (
            scope.root.resolve(),
            scope.manifest.parent.resolve(),
        ):
            continue
        if any(path.resolve().is_relative_to(root) for root in skip):
            continue
        if "skills/s/run.sh" in path.read_text(encoding="utf-8", errors="replace"):
            found.append(rel)
    return found


def _gated(scope: _Scope) -> None:
    scope.manifest.write_text(
        scope.manifest.read_text(encoding="utf-8") + "executables: {}\n", encoding="utf-8"
    )


@pytest.mark.parametrize("scope_name", ["project", "user"])
def test_a_native_plugin_waits_for_the_package_trust(
    tmp_path: Path, apm_binary_path: Path, scope_name: str
) -> None:
    """#7186 with the executables gate (#7197): a packed bundle whose only hook is its
    skill's frontmatter hook installs as a native plugin, at project scope (D6=B) and
    with -g, and is parked whole until approved, like a bundle with hook files: not
    registered in Claude's or Copilot's settings, and nothing Claude or Copilot reads
    names the hook. The printed `apm approve` then `apm install` registers it, with the
    hooked skill inside the plugin root."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle = _frontmatter_hooked(scope.world)
    _gated(scope)

    parked = scope.install(bundle)

    text = " ".join((parked.stdout + parked.stderr).split())
    assert parked.returncode == 0, _evidence(parked)
    assert _registered(scope.settings) is None, _evidence(parked)
    copilot = scope.root / _COPILOT
    assert not copilot.is_file() or _ours(copilot) == [], copilot.read_text(encoding="utf-8")
    assert not scope.settings.is_file() or _ours(scope.settings) == [], _evidence(parked)
    assert _hook_references(scope) == [], _evidence(parked)
    command, listed = _approval(scope, text)
    assert command[-1] in listed, listed
    approved = scope.apm(*command)
    assert approved.returncode == 0, _evidence(approved)
    loaded = _load(scope, bundle)
    assert loaded.returncode == 0, _evidence(loaded)
    plugin = _registered(scope.settings)
    assert plugin == (scope.root / ".agents" / "plugins" / _PLUGIN).resolve(), _evidence(loaded)
    skill = (plugin / "skills" / "s" / "SKILL.md").read_text(encoding="utf-8")
    assert f"{_VARIABLE}/skills/s/run.sh" in skill, skill
    assert (plugin / "skills" / "s" / "run.sh").read_bytes() == b"#!/bin/sh\necho hi\n"
    assert scope.user or _ours(copilot) == _ours(scope.settings), _evidence(loaded)


def _unapproved_scripts(scope: _Scope) -> list[str]:
    """The bundle's run.sh anywhere under the scope root outside APM's stores and
    the bundle source: none may exist while the plugin is not yet approved."""
    skip = _apm_and_source_roots(scope)
    return [
        path.relative_to(scope.root).as_posix()
        for path in sorted(scope.root.rglob("run.sh"))
        if "apm_modules" not in path.relative_to(scope.root).parts
        and not any(path.resolve().is_relative_to(root) for root in skip)
    ]


@pytest.mark.parametrize("targets", ["claude", "claude-copilot"])
@pytest.mark.parametrize("scope_name", ["project", "user"])
def test_a_waiting_native_plugin_keeps_waiting_when_a_bundle_file_changes(
    tmp_path: Path, apm_binary_path: Path, scope_name: str, targets: str
) -> None:
    """#7186 with #7197: a bundle not yet approved and then re-sealed with a changed
    file stays unregistered on the next install, with no loose copy of its files
    (Copilot's .agents/skills included when the manifest targets it) and none of its
    unapproved bytes outside APM's own store."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle = _frontmatter_hooked(scope.world)
    _gated(scope)
    if targets == "claude-copilot":
        scope.manifest.write_text(
            scope.manifest.read_text(encoding="utf-8").replace(
                "targets: [claude]", "targets: [claude, copilot]"
            ),
            encoding="utf-8",
        )
        first = scope.apm("install", *scope.flags, "--no-policy", str(bundle))
    else:
        first = scope.install(bundle)
    assert _registered(scope.settings) is None, _evidence(first)
    assert _unapproved_scripts(scope) == [], _evidence(first)
    (bundle / "skills" / "s" / "run.sh").write_text("#!/bin/sh\necho changed\n", "utf-8")
    _rehash(bundle, "skills/s/run.sh")

    result = scope.apm("install", *scope.flags, "--no-policy")

    assert result.returncode == 0, _evidence(result)
    assert _registered(scope.settings) is None, _evidence(result)
    loose = [
        rel
        for rel in (".agents/skills/s", ".claude/skills/s", ".github/skills/s")
        if (scope.root / rel).exists()
    ]
    assert loose == [], _evidence(result)
    assert _unapproved_scripts(scope) == [], _evidence(result)
    assert _hook_references(scope) == [], _evidence(result)


@pytest.mark.parametrize("scope_name", ["project", "user"])
def test_a_waiting_native_plugin_keeps_its_decision_on_a_frozen_reinstall(
    tmp_path: Path, apm_binary_path: Path, scope_name: str
) -> None:
    """#7186 with #7197: a frozen re-install judges again the locked row of a native
    plugin that waits for the package trust (its only executable) and reaches the
    recorded decision: it exits 0, the plugin stays unregistered and the lock keeps its
    bytes. ``apm audit --ci`` reaches the same decision at project scope."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle = _frontmatter_hooked(scope.world)
    _gated(scope)
    # Declared: a bundle named on the command line waits on 1.0.0's local-bundle route
    # instead, which locks nothing it did not deploy (#7186).
    manifest = load_yaml(scope.manifest)
    manifest["dependencies"] = {"apm": [str(bundle)]}
    dump_yaml(manifest, scope.manifest)
    parked = scope.apm("install", *scope.flags, "--no-policy")
    assert parked.returncode == 0 and _registered(scope.settings) is None, _evidence(parked)
    lock = scope.manifest.parent / "apm.lock.yaml"
    recorded = lock.read_bytes()

    frozen = scope.apm("install", *scope.flags, "--no-policy", "--frozen")

    assert frozen.returncode == 0, _evidence(frozen)
    assert _registered(scope.settings) is None, _evidence(frozen)
    assert lock.read_bytes() == recorded, _evidence(frozen)
    assert _unapproved_scripts(scope) == [], _evidence(frozen)
    if not scope.user:
        audit = scope.apm("audit", "--ci")
        assert audit.returncode == 0, _evidence(audit)


def _skill_copies(scope: _Scope) -> dict[str, list[Path]]:
    """Each place a harness would load skill ``s`` from at this scope: its own skills
    folder (from KNOWN_TARGETS) and, when its settings enable it, the native plugin."""
    from apm_cli.integration.targets import KNOWN_TARGETS

    copies: dict[str, list[Path]] = {}
    for name, settings in (("claude", scope.settings), ("copilot", scope.root / _COPILOT)):
        target = KNOWN_TARGETS[name]
        skills = target.primitives["skills"]
        base = skills.deploy_root or (
            target.user_root_dir if scope.user and target.user_root_dir else target.root_dir
        )
        found = [p for p in [scope.root / base / skills.subdir / "s"] if p.exists()]
        if settings.is_file():
            enabled = json.loads(settings.read_text(encoding="utf-8")).get("enabledPlugins") or {}
            if any(key.startswith(f"{_PLUGIN}@") and on for key, on in enabled.items()):
                found.append(scope.root / ".agents" / "plugins" / _PLUGIN / "skills" / "s")
        copies[name] = found
    return copies


@pytest.mark.parametrize("scope_name", ["project", "user"])
def test_one_install_for_claude_and_copilot_parks_both_then_loads_each_once(
    tmp_path: Path, apm_binary_path: Path, scope_name: str
) -> None:
    """#7186 D6=B with #7197: one install of a bundle that needs approval, into a
    manifest that targets Claude and Copilot, loads it for neither harness, writes no
    unapproved byte outside APM's stores, and `apm approve --pending` and the printed
    remedy name the bundle once. After the printed approval, each harness loads the
    bundle's files from exactly one place, with the approved bytes."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle = _frontmatter_hooked(scope.world)
    _gated(scope)
    scope.manifest.write_text(
        scope.manifest.read_text(encoding="utf-8").replace(
            "targets: [claude]", "targets: [claude, copilot]"
        ),
        encoding="utf-8",
    )

    parked = scope.apm("install", *scope.flags, "--no-policy", str(bundle))

    text = " ".join((parked.stdout + parked.stderr).split())
    assert parked.returncode == 0, _evidence(parked)
    assert _skill_copies(scope) == {"claude": [], "copilot": []}, _evidence(parked)
    assert _unapproved_scripts(scope) == [], _evidence(parked)
    assert _hook_references(scope) == [], _evidence(parked)
    assert len(_APPROVE.findall(text)) <= 1, text
    command, listed = _approval(scope, text)
    assert listed.count(f"apm approve {' '.join([*scope.flags, ''])}") == 1, listed
    approved = scope.apm(*command)
    assert approved.returncode == 0, _evidence(approved)
    loaded = _load(scope, bundle, "install", *scope.flags, "--no-policy", str(bundle))
    assert loaded.returncode == 0, _evidence(loaded)
    copies = _skill_copies(scope)
    assert {name: len(found) for name, found in copies.items()} == {"claude": 1, "copilot": 1}, (
        copies
    )
    for found in copies.values():
        assert (found[0] / "run.sh").read_bytes() == b"#!/bin/sh\necho hi\n", found


@pytest.mark.parametrize("scope_name", ["project", "user"])
def test_a_trusted_native_plugin_whose_bundle_file_changes_waits_again(
    tmp_path: Path, apm_binary_path: Path, scope_name: str
) -> None:
    """#7186 with #7197: the approval binds every file of the bundle. A re-sealed
    bundle whose run.sh changed after approval is not served from the approved state:
    the next install unregisters the plugin until it is approved again, so the changed
    file never runs from the plugin root."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle = _frontmatter_hooked(scope.world)
    _gated(scope)
    parked = scope.install(bundle)
    command, _ = _approval(scope, " ".join((parked.stdout + parked.stderr).split()))
    assert scope.apm(*command).returncode == 0
    loaded = _load(scope, bundle)
    assert _registered(scope.settings) is not None, _evidence(loaded)
    (bundle / "skills" / "s" / "run.sh").write_text("#!/bin/sh\necho changed\n", "utf-8")
    _rehash(bundle, "skills/s/run.sh")

    result = scope.apm("install", *scope.flags, "--no-policy")

    plugin = scope.root / ".agents" / "plugins" / _PLUGIN
    copilot = scope.root / _COPILOT
    assert _registered(scope.settings) is None, _evidence(result)
    assert not copilot.is_file() or _ours(copilot) == [], _evidence(result)
    deployed = [p for p in plugin.rglob("run.sh") if p.read_bytes() != b"#!/bin/sh\necho hi\n"]
    assert deployed == [], _evidence(result)
    loose = [
        rel
        for rel in (".agents/skills/s", ".claude/skills/s", ".github/skills/s")
        if (scope.root / rel).exists()
    ]
    assert loose == [], _evidence(result)
    assert _hook_references(scope) == [], _evidence(result)
    printed = " ".join((result.stdout + result.stderr).split())
    assert _APPROVE.search(printed) or "Trust one: apm approve" in printed, _evidence(result)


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


class _Roots:
    """The roots Law C watches for one project: the project, HOME and APM_HOME."""

    def __init__(self, scope: _Scope) -> None:
        self.project, self.home = scope.cwd, scope.world.home
        self.apm_home = Path(scope.world.env["APM_HOME"])
        self.env = scope.world.env


def _lock_row(scope: _Scope) -> dict:
    """The one dependency row the declared bundle wrote to the scope's lockfile."""
    from apm_cli.utils.yaml_io import load_yaml

    home = Path(scope.world.env["APM_HOME"])
    lock = home / "apm.lock.yaml" if scope.user else scope.root / "apm.lock.yaml"
    (row,) = load_yaml(lock)["dependencies"]
    return row


def test_a_declared_archive_reinstalls_as_a_no_op_and_re_extracts_when_it_changes(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """(2) An unchanged archive changes nothing on the next install; a repacked archive
    (new sha256) is extracted again, and the plugin copy follows its bytes."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle, _key = scope.world.pack()
    archive = _archive(bundle)
    _assert_whole_native(scope, scope.install(archive))
    roots = law_c.world_roots(_Roots(scope))
    before = law_c.capture(roots)

    again = scope.apm("install", "--no-policy")

    assert again.returncode == 0, _evidence(again)
    assert law_c.capture(roots) == before, _evidence(again)
    skill = bundle / "skills" / "s" / "SKILL.md"
    skill.write_text(skill.read_text(encoding="utf-8") + "Changed.\n", encoding="utf-8")
    _rehash(bundle, "skills/s/SKILL.md")
    archive.unlink()
    _archive(bundle)

    changed = scope.apm("install", "--no-policy")

    assert changed.returncode == 0, _evidence(changed)
    copy = scope.root / ".agents" / "plugins" / _PLUGIN / "skills" / "s" / "SKILL.md"
    assert copy.read_text(encoding="utf-8").endswith("Changed.\n"), _evidence(changed)


def test_an_archive_with_an_escaping_member_is_refused_before_any_write(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """(4) A member that leaves the bundle is refused by the archive guard; nothing is
    extracted, declared or registered."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle, _key = scope.world.pack()
    archive = _archive(bundle)
    with zipfile.ZipFile(archive, "a") as handle:
        handle.writestr("../escaped.txt", "outside\n")
    manifest = scope.manifest.read_bytes() if scope.manifest.is_file() else None

    result = scope.install(archive)

    assert result.returncode != 0, _evidence(result)
    after = scope.manifest.read_bytes() if scope.manifest.is_file() else None
    assert after == manifest, _evidence(result)
    assert not list(tmp_path.rglob("escaped.txt")), _evidence(result)
    assert _registered(scope.settings) is None, _evidence(result)
    assert not (scope.root / "apm_modules").exists(), _evidence(result)


@pytest.mark.parametrize("scope_name", ["project", "user"])
def test_a_declared_archive_is_locked_by_its_path_like_a_folder(
    tmp_path: Path, apm_binary_path: Path, scope_name: str
) -> None:
    """(5) The lock records the archive by its local path, with the fields a folder's row
    has and no others."""
    folder_scope = _Scope(_World(tmp_path / "folder", apm_binary_path), scope_name)
    folder_bundle, _key = folder_scope.world.pack()
    _assert_whole_native(folder_scope, folder_scope.install(folder_bundle))
    scope = _Scope(_World(tmp_path / "archive", apm_binary_path), scope_name)
    bundle, _key = scope.world.pack()
    archive = _archive(bundle)

    result = scope.install(archive)

    _assert_whole_native(scope, result)
    row = _lock_row(scope)
    assert row["local_path"] == str(archive), row
    assert set(row) == set(_lock_row(folder_scope)), (row, _lock_row(folder_scope))


def test_pack_prints_the_relative_share_line_of_1_0_0(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """(1) `apm pack --format claude-plugin -o <dir>` prints the share line 1.0.0 printed:
    `apm install ./<dir>/<bundle>`, relative to where pack ran, never an absolute path."""
    world = _World(tmp_path / "world", apm_binary_path)
    bundle, _key = world.pack()
    source = bundle.parent.parent

    packed = world.apm(source, "pack", "--format", "claude-plugin", "-o", "shared")

    assert packed.returncode == 0, _evidence(packed)
    said = packed.stdout + packed.stderr
    lines = [line for line in said.splitlines() if "apm install" in line]
    assert len(lines) == 1, said
    (shared,) = sorted((source / "shared").glob(f"{_PLUGIN}-*"))
    assert lines[0].strip().endswith(f"Share with: apm install ./shared/{shared.name}"), lines
    assert str(source) not in lines[0], lines


@pytest.mark.parametrize("scope_name", ["project", "user"])
@pytest.mark.parametrize("form", ["archive", "tarball"])
def test_an_archive_install_leaves_no_unresolved_plugin_root_and_deploys_the_skill(
    tmp_path: Path, apm_binary_path: Path, scope_name: str, form: str
) -> None:
    """(6) From a `.zip` or `.tar.gz`, the plugin's skill is deployed in the plugin root,
    and no config outside a plugin root carries a literal ${CLAUDE_PLUGIN_ROOT}."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle, _key = scope.world.pack()

    result = scope.install(_target(bundle, form))

    plugin = _assert_whole_native(scope, result)
    skill = plugin / "skills" / "s" / "SKILL.md"
    assert skill.read_text(encoding="utf-8").endswith("Reply.\n"), _evidence(result)
    assert _unresolved(scope.root) == [], _evidence(result)
    assert _unresolved(scope.world.home) == [], _evidence(result)


def test_a_target_without_a_plugin_root_skips_the_server_with_one_warning(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """(2) QL ruling (a), 1.0.0's convention for content a target cannot run
    (targets-matrix.md): `apm install --target cursor <bundle>` exits 0, names the
    skipped server once with the variable and the remedy, installs the rest, writes no
    broken server entry; each run names it once (QL 15:56: no repeat-quiet leg)."""
    from apm_cli.integration.targets import KNOWN_TARGETS

    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle, _key = scope.world.pack()
    install = ("install", "--target", "cursor", str(bundle))

    result = scope.apm(*install)

    assert result.returncode == 0, _evidence(result)
    said = (result.stdout + result.stderr).splitlines()
    warned = [line for line in said if _SERVER in line]
    assert len(warned) == 1 and warned[0].lstrip().startswith("[!] "), _evidence(result)
    line = " ".join(warned[0].split())
    assert _SERVER in line and _VARIABLE in line and "Declare the bundle folder" in line, line
    skills = scope.root / KNOWN_TARGETS["cursor"].skills_rel_root
    assert (skills / "s" / "SKILL.md").is_file(), _evidence(result)
    configs = [*scope.root.joinpath(".cursor").rglob("*.json"), *scope.world.home.rglob("mcp.json")]
    for config in configs:
        assert _SERVER not in config.read_text(encoding="utf-8", errors="replace"), config

    again = scope.apm(*install)

    assert again.returncode == 0, _evidence(again)
    repeated = [line for line in (again.stdout + again.stderr).splitlines() if _SERVER in line]
    assert len(repeated) == 1, _evidence(again)  # one line per run, never a duplicate


def _configs_outside_plugins(root: Path) -> dict[str, str]:
    """Every config a harness reads under *root*: not plugin roots, caches, the bundle
    source, or APM's own records (``.apm/`` receipts, which run nothing)."""
    found = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if not path.is_file() or path.suffix not in (".json", ".toml", ".yml", ".yaml"):
            continue
        if rel.startswith(".apm/") or any(
            part in rel for part in ("plugins/", "apm_modules/", "source/", ".git/")
        ):
            continue
        found[rel] = path.read_text(encoding="utf-8", errors="replace")
    return found


@pytest.mark.parametrize("scope_name", ["project", "user"])
def test_denying_an_approved_bundle_leaves_nothing_of_it_active(
    tmp_path: Path, apm_binary_path: Path, scope_name: str
) -> None:
    """(5) With the executable gate on, `apm approve <bundle>` then `apm install`
    registers the plugin; `apm deny <bundle>` (the CLI revoke) then `apm install` leaves
    nothing active: no enabled plugin, no bundle hook, no server entry. The output names
    the park and its remedy (`apm policy explain`, the documented one for a deny)."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle, _key = scope.world.pack()
    scope.manifest.write_text(
        scope.manifest.read_text(encoding="utf-8") + "executables: {}\n", encoding="utf-8"
    )
    parked = scope.install(bundle)
    assert parked.returncode == 0 and _registered(scope.settings) is None, _evidence(parked)
    command, _ = _approval(scope, " ".join((parked.stdout + parked.stderr).split()))
    approved = scope.apm(*command)
    assert approved.returncode == 0, _evidence(approved)
    registered = _load(scope, bundle)
    assert registered.returncode == 0, _evidence(registered)
    assert _registered(scope.settings) is not None, _evidence(registered)

    denied = scope.apm("deny", *scope.flags, str(bundle))
    result = scope.apm("install", *scope.flags, "--no-policy")

    assert denied.returncode == 0 and result.returncode == 0, _evidence(result)
    settings = json.loads(scope.settings.read_text(encoding="utf-8"))
    enabled = settings.get("enabledPlugins") or {}
    assert not [k for k, v in enabled.items() if k.startswith(f"{_PLUGIN}@") and v], enabled
    for rel, text in _configs_outside_plugins(scope.root).items():
        assert "scripts/start.sh" not in text, rel
        assert f'"{_SERVER}"' not in text, rel
    assert _SERVER not in _loose_servers(scope), _evidence(result)
    text = " ".join((result.stdout + result.stderr).split())
    assert "Parked native plugin" in text and "apm policy explain" in text, text


@pytest.mark.parametrize("gate", ["gate-off", "gate-on"])
def test_codex_gets_the_bundle_hook_as_1_0_0_did_and_skips_the_plugin_root_server(
    tmp_path: Path, apm_binary_path: Path, gate: str
) -> None:
    """(7) codex, as v1.0.0: an explicit --target codex deploys the hooked bundle's hook
    (its script path resolved, the script executable) with the gate off, and parks it
    with the gate on. The MCP server (pack-mcp) runs from ${CLAUDE_PLUGIN_ROOT}, which
    codex never sets: it is skipped, named once, with no codex MCP entry; no literal
    variable is written anywhere in the project, and the skill is deployed."""
    import os
    import stat as stat_mod

    from apm_cli.integration.targets import KNOWN_TARGETS

    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    if gate == "gate-on":
        scope.manifest.write_text(
            scope.manifest.read_text(encoding="utf-8") + "executables: {}\n", encoding="utf-8"
        )
    bundle, _key = scope.world.pack()

    result = scope.apm("install", "--target", "codex", str(bundle))

    assert result.returncode == 0, _evidence(result)
    said = (result.stdout + result.stderr).splitlines()
    assert len([line for line in said if f"'{_SERVER}'" in line]) == 1, _evidence(result)
    codex = scope.root / KNOWN_TARGETS["codex"].root_dir
    for path in (p for p in codex.rglob("*") if p.is_file()) if codex.is_dir() else ():
        assert _SERVER not in path.read_text(encoding="utf-8", errors="replace"), path
    for path in scope.root.rglob("*"):
        if path.is_file() and "apm_modules" not in path.parts and ".git" not in path.parts:
            assert _VARIABLE not in path.read_text(encoding="utf-8", errors="replace"), path
    skills = scope.root / KNOWN_TARGETS["codex"].skills_rel_root
    assert (skills / "s" / "SKILL.md").is_file(), _evidence(result)
    hooks = codex / "hooks.json"
    text = hooks.read_text(encoding="utf-8") if hooks.is_file() else ""
    commands = re.findall(r'"command":\s*"([^"]*start\.sh[^"]*)"', text)
    if gate == "gate-on":  # parked until approved, as v1.0.0 parks it
        assert commands == [], text
        assert not [p for p in scope.root.rglob("start.sh") if "apm_modules" not in p.parts]
        pending = scope.apm("approve", "--pending")
        assert "rh-pack" in pending.stdout + pending.stderr, _evidence(pending)
        return
    assert len(commands) == 1, (text, _evidence(result))
    script = Path(commands[0].split()[0].strip("'"))
    script = script if script.is_absolute() else scope.root / script
    assert script.is_file(), (commands, _evidence(result))
    assert script.read_bytes() == b"#!/bin/sh\necho hi\n"
    assert os.name == "nt" or script.stat().st_mode & stat_mod.S_IXUSR, oct(script.stat().st_mode)


_DIGEST = re.compile(r"[0-9a-f]{64}")


def _outcome(scope: _Scope, result) -> tuple:
    """What an install left, comparable across two worlds: every file outside the plugin
    copy, caches and APM's records (world paths, marketplace ids and digests masked), the
    lock row's fields, and whether Claude loads the plugin natively."""
    assert result.returncode == 0, _evidence(result)
    said = result.stdout + result.stderr
    assert "[x]" not in said and "Traceback" not in said, _evidence(result)
    world = str(scope.world.home.parent)
    files = {}
    for path in sorted(scope.root.rglob("*")):
        rel = path.relative_to(scope.root).as_posix()
        skipped = ("apm_modules/", ".git/", f".agents/plugins/{_PLUGIN}/", "source/")
        if not path.is_file() or rel.startswith((".apm/", ".apm-local/")):
            continue
        if any(s in rel for s in skipped):
            continue
        text = path.read_text(encoding="utf-8", errors="replace").replace(world, "<W>")
        text = _DIGEST.sub("<h>", re.sub(r"apm-[pu]-[0-9a-f]{8}", "apm-x", text))
        files[rel] = text
    files.pop("apm.lock.yaml", None)
    return files, sorted(_lock_row(scope)), _registered(scope.settings) is not None


def _same_outcome(outcome: tuple, control: tuple, result) -> None:
    """*outcome* equals *control*, naming only what differs."""
    files, control_files = outcome[0], control[0]
    differ = {
        rel: (files.get(rel), control_files.get(rel))
        for rel in sorted(set(files) | set(control_files))
        if files.get(rel) != control_files.get(rel)
    }
    assert not differ, (differ, _evidence(result))
    assert outcome[1:] == control[1:], (outcome[1:], control[1:], _evidence(result))


def _with_manifest(bundle: Path, **fields) -> None:
    """Set *fields* in the bundle's root plugin.json and re-seal it."""
    manifest = json.loads((bundle / "plugin.json").read_text(encoding="utf-8"))
    manifest.update(fields)
    (bundle / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    _rehash(bundle, "plugin.json")


@pytest.mark.parametrize("scope_name", ["project", "user"])
def test_an_empty_hooks_object_installs_like_the_same_hookless_bundle(
    tmp_path: Path, apm_binary_path: Path, scope_name: str
) -> None:
    """(3) `"hooks": {}` in plugin.json declares no hook: the bundle routes and deploys
    exactly as the same hook-less bundle without the field (native at -g, as the
    hook-less project cell at project scope), with no error. The one allowed
    difference is 1.0.0's declared route writing `.claude/settings.json` with an empty
    `hooks` map (QL ruling (a)): it may exist, but it carries no hook entry."""
    plain = _Scope(_World(tmp_path / "plain", apm_binary_path), scope_name)
    control = _outcome(plain, plain.install(_hookless(plain.world)))
    scope = _Scope(_World(tmp_path / "empty", apm_binary_path), scope_name)
    bundle = _hookless(scope.world)
    _with_manifest(bundle, hooks={})

    result = scope.install(bundle)

    assert result.returncode == 0 and "Traceback" not in result.stderr, _evidence(result)
    outcome = _outcome(scope, result)
    settings = outcome[0].get(".claude/settings.json")
    if settings is not None and ".claude/settings.json" not in control[0]:
        del outcome[0][".claude/settings.json"]
        assert not json.loads(settings).get("hooks"), settings
        told = " ".join((result.stdout + result.stderr).split())
        skipped = "Hook file hooks.json contributed no entries to claude settings; skipped."
        assert skipped in told, _evidence(result)
    _same_outcome(outcome, control, result)
    assert control[2] is (scope.user or control[2]), control


@pytest.mark.parametrize("scope_name", ["project", "user"])
def test_lsp_servers_named_by_a_file_path_install_like_the_inline_object(
    tmp_path: Path, apm_binary_path: Path, scope_name: str
) -> None:
    """(4) `"lspServers": "./.lsp.json"` (a path, as Claude allows) installs exactly as
    the same servers inline, with no error and no unresolved ${CLAUDE_PLUGIN_ROOT}
    outside a plugin root. It adds no LSP routing of its own."""
    servers = {"pylsp": {"command": "pylsp", "args": []}}
    inline = _Scope(_World(tmp_path / "inline", apm_binary_path), scope_name)
    inline_bundle = _hookless(inline.world)
    _with_manifest(inline_bundle, lspServers=servers)
    control = _outcome(inline, inline.install(inline_bundle))
    scope = _Scope(_World(tmp_path / "path", apm_binary_path), scope_name)
    bundle = _hookless(scope.world)
    (bundle / ".lsp.json").write_text(json.dumps(servers), encoding="utf-8")
    _rehash(bundle, ".lsp.json")
    _with_manifest(bundle, lspServers="./.lsp.json")

    result = scope.install(bundle)

    assert result.returncode == 0 and "Traceback" not in result.stderr, _evidence(result)
    _same_outcome(_outcome(scope, result), control, result)
    assert _unresolved(scope.root) == [], _evidence(result)


def _hooked_with_server(world: _World) -> Path:
    """A packed bundle with a hook and an MCP server that do not run from the plugin
    root, so the local-bundle route records both classes for its exact content."""
    source = world.work / "hooked-server"
    (source / ".apm" / "skills" / "s").mkdir(parents=True)
    (source / ".apm" / "skills" / "s" / "SKILL.md").write_text(
        "---\nname: s\ndescription: marker\n---\nReply.\n", encoding="utf-8"
    )
    (source / ".apm" / "hooks").mkdir(parents=True)
    hook = {"type": "command", "command": "echo hi"}
    (source / ".apm" / "hooks" / "start.json").write_text(
        json.dumps({"hooks": {"SessionStart": [{"hooks": [hook]}]}}), encoding="utf-8"
    )
    server = {"name": _SERVER, "registry": False, "transport": "stdio", "command": "srv"}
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
    return bundle


def _frontmatter_hooked_beside_plain(world: _World) -> Path:
    """A packed bundle whose skill ``s`` runs a frontmatter hook from the plugin root
    beside a plain skill ``t``: its sealed root plugin.json is its only manifest."""
    source = world.work / "frontmatter-hooked"
    skills = source / ".apm" / "skills"
    hooks = (
        "hooks:\n  PreToolUse:\n    - matcher: Bash\n      hooks:\n"
        "        - type: command\n          command: ${CLAUDE_PLUGIN_ROOT}/skills/s/fm.sh\n"
    )
    (skills / "s").mkdir(parents=True)
    (skills / "s" / "SKILL.md").write_text(
        f"---\nname: s\ndescription: marker\n{hooks}---\nReply.\n", encoding="utf-8"
    )
    (skills / "s" / "fm.sh").write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    (skills / "s" / "fm.sh").chmod(0o755)
    (skills / "t").mkdir(parents=True)
    (skills / "t" / "SKILL.md").write_text(
        "---\nname: t\ndescription: second\n---\nSecond.\n", encoding="utf-8"
    )
    (source / "apm.yml").write_text(
        f"name: {_PLUGIN}\nversion: 1.0.0\nlicense: MIT\ndescription: d\n"
        "targets: [claude]\ndependencies:\n  apm: []\n",
        encoding="utf-8",
    )
    for args in (("install", "--no-policy"), ("pack", "--format", "claude-plugin", "-o", "dist")):
        result = world.apm(source, *args)
        assert result.returncode == 0, _evidence(result)
    (bundle,) = sorted((source / "dist").glob(f"{_PLUGIN}-*"))
    return bundle


_APPROVED = ("approved", "approved-plugin-root-server", "approved-frontmatter-hook")


@pytest.mark.parametrize("case", [*_APPROVED, "bytes-changed", "class-missing"])
@pytest.mark.parametrize("scope_name", ["project", "user"])
def test_a_bundle_held_at_its_first_install_converges_on_its_exact_content_key(
    tmp_path: Path, apm_binary_path: Path, scope_name: str, case: str
) -> None:
    """#7186 with the executables gate: a bundle whose native plugin is not admitted
    installs by 1.0.0's local-bundle route (nothing declared, its server not written).
    `apm approve` of the exact-content key `apm approve --pending` prints, then
    `apm install <bundle>` again, loads it natively with nothing left parked. A grant
    that misses a class the plugin makes live, or bytes changed after the grant, keeps
    it on that route with nothing declared."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    # A server run from the plugin root is skipped by that route, yet its class is in
    # the key it prints: approving that key converges the plugin that runs it.
    plugin_root = case == "approved-plugin-root-server"
    bundle = (
        scope.world.pack()[0]
        if plugin_root
        else _frontmatter_hooked_beside_plain(scope.world)
        if case == "approved-frontmatter-hook"
        else _hooked_with_server(scope.world)
    )
    _gated(scope)
    manifest = scope.manifest.read_bytes()

    held = scope.install(bundle)

    assert held.returncode == 0, _evidence(held)
    assert _registered(scope.settings) is None, _evidence(held)
    assert scope.manifest.read_bytes() == manifest, _evidence(held)
    if not scope.user:  # apm audit judges a project
        audit = scope.apm("audit", "--ci")
        assert audit.returncode == 0, _evidence(audit)
    command, _ = _approval(scope, " ".join((held.stdout + held.stderr).split()))
    if case == "class-missing":
        scope.grant(command[-1], types=("hooks",))
    else:
        assert scope.apm(*command).returncode == 0
    if case == "bytes-changed":
        (bundle / "skills" / "s" / "SKILL.md").write_text(
            "---\nname: s\ndescription: marker\n---\nChanged.\n", encoding="utf-8"
        )
        _rehash(bundle, "skills/s/SKILL.md")
    granted = scope.manifest.read_bytes()

    again = scope.install(bundle)

    assert again.returncode == 0, _evidence(again)
    if case not in _APPROVED:
        assert _registered(scope.settings) is None, _evidence(again)
        assert scope.manifest.read_bytes() == granted, _evidence(again)
        return
    text = " ".join((again.stdout + again.stderr).split())
    assert _registered(scope.settings) is not None, _evidence(again)
    assert str(bundle) in scope.manifest.read_text(encoding="utf-8"), _evidence(again)
    assert "parked" not in text.lower(), text
    assert _skill_copies(scope)["claude"] == [
        scope.root / ".agents" / "plugins" / _PLUGIN / "skills" / "s"
    ], _evidence(again)
    lock = (scope.manifest.parent / "apm.lock.yaml").read_bytes()
    noop = scope.apm("install", *scope.flags, "--no-policy")
    assert noop.returncode == 0 and "parked" not in noop.stdout.lower(), _evidence(noop)
    assert (scope.manifest.parent / "apm.lock.yaml").read_bytes() == lock
    frozen = scope.apm("install", *scope.flags, "--no-policy", "--frozen")
    assert frozen.returncode == 0, _evidence(frozen)
    assert (scope.manifest.parent / "apm.lock.yaml").read_bytes() == lock
    assert _registered(scope.settings) is not None, _evidence(frozen)
    if not scope.user:  # I3: the audit replays the native plugin the lock records
        audit = scope.apm("audit", "--ci")
        assert audit.returncode == 0, _evidence(audit)
        assert "Run 'apm install'" not in audit.stdout + audit.stderr, _evidence(audit)
    # One candidate key set (H1c): explain and --pending judge the exact-content grant the
    # gate admitted the plugin by, naming it; a deny on the declared path still wins.
    explained = scope.apm("policy", "explain", *scope.flags, str(bundle))
    said = " ".join((explained.stdout + explained.stderr).split())
    assert explained.returncode == 0, said
    assert "verdict: allowed" in said and f"granted by: {command[-1]}" in said, said
    pending = scope.apm("approve", *scope.flags, "--pending")
    assert "All packages with executables are approved." in pending.stdout, _evidence(pending)
    if case == "approved":  # the deny control
        denied = scope.apm("deny", *scope.flags, str(bundle))
        assert denied.returncode == 0, _evidence(denied)
        blocked = scope.apm("policy", "explain", *scope.flags, str(bundle))
        assert "verdict: blocked" in " ".join(blocked.stdout.split()), _evidence(blocked)
