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
import shlex
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from apm_cli.install.local_bundle_flags import local_bundle_rejected_flags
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


def _bundle_bytes(bundle: Path) -> dict[str, bytes]:
    return {
        p.relative_to(bundle).as_posix(): p.read_bytes() for p in bundle.rglob("*") if p.is_file()
    }


def _git_checkout(source: Path) -> None:
    """Make the producer a clean git checkout of one commit (APM's own outputs ignored)."""
    for args in (("init", "-q"), ("add", "-A"), ("commit", "-q", "-m", "c")):
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
            cwd=source,
            check=True,
            capture_output=True,
            env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(source.parent)},
        )


def test_an_exact_content_approval_of_a_relative_bundle_holds_in_frozen_and_audit(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """I3 (#7186 review): a bundle declared by a relative path (``./dist/...``) and
    approved by its exact-content key registers, and install --frozen and audit --ci
    agree it is approved: every check resolves the path from the manifest root."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle = _lsp_bundle(scope.world)
    shutil.copytree(bundle, scope.root / "dist" / bundle.name)
    declared = f"./dist/{bundle.name}"
    scope.manifest.write_text(
        scope.manifest.read_text(encoding="utf-8") + "executables: {}\n", encoding="utf-8"
    )
    held = scope.apm("install", "--no-policy", "--target", "claude", declared)
    assert held.returncode == 0, _evidence(held)
    (key,) = set(re.findall(r"apm approve '([^']+)'", held.stdout))
    assert scope.apm("approve", key).returncode == 0
    result = scope.apm("install", "--no-policy", "--target", "claude", declared)
    assert result.returncode == 0, _evidence(result)
    assert len(_on(scope.settings, "rh-lsp")) == 1, _evidence(result)

    before = _regular_files(scope.root)
    frozen = scope.apm("install", "--frozen")
    audit = scope.apm("audit", "--ci")
    assert frozen.returncode == 0, _evidence(frozen)
    assert audit.returncode == 0, _evidence(audit)
    assert _regular_files(scope.root) == before

    # Its executable edited after the approval: the old exact-content key no longer
    # admits it, and install --frozen and audit --ci both refuse, writing nothing.
    servers = scope.root / "dist" / bundle.name / ".lsp.json"
    text = servers.read_text(encoding="utf-8")
    assert "ok-server.js" in text, text
    servers.write_text(text.replace("ok-server.js", "edited-server.js"), encoding="utf-8")
    before = _regular_files(scope.root)
    frozen = scope.apm("install", "--frozen")
    audit = scope.apm("audit", "--ci")
    assert frozen.returncode != 0, _evidence(frozen)
    assert audit.returncode != 0, _evidence(audit)
    assert _regular_files(scope.root) == before


@pytest.mark.parametrize("where", ["dist", "home"])
@pytest.mark.parametrize("edited", [True, False], ids=["edited", "untouched"])
def test_an_approval_never_admits_a_hook_script_changed_after_it(
    tmp_path: Path, apm_binary_path: Path, edited: bool, where: str
) -> None:
    """Consent holds for the approved bytes only (#7186): a declared ./dist bundle
    approved by its exact-content key whose hook script then changes by one byte is
    refused by install --frozen, and the printed remedy run verbatim deploys nothing of
    the change: it waits for a fresh approval. Control: untouched bytes stay admitted.
    A bundle declared under ``~`` is keyed by its expanded path alike."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle, _key = scope.world.pack()
    folder = scope.root / "dist" if where == "dist" else scope.world.home / "bundles"
    shutil.copytree(bundle, folder / bundle.name)
    declared = f"./dist/{bundle.name}" if where == "dist" else f"~/bundles/{bundle.name}"
    scope.manifest.write_text(
        scope.manifest.read_text(encoding="utf-8") + "executables: {}\n", encoding="utf-8"
    )
    held = scope.apm("install", "--no-policy", "--target", "claude", declared)
    assert held.returncode == 0, _evidence(held)
    (key,) = set(re.findall(r"apm approve '([^']+)'", held.stdout))
    approved = scope.apm("approve", key)
    assert approved.returncode == 0, _evidence(approved)
    first = scope.apm("install", "--no-policy", "--target", "claude", declared)
    assert first.returncode == 0, _evidence(first)
    deployed = scope.root / ".agents" / "plugins" / "rh-pack" / "scripts" / "start.sh"
    assert deployed.read_bytes() == b"#!/bin/sh\necho hi\n", _evidence(first)

    if not edited:
        frozen = scope.apm("install", "--frozen")
        assert frozen.returncode == 0, _evidence(frozen)
        assert deployed.read_bytes() == b"#!/bin/sh\necho hi\n", _evidence(frozen)
        return
    script = folder / bundle.name / "scripts" / "start.sh"
    script.write_bytes(script.read_bytes().replace(b"hi", b"ho"))
    frozen = scope.apm("install", "--frozen")
    assert frozen.returncode != 0, _evidence(frozen)
    (remedy,) = set(re.findall(r"run '(apm install[^']*)'", frozen.stdout + frozen.stderr))
    rerun = scope.apm(*shlex.split(remedy)[1:])

    assert b"ho" not in (deployed.read_bytes() if deployed.is_file() else b""), _evidence(rerun)
    pending = scope.apm("approve", "--pending")
    assert "rh-pack" in pending.stdout + pending.stderr, _evidence(pending)


@pytest.mark.skipif(os.name == "nt", reason="needs POSIX directory permissions")
def test_a_failed_native_registration_leaves_the_lock_as_it_was(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """I7 (#7186 review): a native registration that fails after the lock commit (the
    plugins folder cannot take the copy) restores the previous lock byte for byte: the
    bundle's MCP server, which reached no harness config, is never recorded."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    plain = scope.world.work / "plain"
    (plain / ".apm" / "skills" / "p").mkdir(parents=True)
    (plain / ".apm" / "skills" / "p" / "SKILL.md").write_text(
        "---\nname: p\ndescription: d\n---\nReply.\n", encoding="utf-8"
    )
    (plain / "apm.yml").write_text("name: plain\nversion: 1.0.0\n", encoding="utf-8")
    seeded = scope.apm("install", "--no-policy", str(plain))
    assert seeded.returncode == 0, _evidence(seeded)
    lock = scope.root / "apm.lock.yaml"
    before = lock.read_bytes()
    bundle, _key = scope.world.pack()
    plugins = scope.root / ".agents" / "plugins"
    plugins.mkdir(parents=True)
    plugins.chmod(0o555)
    try:
        failed = scope.install(bundle)
    finally:
        if plugins.is_dir():
            plugins.chmod(0o755)

    assert failed.returncode != 0, _evidence(failed)
    assert _SERVER not in lock.read_text(encoding="utf-8"), _evidence(failed)
    assert lock.read_bytes() == before, _evidence(failed)


def test_with_no_executables_policy_approving_a_bundle_writes_nothing(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7186: with no executables policy two declared ./dist bundles deploy; approve
    --pending lists nothing to approve, as main does, and approving one is refused with
    one line, writing no byte: the gate stays off and both stay deployed byte-equal."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundles = [scope.world.pack()[0], scope.world.pack("rh-other", "other-mcp")[0]]
    for bundle in bundles:
        shutil.copytree(bundle, scope.root / "dist" / bundle.name)
        installed = scope.apm(
            "install", "--no-policy", "--target", "claude", f"./dist/{bundle.name}"
        )
        assert installed.returncode == 0, _evidence(installed)

    pending = scope.apm("approve", "--pending")
    said = pending.stdout + pending.stderr
    assert pending.returncode == 0, _evidence(pending)
    assert "All packages with executables are approved." in said, said
    assert "<package>" not in said, said
    before = _regular_files(scope.root)
    approved = scope.apm("approve", f"./dist/{bundles[0].name}")

    assert approved.returncode == 1, _evidence(approved)
    lines = [ln for ln in (approved.stdout + approved.stderr).splitlines() if ln.strip()]
    assert len(lines) == 1, lines
    assert "no executables policy to approve against" in lines[0], lines
    assert _regular_files(scope.root) == before, _evidence(approved)
    assert "executables" not in scope.manifest.read_text(encoding="utf-8")


@pytest.mark.parametrize("source_kind", ["clean-git-checkout", "source-date-epoch"])
def test_an_unchanged_source_packs_identical_bytes_and_stays_frozen(
    tmp_path: Path, apm_binary_path: Path, source_kind: str
) -> None:
    """#7375: packing the same commit of a clean checkout (or with SOURCE_DATE_EPOCH)
    writes identical bytes, so the consumer's install --frozen and audit --ci pass and a
    plain install changes nothing."""
    world = _World(tmp_path / "world", apm_binary_path)
    scope = _Scope(world, "project")
    bundle = world.pack()[0]
    source = world.work / "source"
    if source_kind == "source-date-epoch":
        world.env["SOURCE_DATE_EPOCH"] = "1700000000"
    else:
        _git_checkout(source)
    first = world.apm(source, "pack", "--format", "claude-plugin", "-o", "dist")
    assert first.returncode == 0, _evidence(first)
    packed = _bundle_bytes(bundle)
    scope.manifest.write_text("name: c\nversion: 1.0.0\ntargets: [claude, copilot]\n", "utf-8")
    installed = scope.apm("install", "--no-policy", str(bundle))
    assert installed.returncode == 0, _evidence(installed)
    again = world.apm(source, "pack", "--format", "claude-plugin", "-o", "dist")
    assert again.returncode == 0, _evidence(again)

    assert _bundle_bytes(bundle) == packed  # byte-identical, packed_at included
    if source_kind == "source-date-epoch":
        stamp = "packed_at: '2023-11-14T22:13:20+00:00'"
        assert stamp in (bundle / "apm.lock.yaml").read_text(encoding="utf-8")
    before = _regular_files(scope.root)
    frozen = scope.apm("install", "--frozen")
    audit = scope.apm("audit", "--ci")
    assert frozen.returncode == 0, _evidence(frozen)
    assert audit.returncode == 0, _evidence(audit)
    assert scope.apm("install").returncode == 0
    assert _regular_files(scope.root) == before


@pytest.mark.parametrize("repack", ["identical", "changed"])
@pytest.mark.parametrize("scope_name", ["project", "user"])
def test_a_repacked_bundle_is_refused_honestly_and_its_remedy_converges(
    tmp_path: Path, apm_binary_path: Path, scope_name: str, repack: str
) -> None:
    """#7375: a source that is not a clean checkout packs with the wall clock, so a pack of
    the same content (or of a changed byte) differs from the lock: install --frozen and
    audit --ci refuse naming the bundle, audit with one finding, both with one remedy,
    scoped; that remedy run verbatim converges, and a rerun changes no byte."""
    world = _World(tmp_path / "world", apm_binary_path)
    scope = _Scope(world, scope_name)
    bundle = world.pack()[0]
    scope.manifest.write_text("name: c\nversion: 1.0.0\ntargets: [claude, copilot]\n", "utf-8")
    installed = scope.apm("install", *scope.flags, "--no-policy", str(bundle))
    assert installed.returncode == 0, _evidence(installed)
    source = world.work / "source"
    if repack == "changed":
        skill = source / ".apm" / "skills" / "s" / "SKILL.md"
        skill.write_text(skill.read_text(encoding="utf-8") + "More.\n", encoding="utf-8")
    packed = world.apm(source, "pack", "--format", "claude-plugin", "-o", "dist")
    assert packed.returncode == 0, _evidence(packed)
    before = _regular_files(scope.root)

    frozen = scope.apm("install", *scope.flags, "--frozen")
    said = " ".join((frozen.stdout + frozen.stderr).split())
    assert frozen.returncode == 1, said
    assert str(bundle) in said, said
    (remedy,) = set(re.findall(r"run '(apm install[^']*)'", said))
    assert ("-g" in remedy.split()) is scope.user, remedy
    if not scope.user:  # audit --ci audits a project
        audit = scope.apm("audit", "--ci", "--format", "json")
        assert audit.returncode == 1, _evidence(audit)
        failed = [c for c in json.loads(audit.stdout)["checks"] if not c["passed"]]
        assert [c["name"] for c in failed] == ["content-integrity"], failed  # one finding
        assert str(bundle) in failed[0]["message"], failed
        assert f"run '{remedy}'" in " ".join(failed[0]["message"].split()), failed
    assert _regular_files(scope.root) == before

    converged = scope.apm(*remedy.split()[1:])
    assert converged.returncode == 0, _evidence(converged)
    assert scope.apm("install", *scope.flags, "--frozen").returncode == 0
    if not scope.user:
        assert scope.apm("audit", "--ci").returncode == 0
    settled = _regular_files(scope.root)
    rerun = scope.apm("install", *scope.flags)
    assert rerun.returncode == 0, _evidence(rerun)
    assert _regular_files(scope.root) == settled


# An enforcing org policy with a real rule (an empty one enforces nothing).
_BLOCK_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny: ['acme/never-installed']\n"
)


@pytest.mark.parametrize("selector", ["installed-name", "path", "lock-key"])
@pytest.mark.parametrize("scope_name", ["project", "user"])
def test_a_natively_installed_bundle_is_uninstalled_by_its_name_or_path(
    tmp_path: Path, apm_binary_path: Path, scope_name: str, selector: str
) -> None:
    """uninstall.md: a bundle installed with `apm install <bundle>` is removed by its path,
    its installed name or the `_local/<name>-<version>` key `apm deps list` prints, on the
    native route too (#7186), with an enforcing org policy on: the dry run exits as the
    uninstall and writes nothing; the uninstall removes the plugin copy, its declaration
    and its lock row, and the next install keeps it gone."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle = scope.world.pack()[0]
    policy = tmp_path / "org-policy.yml"
    policy.write_text(_BLOCK_POLICY, encoding="utf-8")
    if scope.user:  # user scope reads the policy-source key, a project APM_POLICY_SOURCE
        assert scope.apm("config", "set", "policy-source", str(policy)).returncode == 0
    else:
        scope.world.env["APM_POLICY_SOURCE"] = str(policy)
    installed = scope.apm("install", *scope.flags, str(bundle))
    assert installed.returncode == 0, _evidence(installed)
    assert "enforcement=block" in installed.stdout + installed.stderr  # policy ON, applied
    plugin = scope.root / ".agents" / "plugins" / "rh-pack"
    assert (plugin / ".claude-plugin" / "plugin.json").is_file(), _evidence(installed)
    lock = (scope.world.home / ".apm" if scope.user else scope.root) / "apm.lock.yaml"
    key = f"_local/{bundle.name}"
    assert f"repo_url: {key}" in lock.read_text(encoding="utf-8"), lock.read_text("utf-8")
    listed = scope.apm("deps", "list", *scope.flags)
    assert key in listed.stdout, _evidence(listed)  # the key the user copies
    target = {"installed-name": "rh-pack", "path": str(bundle), "lock-key": key}[selector]
    before = _regular_files(scope.root, scope.world.home)

    planned = scope.apm("uninstall", *scope.flags, target, "--dry-run")
    assert planned.returncode == 0, _evidence(planned)
    assert _regular_files(scope.root, scope.world.home) == before, _evidence(planned)
    removed = scope.apm("uninstall", *scope.flags, target)

    assert removed.returncode == 0, _evidence(removed)
    assert not plugin.exists(), _evidence(removed)
    assert '"rh-pack@' not in scope.settings.read_text(encoding="utf-8"), _evidence(removed)
    assert "rh-pack" not in lock.read_text(encoding="utf-8"), _evidence(removed)
    again = scope.apm("install", *scope.flags)
    assert again.returncode == 0, _evidence(again)
    assert not plugin.exists(), _evidence(again)


_REJECTED_ARGV = {
    "--update": ("--update",),
    "--only": ("--only", "apm"),
    "--runtime": ("--runtime", "copilot"),
    "--exclude": ("--exclude", "codex"),
    "--dev": ("--dev",),
    "--ssh": ("--ssh",),
    "--https": ("--https",),
    "--allow-protocol-fallback": ("--allow-protocol-fallback",),
    "--auth-first": ("--auth-first",),
    "--mcp": ("--mcp", "extra-server"),
    "--registry": ("--registry", "https://registry.example.com"),
    "--skill": ("--skill", "*"),
    "--parallel-downloads": ("--parallel-downloads", "2"),
    "--allow-insecure": ("--allow-insecure",),
    "--allow-insecure-host": ("--allow-insecure-host", "mirror.example.com"),
}


@pytest.mark.parametrize("flag", list(local_bundle_rejected_flags({})))
def test_a_flag_a_local_bundle_install_rejects_is_refused_on_every_route(
    tmp_path: Path, apm_binary_path: Path, flag: str
) -> None:
    """1.0.0's contract (#7186 F6): `apm install <bundle>` with a resolver-only flag exits
    2 naming the flag, on the native and the loose route, at project and user scope, and
    its dry run alike, before anything is written."""
    assert list(_REJECTED_ARGV) == list(local_bundle_rejected_flags({}))  # closed world
    world = _World(tmp_path / "world", apm_binary_path)
    bundle = world.pack()[0]
    native, user = _Scope(world, "project"), _Scope(world, "user")
    loose = _Scope(world, "project", name="loose")  # no Claude target: the loose route
    loose.manifest.write_text("name: c\nversion: 1.0.0\ntargets: [copilot]\n", "utf-8")
    before = _regular_files(world.work, world.home)

    for scope in (native, loose, user):
        for extra in ((), ("--dry-run",)):
            argv = ("install", *scope.flags, *extra, *_REJECTED_ARGV[flag], str(bundle))
            result = scope.apm(*argv)

            said = " ".join((result.stdout + result.stderr).split())
            assert result.returncode == 2, f"{argv}: {said}"
            if flag not in ("--mcp", "--registry"):  # refused by the CLI's own validation
                line = f"Error: The following flag(s) are not valid with a local bundle install ({bundle}): {flag}."
                assert said.count(line) == 1, f"{argv}: {said}"
            assert _regular_files(world.work, world.home) == before, f"{argv}: {said}"


def _settled_files(*roots: Path) -> dict[str, bytes]:
    """:func:`_regular_files` without the install's process mutex (no durable state)."""
    return {
        k: v for k, v in _regular_files(*roots).items() if not k.endswith(".apm-lifecycle.lock")
    }


@pytest.mark.parametrize("source", ["bundle", "plugin-folder"])
@pytest.mark.parametrize("scope_name", ["project", "user"])
def test_an_empty_claude_settings_file_is_named_with_a_step_that_converges(
    tmp_path: Path, apm_binary_path: Path, scope_name: str, source: str
) -> None:
    """I3/I7/Step 9 (#7186, QL): a native install (a packed bundle named on the command
    line, or a plugin folder apm.yml declares) meeting an empty Claude settings file is
    refused before any write, naming that file by its absolute path (never the sidecar,
    never a path relative to the wrong root) with the command that was run; the dry run
    refuses alike. The manual step, then the printed command run verbatim, installs and
    declares the plugin; a rerun changes nothing."""
    from tests.integration.test_native_plugin_folder_link_preflight_lifecycle import (
        _FOLDER_PLUGIN,
        _plugin_folder,
    )

    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    manifest = "name: c\nversion: 1.0.0\ntargets: [claude, copilot]\n"
    if source == "bundle":
        tail, plugin_name = (str(scope.world.pack()[0]),), "rh-pack"
    else:
        folder, tail, plugin_name = _plugin_folder(scope.world), (), _FOLDER_PLUGIN
        manifest += f"dependencies:\n  apm:\n    - {folder}\n"
    scope.manifest.write_text(manifest, "utf-8")
    scope.settings.parent.mkdir(parents=True, exist_ok=True)
    scope.settings.write_text("", "utf-8")
    roots = (scope.root,) if scope.user else (scope.root, scope.world.home)
    before = _settled_files(*roots)
    argv = ("install", *scope.flags, *tail)

    planned = scope.apm(*argv, "--dry-run")
    previewed = " ".join((planned.stdout + planned.stderr).split())
    assert str(scope.settings) in previewed, previewed
    if planned.returncode == 0:  # the declared route's preview names the refusal once
        assert previewed.count("[!] Would fail:") == 1, previewed
    else:
        assert planned.returncode == 1, previewed
    refused = scope.apm(*argv)
    said = " ".join((refused.stdout + refused.stderr).split())

    assert refused.returncode == 1, said
    assert f"Cannot read {scope.settings} as JSON" in said, said
    assert "apm-hooks.json" not in said, said
    (step,) = re.findall(r"then run '(apm install[^']*)'", said)
    assert ("-g" in step.split()) is scope.user, step
    after = _settled_files(*roots)
    assert after == before, sorted(
        k for k in before.keys() | after.keys() if before.get(k) != after.get(k)
    )
    scope.settings.unlink()  # the manual step: move the file aside
    rerun = scope.apm(*step.split()[1:])
    assert rerun.returncode == 0, _evidence(rerun)
    plugin = scope.root / ".agents" / "plugins" / plugin_name / ".claude-plugin" / "plugin.json"
    assert plugin.is_file(), _evidence(rerun)
    assert _on(scope.settings, plugin_name), _evidence(rerun)
    settled = _settled_files(*roots)
    again = scope.apm(*step.split()[1:])
    assert again.returncode == 0, _evidence(again)
    assert _settled_files(*roots) == settled, _evidence(again)
