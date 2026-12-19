"""A 1.0.0 loose install of a packed Claude plugin converges to the whole native plugin (#6823).

1.0.0 installed ``apm install <bundle>`` loose: the skill and hook as files, and the
plugin's ``${CLAUDE_PLUGIN_ROOT}`` MCP server written into the project's ``.mcp.json``
(or ``~/.claude.json``) with the variable unresolved, so it never started. Re-running
the same command on the candidate removes that entry by the receipt 1.0.0 wrote,
registers the plugin whole, and a second run changes nothing (QL oracle c).
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tests.integration._claude_plugin_bundle_kit import (
    _PLUGIN,
    _SERVER,
    _VARIABLE,
    _evidence,
    _registered,
    _rehash,
    _Scope,
    _unresolved,
    _World,
)
from tests.lifecycle import driver, law_c
from tests.lifecycle.upgrade.lane import candidate_engine, producer_engine

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.upgrade_cell,
    pytest.mark.promise("P-LAW-upgrade.previous_release_state_accepted"),
]

PREVIOUS = "1.0.0"


class _Roots:
    """The driver world for one scope: project (or HOME), HOME and APM_HOME."""

    def __init__(self, scope: _Scope) -> None:
        self.project = scope.cwd
        self.home = scope.world.home
        self.apm_home = Path(scope.world.env["APM_HOME"])
        self.env = scope.world.env


def _install_args(scope: _Scope, bundle: Path) -> list[str]:
    return ["install", *scope.flags, "--no-policy", "--target", "claude", str(bundle)]


def _candidate(scope: _Scope, bundle: Path):
    """The candidate's ``apm install <bundle>``, judged by the driver's laws."""
    return driver.run(
        _Roots(scope),
        _install_args(scope, bundle),
        scope="user" if scope.user else "project",
        entry_point=candidate_engine().command,
    )


def _release(scope: _Scope, bundle: Path) -> subprocess.CompletedProcess:
    """The previous release's install: the state the candidate starts from."""
    return subprocess.run(
        [*producer_engine(PREVIOUS).command, *_install_args(scope, bundle)],
        cwd=scope.cwd,
        env=scope.world.env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
        check=False,
    )


def _loose_servers(scope: _Scope) -> dict:
    path = scope.world.home / ".claude.json" if scope.user else scope.root / ".mcp.json"
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8")).get("mcpServers") or {}


def _loose_hooks(scope: _Scope) -> list[str]:
    """Hook commands in the scope's Claude settings that run the bundle's start script."""
    if not scope.settings.is_file():
        return []
    hooks = json.loads(scope.settings.read_text(encoding="utf-8")).get("hooks") or {}
    return [
        hook.get("command", "")
        for entries in hooks.values()
        for entry in entries
        for hook in entry.get("hooks", [])
        if "start.sh" in hook.get("command", "")
    ]


