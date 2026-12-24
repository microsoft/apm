"""A hooks-only deny keeps a package's MCP servers and skills (#1894).

PROMISE: P-OWN-executable-item-admission -- a deny of one executable type
(``executables.deny: <pkg>: hooks: true``) blocks only that type: the
package's hooks and hook scripts are retired, while its approved MCP servers
and its skills stay deployed (source: security/executables.py).
CELL: OP=install|update SRC=local PRIM=hook|mcp|skill TARGET=claude SCOPE=project

The package ships one SessionStart hook, one self-defined stdio MCP server
and one skill. Each cell installs it under org policy, approves it, runs the
``apm install`` that ``apm approve`` asks for, and then changes the deny.
The deny cell keeps or drops the hook approval: either way the deny wins, and
the choice holds through ``apm install``, ``apm install --frozen`` and
``apm update``. The controls show that ``apm deny <pkg>`` denies every type
the package ships, and that a later ``apm approve <pkg>`` clears the deny.

A Claude Code plugin that APM installs whole as a native plugin has one
approval, so a hooks-only deny parks the whole plugin; with ``skills: ["*"]``
the same plugin deploys loose, and the hooks-only deny retires only its hook.
"""

from __future__ import annotations

import json
from pathlib import PurePosixPath

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import use_policy
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-OWN-executable-item-admission"),
]

_HOOK = {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo h"}]}]}}
# The package's hook runs a script it ships, so the deny is seen retiring hook scripts too.
_SCRIPT_HOOK = {
    "hooks": {
        "SessionStart": [{"hooks": [{"type": "command", "command": "sh ./session/start.sh"}]}]
    }
}
_SCRIPT = ".claude/hooks/kit/session/start.sh"
_SERVER = "hooks-only-srv"
_DECLARATION = {
    "name": _SERVER,
    "registry": False,
    "transport": "stdio",
    "command": "apm-lifecycle-inert-server",
    "args": ["--stdio"],
}
_SKILL = "---\nname: kit-notes\ndescription: Notes kept when hooks are denied\n---\n\nRead me.\n"
_SETTINGS = ".claude/settings.json"
_MCP = ".mcp.json"
_SKILL_FILE = ".claude/skills/kit-notes/SKILL.md"


def _text(result) -> str:
    return " ".join(f"{result.stdout} {result.stderr}".split())


def _ok(world, *args: str):
    result = driver.run(world, list(args))
    assert result.returncode == 0, _text(result)
    return result


def _approved_kit(world) -> str:
    """Install, approve and deploy a package with a hook, an MCP server and a skill."""
    factory = LocalPackageFactory(world.root / "hooks-only")
    package = factory.create("kit", version="1.0.0", mcp_dependencies=[_DECLARATION])
    factory.add_hook(package, "session", _SCRIPT_HOOK)
    factory.add_hook_asset(package, "session", PurePosixPath("start.sh"), "echo started\n")
    factory.add_skill(package, "kit-notes", _SKILL)
    use_policy(world, "allow")
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["targets"] = ["claude"]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    root = str(package.root)
    _ok(world, "install", root, "--trust-transitive-mcp")
    _ok(world, "approve", root)
    _ok(world, "install")
    return root


def _manifest(world) -> dict:
    return yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))


def _deny_hooks_only(world, *, keep_hook_approval: bool) -> str:
    """Write ``executables.deny: <key>: hooks: true`` by hand; return the package key."""
    data = _manifest(world)
    executables = data["executables"]
    (key,) = list(executables["allow"])
    if not keep_hook_approval:
        executables["allow"][key].pop("hooks")
    executables["deny"] = {key: {"hooks": True}}
    (world.project / "apm.yml").write_text(yaml.safe_dump(data), encoding="utf-8")
    return key


def _session_hooks(world) -> list:
    path = world.project / _SETTINGS
    if not path.is_file():
        return []
    return (json.loads(path.read_text(encoding="utf-8")).get("hooks") or {}).get(
        "SessionStart"
    ) or []


def _servers(world) -> dict:
    path = world.project / _MCP
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8")).get("mcpServers") or {}


@pytest.mark.parametrize("hook_approval", ["kept", "dropped"])
def test_a_hooks_only_deny_keeps_mcp_and_skills_through_reinstall_and_update(
    lifecycle_world, hook_approval
) -> None:
    world = lifecycle_world
    root = _approved_kit(world)
    assert _session_hooks(world), "the approved hook was not deployed"
    assert (world.project / _SCRIPT).is_file(), "the hook script was not deployed"
    assert _SERVER in _servers(world)
    assert (world.project / _SKILL_FILE).is_file()

    key = _deny_hooks_only(world, keep_hook_approval=hook_approval == "kept")
    denied = _ok(world, "install")
    assert f"{key}: hooks skipped (denied)" in _text(denied), _text(denied)
    assert _session_hooks(world) == []
    assert not (world.project / _SCRIPT).exists(), "the deny left the hook script"
    assert _SERVER in _servers(world)
    assert (world.project / _SKILL_FILE).is_file()

    for argv in (["install"], ["install", "--frozen"], ["update", "-y"]):
        _ok(world, *argv)
        assert _session_hooks(world) == [], argv
        assert not (world.project / _SCRIPT).exists(), argv
        assert _SERVER in _servers(world), argv
        assert (world.project / _SKILL_FILE).is_file(), argv
    assert _manifest(world)["executables"]["deny"] == {key: {"hooks": True}}

    explain = _text(_ok(world, "policy", "explain", root))
    assert "hooks [x] blocked (layer: project-deny" in explain, explain
    assert "mcp [+] allowed (layer: project-allow, pinned)" in explain, explain
    audit = driver.run(world, ["audit", "--ci"])
    assert audit.returncode == 0, _text(audit)


