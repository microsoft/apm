"""A bundle's executables follow its native Claude plugin and that plugin's approval (#7186).

D6 = B: Claude targets take the native route; the loose route's contract is proven on
Copilot (test_claude_plugin_bundle_lsp_root_guard.py, the Copilot cells of
test_local_bundle_frontmatter_hooks_lifecycle.py). These are the Claude native legs
of the same promises:

- an approved LSP server run from ``${CLAUDE_PLUGIN_ROOT}`` loads from the registered
  plugin, and nothing outside it carries the variable unresolved;
- a type-less command server and a url-only server reach the plugin as written, and
  no loose server entry is written;
- a target dropped from ``targets:`` loses the plugin's declaration, while the target
  still named keeps it;
- a denied plugin under a relocated Claude root (``CLAUDE_CONFIG_DIR``) leaves nothing
  of it active there;
- native registration writes nothing outside APM's own plugin copy, APM's state and
  the settings entry, and never opens the default or an unresolvable root.
"""

from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path

import pytest

from tests.integration._claude_plugin_bundle_kit import (
    _PLUGIN,
    _SERVER,
    _VARIABLE,
    _evidence,
    _registered,
    _Scope,
    _unresolved,
    _World,
)
from tests.integration.test_claude_plugin_bundle_lsp_root_guard import _lsp_bundle

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-outcome.status_matches_state"),
]


def _enabled(settings: Path) -> dict[str, bool]:
    """``enabledPlugins`` of a Claude or Copilot settings file ({} when absent)."""
    if not settings.is_file():
        return {}
    return dict(json.loads(settings.read_text(encoding="utf-8")).get("enabledPlugins") or {})


def _on(settings: Path, plugin: str) -> list[str]:
    return [
        key for key, value in _enabled(settings).items() if key.startswith(f"{plugin}@") and value
    ]


def _regular_files(*roots: Path) -> dict[str, bytes]:
    """Every regular file under *roots* (FIFOs and other specials are never opened)."""
    found = {}
    for root in roots:
        for path in root.rglob("*"):
            if stat.S_ISREG(path.lstat().st_mode):
                found[path.as_posix()] = path.read_bytes()
    return found


