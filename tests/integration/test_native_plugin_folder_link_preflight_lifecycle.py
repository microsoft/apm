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
import re
import shlex
import stat
from pathlib import Path

import pytest

from tests.integration._claude_plugin_bundle_kit import _evidence, _Scope, _World
from tests.integration._marketplace_pack_kit import MarketplacePackWorld, evidence, remote_url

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


_REMOVE = "Remove the symlink and rerun the command."
_REPLACE = "Replace the symlink with a regular {} and rerun the command."


def _apply_remedy(said: str, link: Path) -> None:
    """Run the printed remedy literally on the named link: remove it, or replace it with a
    regular file or folder holding what the link held (nothing, for a dangling link)."""
    if _REMOVE in said:
        link.unlink()
    elif _REPLACE.format("directory") in said:
        held = [(p.relative_to(link), p.read_bytes()) for p in link.rglob("*") if p.is_file()]
        link.unlink()
        link.mkdir()
        for relative, data in held:
            (link / relative).parent.mkdir(parents=True, exist_ok=True)
            (link / relative).write_bytes(data)
    else:
        assert _REPLACE.format("file") in said, said
        held = link.read_bytes() if link.exists() else b""
        link.unlink()
        link.write_bytes(held)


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
    named = f"{_REFUSAL}: {link}."  # the link itself, never a file beneath it
    assert installed.returncode == 1, _evidence(installed)
    assert real.count(_REFUSAL) == 1 and real.count(named) == 1 and "Errno" not in real, real
    # The dry run reaches the same refusal: an error, or the preview's "Would fail".
    assert dry.count(_REFUSAL) == 1 and dry.count(named) == 1 and "Errno" not in dry, dry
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
    remedy = _REPLACE.format("directory")
    assert real.count(remedy) == 1, real

    # The remedy, run as printed on the named link, then the same command; a repeat is a no-op.
    _apply_remedy(real, link)
    rerun = scope.apm("install", *scope.flags, *source)
    assert rerun.returncode == 0, _evidence(rerun)
    assert (link / _FOLDER_PLUGIN / ".claude-plugin" / "plugin.json").is_file(), _evidence(rerun)
    converged = _regular_files(*roots)
    again = scope.apm("install", *scope.flags, *source)
    assert again.returncode == 0 and _regular_files(*roots) == converged, _evidence(again)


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


