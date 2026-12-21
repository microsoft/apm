"""A Claude plugin folder installed as a local dependency takes the native route; the
native preflight refuses a linked deploy target before anything is written (#7186).

PROMISE: P-INV-I7 -- a refused install changes nothing: the plugins folder a native
install would change, reached through a link (outside the project, into APM's own tree,
into the package being installed, or dangling), is refused before any lock, .gitignore,
skill, hook, receipt or settings write, by the dry run and the install alike, naming the
link once with a designed line; a dangling link's target is never created. A user's
settings file linked into dotfiles is written through as before.
CELL: OP=install(--dry-run) SRC=local folder (.claude-plugin/plugin.json) SCOPE=project|user
ROUTE=declared in apm.yml|path argument LINK=.agents/plugins.
OWNER: native_plugins/layout.refuse_linked_native_state, called by
install/bundle_route._refuse_declared_bundle_servers for plugin folders too.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from tests.integration._claude_plugin_bundle_kit import _evidence, _Scope, _World

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I7", "P-LAW-outcome.status_matches_state"),
]

_FOLDER_PLUGIN = "nb-plug"
_REFUSAL = "Refusing to change native plugin state through a symlink"


def _plugin_folder(world: _World) -> Path:
    """A hand-made Claude plugin folder (not packed): a skill and a plugin-root hook."""
    root = world.work / "plug"
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": _FOLDER_PLUGIN, "version": "1.0.0", "description": "d"}), "utf-8"
    )
    (root / "skills" / "s").mkdir(parents=True)
    (root / "skills" / "s" / "SKILL.md").write_text(
        "---\nname: s\ndescription: marker\n---\nReply.\n", "utf-8"
    )
    command = "${CLAUDE_PLUGIN_ROOT}/scripts/start.sh"
    hook = {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": command}]}]}}
    (root / "hooks").mkdir()
    (root / "hooks" / "hooks.json").write_text(json.dumps(hook), "utf-8")
    (root / "scripts").mkdir()
    (root / "scripts" / "start.sh").write_text("#!/bin/sh\necho hi\n", "utf-8")
    (root / "scripts" / "start.sh").chmod(0o755)
    return root


def _regular_files(*roots: Path) -> dict[str, bytes]:
    """Every regular file under *roots* (links are not followed), but what every command
    touches: the lifecycle lock files and the update-check cache (~/.cache)."""
    found = {}
    for root in roots:
        if not root.exists():
            continue
        for path in root.rglob("*"):
            if ".cache" in path.parts or path.name == ".apm-lifecycle.lock":
                continue
            if stat.S_ISREG(path.lstat().st_mode):
                found[path.as_posix()] = path.read_bytes()
    return found


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs os.symlink")
@pytest.mark.parametrize("route", ["declared", "argument"])
@pytest.mark.parametrize(
    ("scope_name", "kind"),
    [
        ("project", "outside"),
        ("project", "dangling"),
        ("user", "apm-tree"),
        ("user", "package"),
        ("user", "dotfiles"),
        ("user", "dangling"),
    ],
)
def test_a_linked_plugins_folder_is_refused_before_a_plugin_folder_writes_anything(
    tmp_path: Path, apm_binary_path: Path, scope_name: str, kind: str, route: str
) -> None:
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    plugin = _plugin_folder(scope.world)
    manifest = "name: c\nversion: 1.0.0\ntargets: [claude, copilot]\n"
    if route == "declared":
        manifest += f"dependencies:\n  apm:\n    - {plugin}\n"
    scope.manifest.write_text(manifest, "utf-8")
    target = {
        "outside": tmp_path / "elsewhere",
        "apm-tree": scope.world.home / ".apm" / "linked",
        "package": plugin / "linked",
        "dotfiles": tmp_path / "dotfiles" / "plugins",
        "dangling": tmp_path / "gone" / "plugins",
    }[kind]
    if kind != "dangling":
        target.mkdir(parents=True)
    link = scope.root / ".agents" / "plugins"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target, target_is_directory=True)
    roots = (scope.root, scope.world.home, plugin, tmp_path / "elsewhere", tmp_path / "dotfiles")
    before = _regular_files(*roots)
    source = () if route == "declared" else (str(plugin),)

    planned = scope.apm("install", *scope.flags, "--dry-run", *source)
    installed = scope.apm("install", *scope.flags, *source)

    dry = " ".join((planned.stdout + planned.stderr).split())
    real = " ".join((installed.stdout + installed.stderr).split())
    assert installed.returncode == 1, _evidence(installed)
    assert real.count(_REFUSAL) == 1 and "Errno" not in real, real
    # The dry run reaches the same refusal: an error, or the preview's "Would fail".
    assert dry.count(_REFUSAL) == 1 and "Errno" not in dry, dry
    assert planned.returncode in (0, 1) and (planned.returncode == 1 or "Would fail" in dry)
    after = _regular_files(*roots)
    changed = sorted(
        Path(k).relative_to(tmp_path).as_posix()
        for k in after.keys() | before.keys()
        if after.get(k) != before.get(k)
    )
    assert changed == [], (changed, real)
    assert link.is_symlink() and os.readlink(link) == str(target)
    if kind == "dangling":
        assert not target.exists() and not target.parent.exists()
    else:
        assert list(target.iterdir()) == []
    remedy = "Replace the symlink with a regular directory and rerun the command."
    assert real.count(remedy) == 1, real

    # The remedy, as printed: a regular folder in place of the link, then the same command.
    link.unlink()
    link.mkdir()
    rerun = scope.apm("install", *scope.flags, *source)
    assert rerun.returncode == 0, _evidence(rerun)
    assert (link / _FOLDER_PLUGIN / ".claude-plugin" / "plugin.json").is_file(), _evidence(rerun)


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs os.symlink")
def test_a_users_settings_file_linked_into_dotfiles_is_written_through_for_a_plugin_folder(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: the preflight does not refuse a user's settings file linked into their
    dotfiles; the plugin folder installs natively and the declaration lands there."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "user")
    plugin = _plugin_folder(scope.world)
    dotfiles = tmp_path / "dotfiles"
    dotfiles.mkdir()
    real = dotfiles / "settings.json"
    real.write_text('{"theme": "dark"}\n', "utf-8")
    link = scope.settings
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(real)

    result = scope.apm("install", "-g", "--target", "claude", str(plugin))

    assert result.returncode == 0, _evidence(result)
    assert link.is_symlink() and os.readlink(link) == str(real)
    written = json.loads(real.read_text(encoding="utf-8"))
    assert written["theme"] == "dark", written
    assert any(key.startswith(f"{_FOLDER_PLUGIN}@") for key in written["enabledPlugins"])
    assert (scope.root / ".agents" / "plugins" / _FOLDER_PLUGIN).is_dir()