def test_an_approved_plugin_root_lsp_server_loads_from_the_native_plugin(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Native leg of lsp_root_guard's approved-server cell: with the executables gate
    on, the plugin parks until approved; once approved it registers whole and Claude
    starts the server from the plugin root, never from a loose entry."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle = _lsp_bundle(scope.world)
    scope.manifest.write_text(
        scope.manifest.read_text(encoding="utf-8") + "executables: {}\n", encoding="utf-8"
    )

    held = scope.install(bundle)
    assert held.returncode == 0, _evidence(held)
    assert _on(scope.settings, "rh-lsp") == [], _evidence(held)
    # Not yet approved, it takes main's route and prints its exact-content key.
    (key,) = set(re.findall(r"apm approve '([^']+)'", held.stdout))
    approved = scope.apm("approve", key)
    assert approved.returncode == 0, _evidence(approved)
    result = scope.install(bundle)

    assert result.returncode == 0, _evidence(result)
    assert len(_on(scope.settings, "rh-lsp")) == 1, _evidence(result)
    plugin = scope.root / ".agents" / "plugins" / "rh-lsp"
    servers = json.loads((plugin / ".lsp.json").read_text(encoding="utf-8"))
    assert servers["pack-lsp"]["args"] == [f"{_VARIABLE}/skills/s/server.js"], servers
    assert servers["ok-lsp"]["args"] == ["ok-server.js"], servers
    assert (plugin / "skills" / "s" / "SKILL.md").is_file(), _evidence(result)
    assert not (scope.root / ".claude" / "skills").exists(), _evidence(result)
    assert _unresolved(scope.root) == [], _evidence(result)


def test_a_type_less_and_a_url_only_server_reach_the_native_plugin_as_written(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Native leg of lsp_root_guard's type-less cell: Claude reads the plugin's
    .mcp.json itself, so APM passes both servers through byte for byte (no type
    inferred, the url-only server kept) and writes no loose server entry."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    source = scope.world.work / "url-source"
    (source / ".apm" / "skills" / "s").mkdir(parents=True)
    (source / ".apm" / "skills" / "s" / "SKILL.md").write_text(
        "---\nname: s\ndescription: d\n---\n# s\n", encoding="utf-8"
    )
    (source / "apm.yml").write_text(
        "name: rh-url\nversion: 1.0.0\nlicense: MIT\ndescription: d\ntargets: [claude]\n"
        "dependencies:\n  apm: []\n",
        encoding="utf-8",
    )
    servers = {
        "cmd-only": {"command": "node", "args": ["server.js"]},
        "url-only": {"url": "https://example.com/mcp"},
    }
    (source / ".mcp.json").write_text(json.dumps({"mcpServers": servers}), "utf-8")
    for args in (("install", "--no-policy"), ("pack", "--format", "claude-plugin", "-o", "dist")):
        assert scope.world.apm(source, *args).returncode == 0
    (bundle,) = sorted((source / "dist").glob("rh-url-*"))

    result = scope.install(bundle)

    assert result.returncode == 0, _evidence(result)
    assert len(_on(scope.settings, "rh-url")) == 1, _evidence(result)
    written = scope.root / ".agents" / "plugins" / "rh-url" / ".mcp.json"
    assert written.read_bytes() == (bundle / ".mcp.json").read_bytes(), _evidence(result)
    deployed = json.loads(written.read_text(encoding="utf-8"))["mcpServers"]
    assert deployed["cmd-only"] == {"args": ["server.js"], "command": "node"}, deployed
    assert deployed["url-only"] == {"url": "https://example.com/mcp"}, deployed
    assert not (scope.root / ".mcp.json").exists(), _evidence(result)


def test_retargeting_from_claude_to_copilot_retires_only_the_claude_declaration(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Native leg of the frontmatter [retargeted] cell: dropping claude from targets
    removes the plugin's Claude declaration; Copilot, still named, keeps the plugin on,
    and apm audit --ci agrees with the result."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle, _key = scope.world.pack()
    installed = scope.install(bundle)
    assert installed.returncode == 0, _evidence(installed)
    plugin = (scope.root / ".agents" / "plugins" / _PLUGIN).resolve()
    assert _registered(scope.settings) == plugin, _evidence(installed)
    copilot = scope.root / ".github" / "copilot" / "settings.json"
    manifest = scope.manifest.read_text(encoding="utf-8")
    scope.manifest.write_text(
        manifest.replace("targets: [claude]", "targets: [copilot]"), encoding="utf-8"
    )
    before = _regular_files(scope.root)

    result = scope.apm("install", "--no-policy")

    assert result.returncode == 0, _evidence(result)
    assert _registered(scope.settings) is None, _evidence(result)
    assert _on(scope.settings, _PLUGIN) == [], scope.settings.read_text(encoding="utf-8")
    assert len(_on(copilot, _PLUGIN)) == 1, _evidence(result)
    assert (plugin / "skills" / "s" / "SKILL.md").is_file(), _evidence(result)
    after = _regular_files(scope.root)
    changed = sorted(
        rel
        for rel in (
            Path(path).relative_to(scope.root).as_posix()
            for path in set(before) | set(after)
            if before.get(path) != after.get(path)
        )
        if not rel.startswith(".git/")  # APM's own overlay state, never a harness config
    )
    assert changed == [".claude/settings.json", ".github/copilot/settings.json", "apm.lock.yaml"]
    audited = scope.apm("audit", "--ci")
    assert audited.returncode == 0, _evidence(audited)


def _relocated_user_scope(
    tmp_path: Path, apm_binary_path: Path, where: str = "outside-home"
) -> tuple[_Scope, Path]:
    """A user scope whose Claude root is CLAUDE_CONFIG_DIR, outside HOME or nested in it."""
    world = _World(tmp_path / "world", apm_binary_path)
    claude_root = (
        world.home / ".config" / "claude" if where == "nested-in-home" else tmp_path / "relocated"
    )
    claude_root.mkdir(parents=True)
    world.env["CLAUDE_CONFIG_DIR"] = str(claude_root)
    return _Scope(world, "user"), claude_root


@pytest.mark.parametrize("where", ["outside-home", "nested-in-home"])
def test_denying_a_native_plugin_under_a_relocated_claude_root_leaves_nothing_active(
    tmp_path: Path, apm_binary_path: Path, where: str
) -> None:
    """Native leg of the frontmatter relocated-root cell: under CLAUDE_CONFIG_DIR the
    approved plugin is declared in that root's settings; `apm deny` then `apm install -g`
    turns it off there, with no hook or server entry left, and HOME's default Claude
    root is never written."""
    scope, claude_root = _relocated_user_scope(tmp_path, apm_binary_path, where)
    bundle, _key = scope.world.pack()
    scope.manifest.write_text(
        scope.manifest.read_text(encoding="utf-8") + "executables: {}\n", encoding="utf-8"
    )
    held = scope.install(bundle)
    assert held.returncode == 0, _evidence(held)
    (key,) = set(re.findall(r"apm approve -g '([^']+)'", held.stdout))
    assert scope.apm("approve", "-g", key).returncode == 0
    registered = scope.install(bundle)
    relocated = claude_root / "settings.json"
    assert registered.returncode == 0, _evidence(registered)
    assert len(_on(relocated, _PLUGIN)) == 1, _evidence(registered)

    denied = scope.apm("deny", "-g", str(bundle))
    result = scope.apm("install", "-g", "--no-policy")

    assert denied.returncode == 0 and result.returncode == 0, _evidence(result)
    assert _on(relocated, _PLUGIN) == [], relocated.read_text(encoding="utf-8")
    for path in sorted(claude_root.rglob("*.json")):
        text = path.read_text(encoding="utf-8")
        assert "scripts/start.sh" not in text and f'"{_SERVER}"' not in text, path
    assert not (scope.world.home / ".claude" / "settings.json").exists(), _evidence(result)
    text = " ".join((result.stdout + result.stderr).split())
    assert "Parked native plugin" in text and "apm policy explain" in text, text


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
def test_native_registration_touches_nothing_outside_its_plugin_copy_and_settings(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A relocated Claude root and an unresolvable user root (two OneDrive mounts):
    `apm install -g <bundle>` writes only APM's plugin copy, APM's own state and the
    relocated settings entry, and opens no file in HOME's default Claude root or the
    mounts (each a named pipe there: opening one would block the install)."""
    scope, claude_root = _relocated_user_scope(tmp_path, apm_binary_path)
    home = scope.world.home
    sentinels = [home / ".claude" / "settings.json", home / ".claude.json"]
    for mount in ("OneDrive-Org", "OneDrive-SharedLibraries-Team"):
        sentinels.append(home / "Library" / "CloudStorage" / mount / "settings.json")
    for sentinel in sentinels:
        sentinel.parent.mkdir(parents=True, exist_ok=True)
        os.mkfifo(sentinel)
    bundle, _key = scope.world.pack()
    roots = (home, claude_root, bundle)
    before = _regular_files(*roots)

    result = scope.install(bundle)

    assert result.returncode == 0, _evidence(result)
    assert len(_on(claude_root / "settings.json", _PLUGIN)) == 1, _evidence(result)
    after = _regular_files(*roots)
    allowed = (
        (home / ".agents" / "plugins").as_posix() + "/",
        (home / ".apm").as_posix() + "/",
        Path(scope.world.env["APM_HOME"]).as_posix() + "/",
        Path(scope.world.env["APM_CACHE_DIR"]).as_posix() + "/",
    )
    changed = sorted(
        path for path in set(before) | set(after) if before.get(path) != after.get(path)
    )
    outside = [
        path
        for path in changed
        if not path.startswith(allowed) and path != (claude_root / "settings.json").as_posix()
    ]
    assert outside == [], (outside, _evidence(result))
    assert all(stat.S_ISFIFO(sentinel.lstat().st_mode) for sentinel in sentinels)


@pytest.mark.parametrize("where", ["under-home", "outside-home"])
@pytest.mark.parametrize("scope_name", ["project", "user"])
def test_a_linked_claude_settings_file_is_refused_in_a_project_and_followed_for_a_user(
    tmp_path: Path, apm_binary_path: Path, scope_name: str, where: str
) -> None:
    """I7 (#7186): a project's .claude/settings.json reached through a link is refused
    before any write, naming the link once (never as unreadable settings); a user's
    ~/.claude/settings.json linked into dotfiles is written through, keeping its keys."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle = scope.world.pack()[0]
    scope.manifest.write_text("name: c\nversion: 1.0.0\ntargets: [claude]\n", "utf-8")
    dotfiles = scope.world.home / "dotfiles" if where == "under-home" else tmp_path / "dotfiles"
    dotfiles.mkdir(parents=True)
    real = dotfiles / "settings.json"
    real.write_text('{"theme": "dark"}\n', "utf-8")
    link = scope.root / ".claude" / "settings.json"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(real)
    before = _regular_files(scope.root, scope.world.home, dotfiles)

    result = scope.apm("install", *scope.flags, "--no-policy", str(bundle))

    said = " ".join((result.stdout + result.stderr).split())
    assert link.is_symlink() and os.readlink(link) == str(real), said
    if not scope.user:
        assert result.returncode == 1, _evidence(result)
        refusal = f"Refusing to change native plugin state through a symlink: {link}"
        assert said.count(refusal) == 1, said
        assert "unreadable" not in said, said
        assert _regular_files(scope.root, scope.world.home, dotfiles) == before, said
        return
    assert result.returncode == 0, _evidence(result)
    written = json.loads(real.read_text(encoding="utf-8"))
    assert written["theme"] == "dark", written
    assert any(key.startswith("rh-pack@") for key in written["enabledPlugins"]), written
    assert str(real) in said or "~/dotfiles/settings.json" in said, said


@pytest.mark.parametrize("targets", ["claude", "claude, copilot"])
@pytest.mark.parametrize("kind", ["apm-tree", "dangling"])
@pytest.mark.parametrize("scope_name", ["project", "user"])
def test_a_linked_native_plugins_folder_is_refused_before_anything_is_written(
    tmp_path: Path, apm_binary_path: Path, scope_name: str, kind: str, targets: str
) -> None:
    """I7 (#7186): the folder a native install would change, .agents/plugins, reached
    through a link (into APM's own tree, or dangling) is refused before any write, by the
    dry run and the install alike, naming the link once. No lock, .gitignore, skill, hook,
    MCP or settings file appears, and the link and its target stay as they were."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle = scope.world.pack()[0]
    scope.manifest.write_text(f"name: c\nversion: 1.0.0\ntargets: [{targets}]\n", "utf-8")
    target = (scope.world.home / ".apm" / "linked") if scope.user else (tmp_path / "elsewhere")
    if kind == "apm-tree":
        target.mkdir(parents=True)
    link = scope.root / ".agents" / "plugins"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target, target_is_directory=True)
    roots = (scope.root, scope.world.home, tmp_path / "elsewhere")
    before = _regular_files(*roots)
    refusal = "Refusing to change native plugin state through a symlink"

    for extra in (("--dry-run",), ()):
        result = scope.apm("install", *scope.flags, "--no-policy", *extra, str(bundle))

        said = " ".join((result.stdout + result.stderr).split())
        assert result.returncode == 1, _evidence(result)
        assert said.count(refusal) == 1, said
        assert "Errno" not in said, said
        assert _regular_files(*roots) == before, said
        assert link.is_symlink() and os.readlink(link) == str(target)
    if kind == "dangling":
        assert not target.exists()
    else:
        assert list(target.iterdir()) == []


@pytest.mark.parametrize("kind", ["apm-tree", "dangling"])
@pytest.mark.parametrize("scope_name", ["project", "user"])
def test_a_declared_bundle_dry_run_names_the_linked_plugins_folder_refusal(
    tmp_path: Path, apm_binary_path: Path, scope_name: str, kind: str
) -> None:
    """#7294's preview contract on the declared route (#7186): with the bundle in apm.yml
    and .agents/plugins reached through a link, the install refuses it before any write
    and its dry run names the same cause once as "[!] Would fail:", writing nothing."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle = scope.world.pack()[0]
    scope.manifest.write_text(
        f"name: c\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    - {bundle}\n",
        "utf-8",
    )
    target = (scope.world.home / ".apm" / "linked") if scope.user else (tmp_path / "elsewhere")
    if kind == "apm-tree":
        target.mkdir(parents=True)
    link = scope.root / ".agents" / "plugins"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target, target_is_directory=True)
    roots = (scope.root, scope.world.home, tmp_path / "elsewhere")
    before = _regular_files(*roots)
    cause = f"Native plugin declaration failed: Refusing to change native plugin state through a symlink: {link}"

    planned = scope.apm("install", *scope.flags, "--no-policy", "--dry-run")
    installed = scope.apm("install", *scope.flags, "--no-policy")

    dry = " ".join((planned.stdout + planned.stderr).split())
    real = " ".join((installed.stdout + installed.stderr).split())
    assert planned.returncode == 0, dry
    assert dry.count(f"[!] Would fail: {cause}") == 1, dry
    assert installed.returncode == 1, real
    assert real.count(cause) == 1 and "Errno" not in real, real
    assert _regular_files(*roots) == before, real
    assert link.is_symlink() and os.readlink(link) == str(target)