def _project_source(scope: _Scope, source: str) -> tuple[tuple[str, ...], str]:
    """``(install argv tail, plugin name)`` for a plugin folder declared in apm.yml, a packed
    bundle named on the command line or declared, or a marketplace entry with a local
    source."""
    manifest = "name: c\nversion: 1.0.0\ntargets: [claude, copilot]\n"
    if source in ("bundle", "declared-bundle"):
        bundle, key = scope.world.pack()
        if source == "declared-bundle":
            manifest += f"dependencies:\n  apm:\n    - {bundle}\n"
        scope.manifest.write_text(manifest, "utf-8")
        scope.grant(key)
        return (() if source == "declared-bundle" else (str(bundle),)), "rh-pack"
    plugin = _plugin_folder(scope.world)
    if source == "folder":
        scope.manifest.write_text(manifest + f"dependencies:\n  apm:\n    - {plugin}\n", "utf-8")
        return (), _FOLDER_PLUGIN
    catalog = scope.world.work / "catalog"
    catalog.mkdir()
    plugin.rename(catalog / "plug")
    (catalog / "marketplace.json").write_text(
        json.dumps(
            {
                "name": "acme",
                "owner": {"name": "a"},
                "plugins": [{"name": _FOLDER_PLUGIN, "source": "./plug"}],
            }
        ),
        "utf-8",
    )
    added = scope.apm("marketplace", "add", str(catalog), "--name", "acme")
    assert added.returncode == 0, _evidence(added)
    scope.manifest.write_text(
        manifest
        + f"dependencies:\n  apm:\n    - name: {_FOLDER_PLUGIN}\n      marketplace: acme\n",
        "utf-8",
    )
    return (), _FOLDER_PLUGIN


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs os.symlink")
@pytest.mark.parametrize("source", ["folder", "bundle", "declared-bundle", "marketplace"])
@pytest.mark.parametrize("kind", ["file", "folder", "dangling-file", "dangling-folder"])
def test_a_linked_project_settings_file_is_refused_before_a_native_plugin_writes_anything(
    tmp_path: Path, apm_binary_path: Path, kind: str, source: str
) -> None:
    """The project settings a native plugin is declared in (.github/copilot/settings.json),
    reached through a link (the file or its folder, dangling or not), is refused before any
    write, by the dry run and the install alike, naming the link once; a dangling link's
    target is never created. The printed remedy converges."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    tail, name = _project_source(scope, source)
    outside = tmp_path / "outside"
    outside.mkdir()
    folder = scope.root / ".github" / "copilot"
    folder.parent.mkdir(parents=True, exist_ok=True)
    if kind.endswith("folder"):
        target = outside / ("copilotdir" if kind == "folder" else "nodir")
        link, settings = folder, folder / "settings.json"
    else:
        folder.mkdir()
        target = outside / ("settings.json" if kind == "file" else "new-settings.json")
        link = settings = folder / "settings.json"
    if kind == "folder":
        target.mkdir()
        (target / "settings.json").write_text('{"user": "keep"}\n', "utf-8")
    elif kind == "file":
        target.write_text('{"user": "keep"}\n', "utf-8")
    link.symlink_to(target, target_is_directory=kind.endswith("folder"))
    roots = (scope.root, scope.world.home, scope.world.work, outside)
    before = _regular_files(*roots)

    planned = scope.apm("install", "--dry-run", *tail)
    installed = scope.apm("install", *tail)

    dry = " ".join((planned.stdout + planned.stderr).split())
    real = " ".join((installed.stdout + installed.stderr).split())
    refusal = f"{_REFUSAL}: {link}."  # the link itself: the folder, or the file
    assert installed.returncode == 1, _evidence(installed)
    assert real.count(_REFUSAL) == 1 and real.count(refusal) == 1 and "Errno" not in real, real
    assert dry.count(_REFUSAL) == 1 and dry.count(refusal) == 1 and "Errno" not in dry, dry
    assert planned.returncode in (0, 1) and (planned.returncode == 1 or "Would fail" in dry)
    after = _regular_files(*roots)
    changed = sorted(
        Path(k).relative_to(tmp_path).as_posix()
        for k in after.keys() | before.keys()
        if after.get(k) != before.get(k)
    )
    assert changed == [], (changed, real)
    assert link.is_symlink() and os.readlink(link) == str(target)
    assert not (scope.root / ".agents").exists()
    if kind.startswith("dangling"):
        assert not target.exists()
    # A dangling file link holds nothing and an empty file is no settings document: it is
    # removed. A folder link (dangling too) is replaced with a regular folder.
    kind_named = "directory" if kind.endswith("folder") else "file"
    remedy = _REMOVE if kind == "dangling-file" else _REPLACE.format(kind_named)
    assert real.count(remedy) == 1, real

    # The remedy, run as printed on the named link, then the same command; a repeat is a no-op.
    _apply_remedy(real, link)
    rerun = scope.apm("install", *tail)
    assert rerun.returncode == 0, _evidence(rerun)
    assert not settings.is_symlink() and not folder.is_symlink()
    declared = json.loads(settings.read_text(encoding="utf-8"))
    assert any(key.startswith(f"{name}@") for key in declared["enabledPlugins"]), declared
    if not kind.startswith("dangling"):
        assert declared["user"] == "keep", declared
    converged = _regular_files(*roots)
    again = scope.apm("install", *tail)
    assert again.returncode == 0 and _regular_files(*roots) == converged, _evidence(again)


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs os.symlink")
def test_a_remote_marketplace_plugin_with_a_linked_settings_file_changes_nothing(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A marketplace plugin fetched from a remote loads natively, which is known only once it
    is fetched: with the project settings file it would be declared in reached through a
    link, the install refuses at the declaration and its rollback leaves the project, HOME
    and the link's target byte-identical. The dry run, which fetches nothing, claims no
    install of it. The printed remedy converges."""
    world = MarketplacePackWorld.create(tmp_path / "world", apm_binary_path)
    tree = tmp_path / "plugin-src" / "packages" / "plug"
    (tree / ".claude-plugin").mkdir(parents=True)
    (tree / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": _FOLDER_PLUGIN, "version": "1.0.0", "description": "d"}), "utf-8"
    )
    (tree / "skills" / "s").mkdir(parents=True)
    (tree / "skills" / "s" / "SKILL.md").write_text(
        "---\nname: s\ndescription: marker\n---\nReply.\n", "utf-8"
    )
    world.publish("plugins", tmp_path / "plugin-src")
    catalog = world.isolated.work_root / "catalog"
    catalog.mkdir()
    entry = {
        "name": _FOLDER_PLUGIN,
        "source": {"source": "git-subdir", "url": remote_url("plugins"), "path": "packages/plug"},
    }
    (catalog / "marketplace.json").write_text(
        json.dumps({"name": "acme", "owner": {"name": "a"}, "plugins": [entry]}), "utf-8"
    )
    project = world.consumer(
        "consumer",
        targets=["claude", "copilot"],
        deps=[{"name": _FOLDER_PLUGIN, "marketplace": "acme"}],
    )
    world.apm(project, "marketplace", "add", str(catalog), "--name", "acme")
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "settings.json"
    target.write_text('{"user": "keep"}\n', "utf-8")
    settings = project / ".github" / "copilot" / "settings.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.symlink_to(target)
    roots = (project, world.isolated.home, outside)
    before = _regular_files(*roots)

    planned = world.apm(project, "install", "--dry-run", expect=None)
    assert _regular_files(*roots) == before, evidence(planned)
    installed = world.apm(project, "install", expect=None)

    dry = " ".join((planned.stdout + planned.stderr).split())
    real = " ".join((installed.stdout + installed.stderr).split())
    assert "Installed" not in dry and "Errno" not in dry, dry
    assert installed.returncode == 1, evidence(installed)
    assert real.count(f"{_REFUSAL}: {settings}.") == 1 and "Errno" not in real, real
    assert real.count(_REPLACE.format("file")) == 1, real
    after = _regular_files(*roots)
    changed = sorted(
        Path(k).relative_to(tmp_path).as_posix()
        for k in after.keys() | before.keys()
        if after.get(k) != before.get(k)
    )
    assert changed == [], (changed, real)
    assert settings.is_symlink() and target.read_bytes() == b'{"user": "keep"}\n'
    assert not (project / ".agents").exists()

    # The remedy, run as printed on the named link, then the same command.
    _apply_remedy(real, settings)
    rerun = world.apm(project, "install", expect=None)
    assert rerun.returncode == 0, evidence(rerun)
    declared = json.loads(settings.read_text(encoding="utf-8"))
    assert declared["user"] == "keep", declared
    assert any(key.startswith(f"{_FOLDER_PLUGIN}@") for key in declared["enabledPlugins"])