@pytest.mark.parametrize("scope_name", ["project", "user"])
def test_a_previous_loose_install_converges_to_the_whole_native_plugin(
    tmp_path: Path, scope_name: str
) -> None:
    (candidate,) = candidate_engine().command
    scope = _Scope(_World(tmp_path / "world", Path(candidate)), scope_name)
    bundle, _key = scope.world.pack()
    previous = _release(scope, bundle)
    assert previous.returncode == 0, _evidence(previous)
    loose = _loose_servers(scope)
    assert loose[_SERVER]["args"] == [f"{_VARIABLE}/skills/s/server.js"], loose
    skill = scope.root / ".claude" / "skills" / "s" / "SKILL.md"
    assert skill.is_file(), _evidence(previous)  # gate off: 1.0.0 deployed it loose
    assert _loose_hooks(scope), _evidence(previous)

    upgraded = _candidate(scope, bundle)

    assert upgraded.returncode == 0, _evidence(upgraded)
    assert _SERVER not in _loose_servers(scope), _evidence(upgraded)
    # Copilot #7186 bundle_route.py:41: the loose skill and hook retire, never run twice.
    assert not skill.exists(), _evidence(upgraded)
    assert _loose_hooks(scope) == [], _evidence(upgraded)
    assert _unresolved(scope.root) == [], _evidence(upgraded)
    retired = [ln for ln in _lines(upgraded) if "Retired" in ln]
    assert [ln.strip() for ln in retired] == [_RETIRED], _evidence(upgraded)
    plugin = _registered(scope.settings)
    assert plugin == (scope.root / ".agents" / "plugins" / _PLUGIN).resolve(), _evidence(upgraded)
    servers = json.loads((plugin / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    assert servers[_SERVER]["args"] == [f"{_VARIABLE}/skills/s/server.js"]
    roots = law_c.world_roots(_Roots(scope))
    before = law_c.capture(roots)
    again = _candidate(scope, bundle)
    assert again.returncode == 0, _evidence(again)
    assert law_c.capture(roots) == before, _evidence(again)
    assert not [ln for ln in _lines(again) if "loose install" in ln], _evidence(again)


_RETIRED = (
    "[i] Retired 2 file(s) from the loose install of local bundle 'rh-pack'; its native "
    "plugin now provides them. If another local bundle installed the same files, re-run "
    "its install."
)


def _lines(result) -> list[str]:
    return (result.stdout + result.stderr).splitlines()


def _loose_rows(scope: _Scope) -> list[str]:
    from apm_cli.utils.yaml_io import load_yaml

    lock_dir = Path(scope.world.env["APM_HOME"]) if scope.user else scope.root
    return list(load_yaml(lock_dir / "apm.lock.yaml").get("local_deployed_files") or [])


@pytest.mark.parametrize("scope_name", ["project", "user"])
def test_an_edited_loose_file_is_kept_and_named_when_the_plugin_replaces_it(
    tmp_path: Path, scope_name: str
) -> None:
    """QL (3)(b): a loose file the user changed since 1.0.0 wrote it is kept, with
    its lock row, and named once with the remedy; the rest still retires."""
    (candidate,) = candidate_engine().command
    scope = _Scope(_World(tmp_path / "world", Path(candidate)), scope_name)
    bundle, _key = scope.world.pack()
    assert _release(scope, bundle).returncode == 0
    skill = scope.root / ".claude" / "skills" / "s" / "SKILL.md"
    skill.write_text(skill.read_text(encoding="utf-8") + "My note.\n", encoding="utf-8")

    upgraded = _candidate(scope, bundle)

    assert upgraded.returncode == 0, _evidence(upgraded)
    assert skill.read_text(encoding="utf-8").endswith("My note.\n"), _evidence(upgraded)
    named = [ln for ln in _lines(upgraded) if "SKILL.md" in ln and "Kept" in ln]
    assert len(named) == 1 and "Remove it yourself" in named[0], _evidence(upgraded)
    rows = _loose_rows(scope)
    assert [row for row in rows if row.endswith("skills/s/SKILL.md")], rows
    assert not (scope.root / ".claude" / "skills" / "s" / "server.js").exists()
    assert _loose_hooks(scope) == [], _evidence(upgraded)


@pytest.mark.parametrize("scope_name", ["project", "user"])
def test_a_parked_plugin_retires_nothing_of_the_loose_install(
    tmp_path: Path, scope_name: str
) -> None:
    """QL (3)(e): with the executables gate on the plugin parks, unregistered, so
    the loose skill stays as 1.0.0 left it (the gate itself withdraws the loose
    hooks, as on any install that turns it on)."""
    (candidate,) = candidate_engine().command
    scope = _Scope(_World(tmp_path / "world", Path(candidate)), scope_name)
    bundle, _key = scope.world.pack()
    assert _release(scope, bundle).returncode == 0
    scope.grant(None)  # the gate on, nothing approved
    skill = scope.root / ".claude" / "skills" / "s" / "SKILL.md"
    assert skill.is_file()
    rows = [row for row in _loose_rows(scope) if "/skills/" in row]

    parked = _candidate(scope, bundle)

    assert parked.returncode == 0, _evidence(parked)
    assert _registered(scope.settings) is None, _evidence(parked)
    assert skill.is_file(), _evidence(parked)
    assert [row for row in _loose_rows(scope) if "/skills/" in row] == rows, _evidence(parked)
    assert not [ln for ln in _lines(parked) if "loose install" in ln], _evidence(parked)


def test_a_failed_registration_retires_nothing_of_the_loose_install(tmp_path: Path) -> None:
    """QL (3)(c): when the plugin cannot be registered (settings.json unreadable as
    JSON), nothing of the loose install retires: the worst case is the status quo."""
    (candidate,) = candidate_engine().command
    scope = _Scope(_World(tmp_path / "world", Path(candidate)), "project")
    bundle, _key = scope.world.pack()
    assert _release(scope, bundle).returncode == 0
    skill = scope.root / ".claude" / "skills" / "s" / "SKILL.md"
    rows = _loose_rows(scope)
    scope.settings.write_text("{not json", encoding="utf-8")

    failed = _candidate(scope, bundle)

    assert failed.returncode == 1, _evidence(failed)
    assert scope.settings.read_text(encoding="utf-8") == "{not json", _evidence(failed)
    assert skill.is_file(), _evidence(failed)
    assert _loose_rows(scope) == rows, _evidence(failed)
    assert not [ln for ln in _lines(failed) if "Retired" in ln], _evidence(failed)


def test_a_file_another_loose_bundle_may_share_is_kept_when_the_plugin_replaces_one(
    tmp_path: Path,
) -> None:
    """QL (3) cross-bundle: the lock records no bundle per loose file, so while another
    bundle's loose files stand, a file the plugin's bundle also ships may be that
    bundle's: it is kept with its row and named once; only the plugin's own hooks
    retire, and the other bundle keeps everything."""
    (candidate,) = candidate_engine().command
    scope = _Scope(_World(tmp_path / "world", Path(candidate)), "project")
    bundle, _key = scope.world.pack()
    other, _ = scope.world.pack(plugin="other-pack", server_name="other-mcp")
    extra = other / "skills" / "t" / "SKILL.md"
    extra.parent.mkdir(parents=True)
    extra.write_text("---\nname: t\ndescription: other\n---\nReply.\n", encoding="utf-8")
    _rehash(other, "skills/t/SKILL.md")
    for packed in (bundle, other):
        assert _release(scope, packed).returncode == 0
    shared = scope.root / ".claude" / "skills" / "s" / "SKILL.md"
    assert shared.is_file() and (scope.root / ".claude" / "skills" / "t" / "SKILL.md").is_file()

    upgraded = _candidate(scope, bundle)

    assert upgraded.returncode == 0, _evidence(upgraded)
    assert _registered(scope.settings) == (scope.root / ".agents" / "plugins" / _PLUGIN).resolve()
    assert shared.is_file(), _evidence(upgraded)
    assert (scope.root / ".claude" / "skills" / "t" / "SKILL.md").is_file()
    assert ".claude/skills/s/SKILL.md" in _loose_rows(scope), _loose_rows(scope)
    kept = [ln for ln in _lines(upgraded) if "Kept" in ln and "local bundle 'rh-pack'" in ln]
    assert len(kept) == 1 and "another local bundle" in kept[0], _evidence(upgraded)
    hooks = _loose_hooks(scope)
    assert len(hooks) == 1 and "other-pack" in hooks[0], hooks


def test_a_hooked_bundle_with_the_same_files_keeps_them_when_the_plugin_replaces_one(
    tmp_path: Path,
) -> None:
    """QL (3) cross-bundle: another loose bundle shipping the very same files at the
    same paths is still named by its own hook scripts, so the shared files stay."""
    (candidate,) = candidate_engine().command
    scope = _Scope(_World(tmp_path / "world", Path(candidate)), "project")
    bundle, _key = scope.world.pack()
    other, _ = scope.world.pack(plugin="other-pack", server_name="other-mcp")
    for packed in (bundle, other):
        assert _release(scope, packed).returncode == 0
    shared = scope.root / ".claude" / "skills" / "s" / "SKILL.md"

    upgraded = _candidate(scope, bundle)

    assert upgraded.returncode == 0, _evidence(upgraded)
    assert shared.is_file(), _evidence(upgraded)
    assert ".claude/skills/s/SKILL.md" in _loose_rows(scope), _loose_rows(scope)
    kept = [ln for ln in _lines(upgraded) if "Kept" in ln and "local bundle 'rh-pack'" in ln]
    assert len(kept) == 1 and "another local bundle" in kept[0], _evidence(upgraded)
    assert ".claude/skills/s/server.js" in _loose_rows(scope), _loose_rows(scope)
    assert not [ln for ln in _lines(upgraded) if "Retired 2 file" in ln], _evidence(upgraded)
    hooks = _loose_hooks(scope)
    assert len(hooks) == 1 and "other-pack" in hooks[0], hooks