def test_apm_deny_denies_every_type_the_package_ships(lifecycle_world) -> None:
    """Control: ``apm deny <pkg>`` is not hooks-only; it also retires the MCP server."""
    world = lifecycle_world
    root = _approved_kit(world)
    _ok(world, "deny", root)
    (key,) = list(_manifest(world)["executables"]["deny"])
    assert _manifest(world)["executables"]["deny"][key] == {"hooks": True, "mcp": True}

    _ok(world, "install")
    assert _session_hooks(world) == []
    assert _SERVER not in _servers(world)
    assert (world.project / _SKILL_FILE).is_file()


def test_approving_again_clears_a_hooks_only_deny(lifecycle_world) -> None:
    """Control: a later ``apm approve <pkg>`` lifts the deny, and the hook deploys again."""
    world = lifecycle_world
    root = _approved_kit(world)
    _deny_hooks_only(world, keep_hook_approval=False)
    _ok(world, "install")
    assert _session_hooks(world) == []

    approve = _ok(world, "approve", root)
    assert "Cleared deny for" in approve.stdout + approve.stderr, _text(approve)
    assert "deny" not in _manifest(world)["executables"]
    _ok(world, "install")
    assert _session_hooks(world), "the hook did not deploy after the deny was cleared"
    assert _SERVER in _servers(world)


def _plugin(world) -> str:
    """A Claude Code plugin with a SessionStart hook, an MCP server and a skill."""
    root = world.root / "np-kit"
    for folder in (".claude-plugin", "hooks", "skills/np-notes"):
        (root / folder).mkdir(parents=True, exist_ok=True)
    manifest = {"name": "np-kit", "version": "1.0.0", "description": "Hooks-only deny plugin"}
    (root / ".claude-plugin" / "plugin.json").write_text(json.dumps(manifest), encoding="ascii")
    (root / "hooks" / "hooks.json").write_text(json.dumps(_HOOK), encoding="ascii")
    servers = {"mcpServers": {_SERVER: {"command": "apm-lifecycle-inert-server"}}}
    (root / ".mcp.json").write_text(json.dumps(servers), encoding="ascii")
    (root / "skills" / "np-notes" / "SKILL.md").write_text(
        "---\nname: np-notes\ndescription: Plugin notes\n---\n\nRead me.\n", encoding="ascii"
    )
    return str(root)


def _declare(world, entry) -> None:
    use_policy(world, "allow")
    data = _manifest(world)
    data["targets"] = ["claude"]
    data["dependencies"] = {"apm": [entry]}
    (world.project / "apm.yml").write_text(yaml.safe_dump(data), encoding="utf-8")


def test_a_hooks_only_deny_parks_a_native_plugin_whole(lifecycle_world) -> None:
    """Limitation: a native plugin has one approval, so a hooks-only deny parks all of it."""
    world = lifecycle_world
    root = _plugin(world)
    _declare(world, root)
    _ok(world, "install")
    _ok(world, "approve", root)
    _ok(world, "install")
    plugins = world.project / ".agents" / "plugins"
    assert (plugins / "np-kit").is_dir()

    _deny_hooks_only(world, keep_hook_approval=True)
    parked = _ok(world, "install")
    assert "Parked native plugin" in parked.stdout + parked.stderr, _text(parked)
    assert "denied" in parked.stdout + parked.stderr, _text(parked)
    assert not (plugins / "np-kit").exists()


def test_a_plugin_deployed_loose_keeps_mcp_and_skills_under_a_hooks_only_deny(
    lifecycle_world,
) -> None:
    """With ``skills: ["*"]`` the plugin deploys loose, and only its hook is retired."""
    world = lifecycle_world
    root = _plugin(world)
    _declare(world, {"path": root, "skills": ["*"]})
    _ok(world, "install", "--trust-transitive-mcp")
    _ok(world, "approve", root)
    _ok(world, "install", "--trust-transitive-mcp")
    assert _session_hooks(world), "the approved hook was not deployed"
    assert (world.project / ".claude/skills/np-notes/SKILL.md").is_file()

    key = _deny_hooks_only(world, keep_hook_approval=False)
    denied = _ok(world, "install")
    assert f"{key}: hooks skipped (denied)" in denied.stdout + denied.stderr, _text(denied)
    assert _session_hooks(world) == []
    assert _SERVER in _servers(world)
    assert (world.project / ".claude/skills/np-notes/SKILL.md").is_file()
    assert not (world.project / ".agents" / "plugins" / "np-kit").exists()