@pytest.mark.parametrize("source", ["folder", "bundle", "declared-bundle"])
def test_an_unreadable_project_settings_file_names_the_command_that_converges(
    tmp_path: Path, apm_binary_path: Path, source: str
) -> None:
    """A project settings file a native plugin is declared in that is not JSON (an empty
    file) refuses the install and changes nothing: the .gitignore line it printed is named
    as restored, and the printed step, run verbatim with the command it names (the bundle
    path kept), declares the plugin; a repeat changes no bytes."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    tail, name = _project_source(scope, source)
    settings = scope.root / ".github" / "copilot" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_bytes(b"")
    roots = (scope.root, scope.world.home, scope.world.work)
    before = _regular_files(*roots)

    refused = scope.apm("install", *tail)

    said = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode == 1, _evidence(refused)
    assert said.count(f"Cannot read {settings} as JSON") == 1, said
    assert _regular_files(*roots) == before, said
    assert not (scope.root / ".gitignore").exists()
    if "to .gitignore" in said:
        assert said.count(".gitignore restored to its previous state.") == 1, said
    hint = said.split("then run ", 1)[1].split(" to declare", 1)[0]
    command = shlex.split(hint[1:-1])
    assert command == ["apm", "install", *tail], said

    # The printed step, verbatim: move the file aside, then run the command it names.
    settings.rename(settings.with_name("settings.json.aside"))
    rerun = scope.apm(*command[1:])
    assert rerun.returncode == 0, _evidence(rerun)
    declared = json.loads(settings.read_text(encoding="utf-8"))
    assert any(key.startswith(f"{name}@") for key in declared["enabledPlugins"]), declared
    converged = _regular_files(*roots)
    again = scope.apm("install")
    assert again.returncode == 0 and _regular_files(*roots) == converged, _evidence(again)


@pytest.mark.parametrize("source", ["plugin-folder", "bundle"])
@pytest.mark.parametrize(
    ("where", "kind"),
    [
        ("project-copilot", "empty"),
        ("project-copilot", "folder"),
        ("project-claude", "folder"),
        ("user-claude", "folder"),
    ],
)
def test_an_unusable_settings_file_names_the_install_that_was_run(
    tmp_path: Path, apm_binary_path: Path, where: str, kind: str, source: str
) -> None:
    """A plugin folder or bundle named on the command line, refused for a harness settings
    file it cannot use (empty, or a folder), writes nothing and prints one step naming that
    same install, the path kept: moving the file aside and running it verbatim declares
    the plugin on the first rerun; a repeat changes no bytes."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), where.split("-")[0])
    scope.manifest.write_text("name: c\nversion: 1.0.0\ntargets: [claude, copilot]\n", "utf-8")
    if source == "bundle":
        package, key = scope.world.pack()
        scope.grant(key)
        name = "rh-pack"
    else:
        package, name = _plugin_folder(scope.world), _FOLDER_PLUGIN
    settings = (
        scope.root / ".github" / "copilot" / "settings.json"
        if where == "project-copilot"
        else scope.settings
    )
    settings.parent.mkdir(parents=True, exist_ok=True)
    if kind == "empty":
        settings.write_bytes(b"")
    else:
        settings.mkdir()
    roots = (scope.root,) if scope.user else (scope.root, scope.world.home)
    before = _regular_files(*roots)
    argv = ("install", *scope.flags, str(package))

    refused = scope.apm(*argv)

    said = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode == 1, _evidence(refused)
    assert _regular_files(*roots) == before, said
    steps = re.findall(r"move it aside, then run '([^']*)'", said, flags=re.IGNORECASE)
    assert steps == [shlex.join(["apm", *argv])], said

    # The printed step, literally: move it aside, then run the command it names.
    settings.rename(settings.with_name("settings.json.aside"))
    rerun = scope.apm(*shlex.split(steps[0])[1:])
    assert rerun.returncode == 0, _evidence(rerun)
    plugin = scope.root / ".agents" / "plugins" / name / ".claude-plugin" / "plugin.json"
    assert plugin.is_file(), _evidence(rerun)
    declared = json.loads(settings.read_text(encoding="utf-8"))
    assert any(key.startswith(f"{name}@") for key in declared["enabledPlugins"]), declared
    settled = _regular_files(*roots)
    again = scope.apm(*argv)
    assert again.returncode == 0 and _regular_files(*roots) == settled, _evidence(again)
