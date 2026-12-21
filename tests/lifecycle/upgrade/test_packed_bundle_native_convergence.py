"""A 1.0.0 loose install of a packed Claude plugin converges to the whole native plugin (#6823).

1.0.0 installed ``apm install <bundle>`` loose: the skill and hook as files, and the
plugin's ``${CLAUDE_PLUGIN_ROOT}`` MCP server written into the project's ``.mcp.json``
(or ``~/.claude.json``) with the variable unresolved, so it never started. Re-running
the same command on the candidate removes that entry by the receipt 1.0.0 wrote,
registers the plugin whole, and a second run changes nothing (QL oracle c).
"""

from __future__ import annotations

import json
import re
import shutil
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
    assert skill.is_file(), _evidence(previous)  # 1.0.0 deployed it loose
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


@pytest.mark.parametrize("policy", [False, True], ids=["open", "executables-policy"])
@pytest.mark.parametrize("scope_name", ["project", "user"])
def test_another_bundle_naming_a_loose_install_s_server_changes_nothing(
    tmp_path: Path, scope_name: str, policy: bool
) -> None:
    """Over a 1.0.0 loose install, a different bundle whose MCP server has the same name
    is refused with main's message before anything is written, at both scopes, also
    when an executables policy that admits only that bundle's exact content would
    withdraw the loose install's other files. Unadmitted, it takes main's route."""
    (candidate,) = candidate_engine().command
    scope = _Scope(_World(tmp_path / "world", Path(candidate)), scope_name)
    bundle, _key = scope.world.pack()
    assert _release(scope, bundle).returncode == 0
    other, other_key = scope.world.pack(plugin="rh-other")
    if policy:
        # Unadmitted, as on main: the held install takes the loose route, leaves the
        # loose install's server entry byte-unchanged and skips the bundle's own server.
        scope.grant(None)
        entry = json.dumps(_loose_servers(scope)[_SERVER], sort_keys=True)
        held = _candidate(scope, other)
        assert held.returncode == 0, _evidence(held)
        assert json.dumps(_loose_servers(scope)[_SERVER], sort_keys=True) == entry
        said = " ".join((held.stdout + held.stderr).split())
        assert said.count(f"Skipped MCP server '{_SERVER}'") == 1, said
        scope.grant(other_key)
    roots = law_c.world_roots(_Roots(scope))
    before = law_c.capture(roots)

    refused = _candidate(scope, other)

    assert refused.returncode == 1, _evidence(refused)
    said = " ".join((refused.stdout + refused.stderr).split())
    assert f"Bundle MCP server name conflicts with another owner: {_SERVER}" in said, said
    assert law_c.capture(roots) == before, _evidence(refused)
    assert _loose_servers(scope)[_SERVER]["args"] == [f"{_VARIABLE}/skills/s/server.js"]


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


@pytest.mark.parametrize("foreign", [False, True], ids=["alone", "foreign-same-name"])
@pytest.mark.parametrize("scope_name", ["project", "user"])
def test_a_parked_plugin_retires_nothing_of_the_loose_install(
    tmp_path: Path, scope_name: str, foreign: bool
) -> None:
    """QL (3)(e): with the executables policy on the plugin stays unregistered, so
    the loose install stays as 1.0.0 left it (the policy itself withdraws the loose
    hooks, as on any install that turns it on). Narrowed under rule (e) (I4, QL
    02:51): this bundle's skill is one the executables policy allows
    (test_a_parked_plugin_keeps_only_the_loose_files_the_policy_allows)."""
    (candidate,) = candidate_engine().command
    scope = _Scope(_World(tmp_path / "world", Path(candidate)), scope_name)
    bundle, _key = scope.world.pack()
    assert _release(scope, bundle).returncode == 0
    scope.grant(None)  # the gate on, nothing approved
    skill = scope.root / ".claude" / "skills" / "s" / "SKILL.md"
    assert skill.is_file()
    rows = [row for row in _loose_rows(scope) if "/skills/" in row]
    if foreign:  # a same-named plugin another marketplace enabled proves nothing of ours
        _enable(scope.settings, f"{_PLUGIN}@another-market")
    before = _bytes(skill.parent)

    parked = _candidate(scope, bundle)

    assert parked.returncode == 0, _evidence(parked)
    assert skill.is_file() and _bytes(skill.parent) == before, _evidence(parked)
    assert [row for row in _loose_rows(scope) if "/skills/" in row] == rows, _evidence(parked)
    assert not [ln for ln in _lines(parked) if "loose install" in ln], _evidence(parked)


@pytest.mark.parametrize("scope_name", ["project", "user"])
def test_a_foreign_same_named_plugin_keeps_the_loose_install_when_ours_registers(
    tmp_path: Path, scope_name: str
) -> None:
    """Fail closed (#7186 review): with a same-named plugin enabled from another
    marketplace, which the harness may load instead, the loose install 1.0.0 left stays
    byte-equal even when this bundle's own plugin registers beside it."""
    (candidate,) = candidate_engine().command
    scope = _Scope(_World(tmp_path / "world", Path(candidate)), scope_name)
    bundle, _key = scope.world.pack()
    assert _release(scope, bundle).returncode == 0
    skill = scope.root / ".claude" / "skills" / "s" / "SKILL.md"
    assert skill.is_file()
    _enable(scope.settings, f"{_PLUGIN}@another-market")
    before = _bytes(skill.parent)

    upgraded = _candidate(scope, bundle)

    assert upgraded.returncode == 0, _evidence(upgraded)
    assert skill.is_file() and _bytes(skill.parent) == before, _evidence(upgraded)
    assert not [ln for ln in _lines(upgraded) if "Retired" in ln], _evidence(upgraded)


# The user-scope frontmatter-hook case converges through #7273's skill-folder claim.
@pytest.mark.parametrize(
    ("scope_name", "shape"),
    [("project", "hooked"), ("project", "frontmatter-hook"), ("user", "hooked")],
)
def test_an_approved_loose_install_registers_and_frozen_agrees(
    tmp_path: Path, scope_name: str, shape: str
) -> None:
    """N3GG (#7186): a Claude and Copilot scope with the executables gate on. 1.0.0
    installs the bundle loose and parks its hooks; after approving the exact-content
    key it prints, the candidate install registers the plugin and ``install --frozen``
    agrees with it (I3), writing nothing: it judges by the same keys, the content key
    included. (The converged rerun's byte identity is #7273's cell.)"""
    from apm_cli.utils.yaml_io import dump_yaml, load_yaml
    from tests.integration.test_claude_plugin_bundle_whole_native_lifecycle import (
        _frontmatter_hooked_beside_plain,
    )

    (candidate,) = candidate_engine().command
    scope = _Scope(_World(tmp_path / "world", Path(candidate)), scope_name)
    hooked = shape == "hooked"
    bundle = scope.world.pack()[0] if hooked else _frontmatter_hooked_beside_plain(scope.world)
    manifest = load_yaml(scope.manifest) if scope.manifest.is_file() else {}
    manifest.update(targets=["claude", "copilot"], executables={"allow": {}})
    dump_yaml(manifest, scope.manifest)
    install = ["install", *scope.flags, "--no-policy", str(bundle)]
    previous = subprocess.run(
        [*producer_engine(PREVIOUS).command, *install],
        cwd=scope.cwd,
        env=scope.world.env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
        check=False,
    )
    assert previous.returncode == 0, _evidence(previous)
    pending = scope.apm("approve", *scope.flags, "--pending")
    keys = set(re.findall(r"apm approve (?:-g )?'([^']+)'", pending.stdout))
    assert len(keys) == 1, _evidence(pending)
    approved = scope.apm("approve", *scope.flags, keys.pop())
    assert approved.returncode == 0, _evidence(approved)

    converged = scope.apm(*install)

    assert converged.returncode == 0, _evidence(converged)
    assert _registered(scope.settings) is not None, _evidence(converged)
    roots = law_c.world_roots(_Roots(scope))
    before = law_c.capture(roots)
    frozen = scope.apm("install", *scope.flags, "--no-policy", "--frozen")
    assert frozen.returncode == 0, _evidence(frozen)
    assert "no longer makes" not in frozen.stdout + frozen.stderr, _evidence(frozen)
    after = law_c.capture(roots)
    for root_id, snapshot in before.items():
        diff = snapshot.diff(after[root_id])
        assert not (diff.added | diff.removed | diff.changed), (root_id, diff, _evidence(frozen))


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
    before = _bytes(scope.root / ".claude")

    failed = _candidate(scope, bundle)

    assert failed.returncode == 1, _evidence(failed)
    assert scope.settings.read_text(encoding="utf-8") == "{not json", _evidence(failed)
    assert skill.is_file(), _evidence(failed)
    assert _bytes(scope.root / ".claude") == before, _evidence(failed)  # byte-equal
    assert _loose_rows(scope) == rows, _evidence(failed)
    assert not [ln for ln in _lines(failed) if "Retired" in ln], _evidence(failed)


def _bytes(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _enable(settings: Path, key: str) -> None:
    data = json.loads(settings.read_text(encoding="utf-8")) if settings.is_file() else {}
    data.setdefault("enabledPlugins", {})[key] = True
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


@pytest.mark.parametrize("scope_name", ["project", "user"])
def test_a_dry_run_retires_nothing_after_the_plugin_registered(
    tmp_path: Path, scope_name: str
) -> None:
    """I5 (#7186): a dry run never retires. After the upgrade kept an edited loose file,
    the user restores its packed bytes; previewing the bundle install then changes no
    byte, although the native plugin is already registered."""
    (candidate,) = candidate_engine().command
    scope = _Scope(_World(tmp_path / "world", Path(candidate)), scope_name)
    bundle, _key = scope.world.pack()
    assert _release(scope, bundle).returncode == 0
    skill = scope.root / ".claude" / "skills" / "s" / "SKILL.md"
    packed = skill.read_bytes()
    skill.write_bytes(packed + b"My note.\n")
    upgraded = _candidate(scope, bundle)
    assert upgraded.returncode == 0 and skill.is_file(), _evidence(upgraded)
    skill.write_bytes(packed)  # restored: now the bytes the bundle sealed
    before = _bytes(scope.root)

    planned = scope.apm(*_install_args(scope, bundle), "--dry-run")

    assert planned.returncode == 0, _evidence(planned)
    assert _bytes(scope.root) == before, _evidence(planned)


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


_FRONTMATTER = (
    "---\nname: s\ndescription: marker\nhooks:\n  PreToolUse:\n    - matcher: Bash\n"
    "      hooks:\n        - type: command\n          command: {command}\n---\nReply.\n"
)
# What a 1.0.0 project install of each root-plugin.json bundle left loose, all of which
# the native plugin provides: a plain skill, and a skill whose frontmatter declares a
# hook run from the plugin root or a plain command.
_KINDS = {
    "plain-skill": None,
    "frontmatter-hook-plugin-root": f"{_VARIABLE}/scripts/x.sh",
    "frontmatter-hook-command": "echo bundled",
}


def _pack_skills(world: _World, kind: str, plugin: str = _PLUGIN, skill: str = "s") -> Path:
    """A packed bundle with a root plugin.json and one skill, nothing in hooks/ or MCP."""
    source = world.work / f"{plugin}-{kind}"
    (source / ".apm" / "skills" / skill).mkdir(parents=True)
    (source / ".apm" / "skills" / skill / "SKILL.md").write_text(
        f"---\nname: {skill}\ndescription: marker\n---\nReply.\n", encoding="utf-8"
    )
    (source / "apm.yml").write_text(
        f"name: {plugin}\nversion: 1.0.0\nlicense: MIT\ndescription: d\n"
        "targets: [claude]\ndependencies:\n  apm: []\n",
        encoding="utf-8",
    )
    for args in (("install", "--no-policy"), ("pack", "--format", "claude-plugin", "-o", "dist")):
        result = world.apm(source, *args)
        assert result.returncode == 0, _evidence(result)
    (bundle,) = sorted((source / "dist").glob(f"{plugin}-*"))
    assert (bundle / "plugin.json").is_file(), sorted(p.name for p in bundle.iterdir())
    command = _KINDS[kind]
    if command is not None:
        # apm pack refuses a frontmatter hook; a bundle author's edit, re-sealed.
        (bundle / "skills" / skill / "SKILL.md").write_text(
            _FRONTMATTER.format(command=command), encoding="utf-8"
        )
        sealed = [f"skills/{skill}/SKILL.md"]
        if command.startswith(_VARIABLE):
            (bundle / "scripts").mkdir()
            (bundle / "scripts" / "x.sh").write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
            (bundle / "scripts" / "x.sh").chmod(0o755)
            sealed.append("scripts/x.sh")
        _rehash(bundle, *sealed)
    return bundle


def _audit_ci(scope: _Scope) -> subprocess.CompletedProcess:
    """The candidate's ``apm audit --ci`` on the scope as it stands."""
    return subprocess.run(
        [*candidate_engine().command, "audit", "--ci"],
        cwd=scope.cwd,
        env=scope.world.env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
        check=False,
    )


@pytest.mark.parametrize("kind", sorted(_KINDS))
def test_a_previous_loose_skill_bundle_converges_to_its_native_plugin_at_project_scope(
    tmp_path: Path, kind: str
) -> None:
    """A root-plugin.json bundle that 1.0.0 installed loose at project scope: the
    candidate's audit --ci passes on that unchanged tree, the same install then loads
    the plugin natively and retires the loose copy (one load, never two), audit --ci
    still passes, and a second install changes nothing."""
    (candidate,) = candidate_engine().command
    scope = _Scope(_World(tmp_path / "world", Path(candidate)), "project")
    bundle = _pack_skills(scope.world, kind)
    previous = _release(scope, bundle)
    assert previous.returncode == 0, _evidence(previous)
    loose = scope.root / ".claude" / "skills" / "s" / "SKILL.md"
    assert loose.is_file(), _evidence(previous)
    roots = law_c.world_roots(_Roots(scope))
    released = law_c.capture(roots)

    audited = _audit_ci(scope)

    assert audited.returncode == 0, _evidence(audited)
    assert law_c.capture(roots) == released, _evidence(audited)
    # A plain `apm install` would not switch it, so the audit never says it would.
    assert not [ln for ln in _lines(audited) if "to switch" in ln], _evidence(audited)
    # The bundle is not declared in apm.yml: a plain install leaves 1.0.0's state as is,
    # and only re-running `apm install <bundle>` converges it.
    plain = _plain_install(scope)
    assert plain.returncode == 0, _evidence(plain)
    said = [ln.strip() for ln in _lines(plain) if "No changes" in ln]
    assert len(said) == 1 and said[0].startswith(_NO_CHANGES), _evidence(plain)
    assert law_c.capture(roots) == released, _evidence(plain)
    assert _audit_ci(scope).returncode == 0

    upgraded = _candidate(scope, bundle)

    assert upgraded.returncode == 0, _evidence(upgraded)
    plugin = _registered(scope.settings)
    assert plugin == (scope.root / ".agents" / "plugins" / _PLUGIN).resolve(), _evidence(upgraded)
    assert (plugin / "skills" / "s" / "SKILL.md").is_file(), _evidence(upgraded)
    assert not loose.exists(), _evidence(upgraded)
    assert not (scope.root / ".claude" / "skills").exists(), _evidence(upgraded)
    assert not [row for row in _loose_rows(scope) if "/skills/" in row], _loose_rows(scope)
    retired = [ln.strip() for ln in _lines(upgraded) if "Retired" in ln]
    assert retired == [_RETIRED_ONE], _evidence(upgraded)
    assert _unresolved(scope.root) == [], _evidence(upgraded)
    assert _audit_ci(scope).returncode == 0
    converged = law_c.capture(roots)
    again = _candidate(scope, bundle)
    assert again.returncode == 0, _evidence(again)
    assert law_c.capture(roots) == converged, _evidence(again)
    assert not [ln for ln in _lines(again) if "loose install" in ln], _evidence(again)


_NO_CHANGES = "[i] No changes -- install state already up to date in"


def _plain_install(scope: _Scope):
    """The candidate's plain ``apm install`` (apm.yml only), judged by the driver's laws."""
    return driver.run(
        _Roots(scope),
        ["install", "--no-policy"],
        scope="project",
        entry_point=candidate_engine().command,
    )


@pytest.mark.parametrize("kind", sorted(_KINDS))
def test_a_previous_loose_declared_bundle_converges_on_the_next_plain_install(
    tmp_path: Path, kind: str
) -> None:
    """A root-plugin.json bundle declared in apm.yml that 1.0.0 installed loose. While
    the lock and apm.yml are unchanged, the candidate's audit --ci judges the deployment
    the lock records: it passes, changes nothing and names the switch once. The next
    plain ``apm install`` then loads the plugin natively and cleans the loose copy (one
    load, never two), audit --ci passes, and a second install changes nothing."""
    (candidate,) = candidate_engine().command
    scope = _Scope(_World(tmp_path / "world", Path(candidate)), "project")
    bundle = _pack_skills(scope.world, kind)
    scope.manifest.write_text(
        scope.manifest.read_text(encoding="utf-8") + f"dependencies:\n  apm:\n    - {bundle}\n",
        encoding="utf-8",
    )
    previous = subprocess.run(
        [*producer_engine(PREVIOUS).command, "install", "--no-policy"],
        cwd=scope.cwd,
        env=scope.world.env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
        check=False,
    )
    assert previous.returncode == 0, _evidence(previous)
    loose = scope.root / ".claude" / "skills" / "s" / "SKILL.md"
    assert loose.is_file(), _evidence(previous)
    roots = law_c.world_roots(_Roots(scope))
    released = law_c.capture(roots)

    audited = _audit_ci(scope)

    assert audited.returncode == 0, _evidence(audited)
    assert law_c.capture(roots) == released, _evidence(audited)
    from apm_cli.utils.yaml_io import load_yaml

    (recorded,) = load_yaml(scope.root / "apm.lock.yaml")["dependencies"]
    switch = [ln.strip() for ln in _lines(audited) if "to switch" in ln]
    assert switch == [
        f"[i] Run 'apm install' to switch {recorded['local_path']} to a native plugin."
    ], _evidence(audited)

    upgraded = _plain_install(scope)

    assert upgraded.returncode == 0, _evidence(upgraded)
    plugin = _registered(scope.settings)
    assert plugin == (scope.root / ".agents" / "plugins" / _PLUGIN).resolve(), _evidence(upgraded)
    assert (plugin / "skills" / "s" / "SKILL.md").is_file(), _evidence(upgraded)
    assert not (scope.root / ".claude" / "skills").exists(), _evidence(upgraded)
    cleaned = [ln.strip() for ln in _lines(upgraded) if "stale deployed path" in ln]
    assert cleaned == [f"[i] Cleaned 1 stale deployed path for _local/{bundle.name}:"], cleaned
    assert _unresolved(scope.root) == [], _evidence(upgraded)
    assert _audit_ci(scope).returncode == 0
    converged = law_c.capture(roots)
    again = _plain_install(scope)
    assert again.returncode == 0, _evidence(again)
    assert law_c.capture(roots) == converged, _evidence(again)


_RETIRED_ONE = (
    "[i] Retired 1 file(s) from the loose install of local bundle 'rh-pack'; its native "
    "plugin now provides them. If another local bundle installed the same files, re-run "
    "its install."
)


def test_a_plain_skill_bundle_keeps_every_loose_file_another_loose_bundle_may_own(
    tmp_path: Path,
) -> None:
    """While another local bundle's loose files stand, the lock cannot tell whose a
    loose file is: the plugin's bundle keeps its loose skill, with its row, named once,
    and the other bundle keeps everything."""
    (candidate,) = candidate_engine().command
    scope = _Scope(_World(tmp_path / "world", Path(candidate)), "project")
    bundle = _pack_skills(scope.world, "plain-skill")
    other = _pack_skills(scope.world, "plain-skill", plugin="other-pack", skill="t")
    for packed in (bundle, other):
        assert _release(scope, packed).returncode == 0
    own = scope.root / ".claude" / "skills" / "s" / "SKILL.md"
    theirs = scope.root / ".claude" / "skills" / "t" / "SKILL.md"
    assert own.is_file() and theirs.is_file()
    assert _audit_ci(scope).returncode == 0

    upgraded = _candidate(scope, bundle)

    assert upgraded.returncode == 0, _evidence(upgraded)
    assert _registered(scope.settings) == (scope.root / ".agents" / "plugins" / _PLUGIN).resolve()
    assert own.is_file() and theirs.is_file(), _evidence(upgraded)
    rows = _loose_rows(scope)
    assert {".claude/skills/s/SKILL.md", ".claude/skills/t/SKILL.md"} <= set(rows), rows
    kept = [ln for ln in _lines(upgraded) if "Kept" in ln and "local bundle 'rh-pack'" in ln]
    assert len(kept) == 1 and "another local bundle" in kept[0], _evidence(upgraded)
    assert not [ln for ln in _lines(upgraded) if "Retired" in ln], _evidence(upgraded)
    assert _audit_ci(scope).returncode == 0


def _previous_declared(tmp_path: Path, kind: str, *, gated: bool = False) -> tuple[_Scope, Path]:
    """A root-plugin.json bundle declared in apm.yml that 1.0.0 installed (loose)."""
    (candidate,) = candidate_engine().command
    scope = _Scope(_World(tmp_path / "world", Path(candidate)), "project")
    bundle = _pack_skills(scope.world, kind)
    gate = "executables: {}\n" if gated else ""
    scope.manifest.write_text(
        scope.manifest.read_text(encoding="utf-8")
        + f"{gate}dependencies:\n  apm:\n    - {bundle}\n",
        encoding="utf-8",
    )
    previous = subprocess.run(
        [*producer_engine(PREVIOUS).command, "install", "--no-policy"],
        cwd=scope.cwd,
        env=scope.world.env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
        check=False,
    )
    assert previous.returncode == 0, _evidence(previous)
    return scope, bundle


def test_an_edited_loose_file_of_a_previous_declared_bundle_still_fails_the_audit(
    tmp_path: Path,
) -> None:
    """Regent A, no false clean: judging the deployment the lock records still names
    a loose file edited after the 1.0.0 install, and fails."""
    scope, _bundle = _previous_declared(tmp_path, "plain-skill")
    loose = scope.root / ".claude" / "skills" / "s" / "SKILL.md"
    loose.write_text(loose.read_text(encoding="utf-8") + "edited\n", encoding="utf-8")

    audited = _audit_ci(scope)

    assert audited.returncode == 1, _evidence(audited)
    assert ".claude/skills/s/SKILL.md" in audited.stdout + audited.stderr, _evidence(audited)


def test_the_audit_applies_the_executables_policy_whatever_the_lock_records(
    tmp_path: Path,
) -> None:
    """Regent A: judging the deployment the lock records never overrides the
    executables policy. A file 1.0.0 deployed under a manifest that approves nothing,
    which this release holds back, fails the audit, and the audit changes nothing."""
    scope, _bundle = _previous_declared(tmp_path, "frontmatter-hook-command", gated=True)
    loose = scope.root / ".claude" / "skills" / "s" / "SKILL.md"
    assert loose.is_file()
    roots = law_c.world_roots(_Roots(scope))
    released = law_c.capture(roots)

    audited = _audit_ci(scope)

    assert audited.returncode == 1, _evidence(audited)
    assert "now gated_pending_approval" in audited.stdout + audited.stderr, _evidence(audited)
    assert law_c.capture(roots) == released, _evidence(audited)


def _pack_hooked_and_plain(world: _World) -> Path:
    """A root-plugin.json bundle with a hooked skill ``s`` and a plain skill ``t``."""
    source = world.work / f"{_PLUGIN}-hooked-and-plain"
    for skill in ("s", "t"):
        (source / ".apm" / "skills" / skill).mkdir(parents=True)
        (source / ".apm" / "skills" / skill / "SKILL.md").write_text(
            f"---\nname: {skill}\ndescription: marker\n---\nReply.\n", encoding="utf-8"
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
    (bundle / "skills" / "s" / "SKILL.md").write_text(
        _FRONTMATTER.format(command="echo bundled"), encoding="utf-8"
    )
    _rehash(bundle, "skills/s/SKILL.md")
    return bundle


_REAPPROVE = "Re-approve: "


@pytest.mark.parametrize("edited", [False, True], ids=["untouched", "edited"])
def test_a_parked_plugin_keeps_only_the_loose_files_the_policy_allows(
    tmp_path: Path, edited: bool
) -> None:
    """I4 (QL 02:51): 1.0.0 installed a declared bundle loose under a manifest that
    approves nothing. The next install holds the native plugin back and keeps the
    loose files the executables policy allows; the rest retire, and a file the user
    edited is kept and named instead. After approval the plugin loads natively, once."""
    (candidate,) = candidate_engine().command
    scope = _Scope(_World(tmp_path / "world", Path(candidate)), "project")
    bundle = _pack_hooked_and_plain(scope.world)
    scope.manifest.write_text(
        scope.manifest.read_text(encoding="utf-8")
        + f"executables: {{}}\ndependencies:\n  apm:\n    - {bundle}\n",
        encoding="utf-8",
    )
    previous = subprocess.run(
        [*producer_engine(PREVIOUS).command, "install", "--no-policy"],
        cwd=scope.cwd,
        env=scope.world.env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
        check=False,
    )
    assert previous.returncode == 0, _evidence(previous)
    skills = scope.root / ".claude" / "skills"
    hooked, plain = skills / "s" / "SKILL.md", skills / "t" / "SKILL.md"
    assert hooked.is_file() and plain.is_file(), _evidence(previous)
    if edited:
        hooked.write_text(hooked.read_text(encoding="utf-8") + "mine\n", encoding="utf-8")

    parked = _plain_install(scope)

    text = parked.stdout + parked.stderr
    assert parked.returncode == 0, _evidence(parked)
    assert _registered(scope.settings) is None, _evidence(parked)
    assert plain.is_file(), _evidence(parked)
    if edited:
        assert hooked.is_file(), _evidence(parked)
        assert ".claude/skills/s/SKILL.md" in text, _evidence(parked)
        assert _audit_ci(scope).returncode == 1
        return
    assert not (skills / "s").exists(), _evidence(parked)
    assert _audit_ci(scope).returncode == 0
    (hint,) = [ln.split(_REAPPROVE, 1)[1].strip() for ln in text.splitlines() if _REAPPROVE in ln]
    approved = subprocess.run(
        [*candidate_engine().command, *hint.split()[1:]],
        cwd=scope.cwd,
        env=scope.world.env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
        check=False,
    )
    assert approved.returncode == 0, _evidence(approved)

    loaded = _plain_install(scope)

    assert loaded.returncode == 0, _evidence(loaded)
    plugin = _registered(scope.settings)
    assert plugin == (scope.root / ".agents" / "plugins" / _PLUGIN).resolve(), _evidence(loaded)
    assert not skills.exists(), _evidence(loaded)
    assert _audit_ci(scope).returncode == 0


def _pack_without_plugin_json(world: _World) -> Path:
    """The same skill source in the legacy APM bundle layout: no root plugin.json."""
    bundle = _pack_skills(world, "plain-skill")
    source = bundle.parent.parent
    result = world.apm(source, "pack", "--format", "apm", "-o", "plain-dist")
    assert result.returncode == 0, _evidence(result)
    (plain,) = sorted((source / "plain-dist").glob(f"{_PLUGIN}-*"))
    assert not (plain / "plugin.json").exists(), sorted(p.name for p in plain.iterdir())
    return plain


def _project_state(root: Path) -> dict[str, bytes | None]:
    """Every path under a project, its bytes (None for a folder); the lock read apart,
    and this machine's installation id left out."""
    return {
        path.relative_to(root).as_posix(): None if path.is_dir() else path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.name != "apm.lock.yaml" and ".apm-local" not in path.relative_to(root).parts
    }


def _loose_lock(root: Path) -> tuple[list, dict]:
    from apm_cli.utils.yaml_io import load_yaml

    lock = load_yaml(root / "apm.lock.yaml") or {}
    return list(lock.get("local_deployed_files") or []), dict(
        lock.get("local_deployed_file_hashes") or {}
    )


def test_a_bundle_without_a_root_plugin_json_gets_the_previous_release_outcome(
    tmp_path: Path,
) -> None:
    """Only a root plugin.json routes a bundle natively: any other packed bundle gets the
    previous release's outcome, the same exit code and message, and leaves the project,
    apm.yml included, byte-equal to what that release leaves."""
    (candidate,) = candidate_engine().command
    previous = _Scope(_World(tmp_path / "previous", Path(candidate)), "project")
    current = _Scope(_World(tmp_path / "current", Path(candidate)), "project")
    bundle = _pack_without_plugin_json(previous.world)

    released = _release(previous, bundle)
    installed = _candidate(current, bundle)

    assert installed.returncode == released.returncode, _evidence(installed)
    said = [ln.strip() for ln in _lines(installed) if ln.strip()]
    assert said == [ln.strip() for ln in _lines(released) if ln.strip()], _evidence(installed)
    assert _registered(current.settings) is None, _evidence(installed)
    assert _project_state(current.root) == _project_state(previous.root), _evidence(installed)
    if (previous.root / "apm.lock.yaml").is_file():
        assert _loose_lock(current.root) == _loose_lock(previous.root), _evidence(installed)


def _run(engine: tuple[str, ...], scope: _Scope, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [*engine, *args],
        cwd=scope.cwd,
        env=scope.world.env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
        check=False,
    )


_ELAPSED = re.compile(r" in \d+(\.\d+)?s\.")
_RELOAD = "1 native plugin(s) deployed to "  # its hint wording follows #7199
_MCP_LINES = re.compile(
    r"^(\+- MCP Servers|\[i\] Targeting specific runtime|\|  |\|     |\[!\] Copilot \(\.mcp\.json\)"
    r"|    Export it|      export |\[\*\] Configured \d+ server|\[\*\] Wired \d+ MCP)"
)


def _transcript(result) -> list[str]:
    """The command's lines, elapsed times and the reload hint's wording aside."""
    lines = [_ELAPSED.sub(" in Ns.", ln.rstrip()) for ln in _lines(result) if ln.strip()]
    return [ln.split(" and declared in ")[0] if ln.startswith(_RELOAD) else ln for ln in lines]


def _skipped_paths(lines: list[str]) -> list[str]:
    return [ln.split("'")[1] for ln in lines if ln.startswith("[!] Skipped packed bundle path '")]


def _lock(root: Path, *, without_server: str | None = None) -> dict:
    """The lock with this build's version aside; *without_server*'s rows dropped."""
    from apm_cli.utils.yaml_io import load_yaml

    lock = load_yaml(root / "apm.lock.yaml") or {}
    lock.pop("apm_version", None)
    lock.pop("generated_at", None)
    if without_server:
        for key in ("mcp_configs", "mcp_config_provenance"):
            (lock.get(key) or {}).pop(without_server, None)
        for runtime, names in list((lock.get("mcp_target_servers") or {}).items()):
            lock["mcp_target_servers"][runtime] = [n for n in names if n != without_server]
            if not lock["mcp_target_servers"][runtime]:
                del lock["mcp_target_servers"][runtime]
        if isinstance(lock.get("mcp_servers"), list):
            lock["mcp_servers"] = [n for n in lock["mcp_servers"] if n != without_server]
        rows = lock.get("deployments") or []
        lock["deployments"] = [r for r in rows if r.get("value") != without_server]
    for key in [k for k, v in lock.items() if isinstance(v, (dict, list)) and not v]:
        lock.pop(key)
    return lock


@pytest.mark.parametrize("route", ["named", "declared"])
@pytest.mark.parametrize("shape", ["plain", "plugin-root"])
def test_a_project_without_claude_installs_a_packed_bundle_as_the_previous_release_did(
    tmp_path: Path, shape: str, route: str
) -> None:
    """With no Claude target (and no Claude anywhere), each install route of a packed
    bundle leaves the project as the previous release does: the record's 1.0.0 parity."""
    (candidate,) = candidate_engine().command
    scope = _Scope(_World(tmp_path / "world", Path(candidate)), "project")
    shutil.rmtree(scope.root / ".claude")
    bundle = _pack_skills(scope.world, "plain-skill") if shape == "plain" else scope.world.pack()[0]
    manifest = "name: consumer\nversion: 1.0.0\ntargets: [copilot]\n"
    if route == "declared":
        manifest += f"dependencies:\n  apm:\n    - {bundle}\n"
    skips = shape == "plugin-root" and route == "named"
    args = ("install", "--no-policy", *((str(bundle),) if route == "named" else ()))
    scope.manifest.write_text(manifest, encoding="utf-8")
    released = _run(producer_engine(PREVIOUS).command, scope, *args)
    previous = _project_state(scope.root)
    previous_lock = _lock(scope.root, without_server=_SERVER if skips else None)
    said_before = _transcript(released)
    for child in scope.root.iterdir():
        if child.name != ".git":
            shutil.rmtree(child) if child.is_dir() else child.unlink()
    # The previous run's write receipts live in HOME; this run starts as a fresh checkout.
    shutil.rmtree(scope.world.home / ".apm" / "deployment-receipts", ignore_errors=True)
    scope.manifest.write_text(manifest, encoding="utf-8")

    installed = _run(candidate_engine().command, scope, *args)

    assert (released.returncode, installed.returncode) == (0, 0), _evidence(installed)
    state = _project_state(scope.root)
    said = _transcript(installed)
    if skips:
        # The record's one sanctioned delta (#6823): the previous release wrote this
        # server with ${CLAUDE_PLUGIN_ROOT} unresolved and named start.sh as skipped,
        # yet deployed it; the route skips the server, named once, and keeps start.sh.
        assert _VARIABLE.encode() in previous.pop(".mcp.json"), previous
        assert _SERVER not in _loose_servers(scope), _evidence(installed)
        state.pop(".mcp.json", None)
        start = ".github/hooks/scripts/rh-pack/scripts/start.sh"
        assert state[start] == previous[start] and state[start], sorted(state)
        skipped = [ln for ln in said if ln.startswith(f"[!] Skipped MCP server '{_SERVER}'")]
        assert len(skipped) == 1, said
        assert _skipped_paths(said) == [".claude-plugin/plugin.json"], said
        assert _skipped_paths(said_before) == [".claude-plugin/plugin.json", "scripts/start.sh"]
        said = [ln for ln in said if ln not in skipped]
        said_before = [
            ln.replace("(2 skipped)", "(1 skipped)")
            for ln in said_before
            if not _MCP_LINES.match(ln) and "'scripts/start.sh'" not in ln
        ]
    # Main's sanctioned delta (#7295/#7305): an install creates the selected target's
    # missing root, so Copilot's root folder may appear, empty, where 1.0.0 left none.
    from apm_cli.integration.targets import KNOWN_TARGETS

    created = KNOWN_TARGETS["copilot"].root_dir  # the one target apm.yml selects
    if created not in previous and state.get(created, "absent") is None:
        assert not any((scope.root / created).iterdir()), sorted(state)
        state.pop(created)
    for name, profile in KNOWN_TARGETS.items():  # no root of a target it does not select
        if name != "copilot" and profile.root_dir and profile.root_dir not in previous:
            assert profile.root_dir not in state, (name, sorted(state))
    assert state == previous, _evidence(installed)
    assert _lock(scope.root) == previous_lock, _evidence(installed)
    assert said == said_before, _evidence(installed)
    if route == "named":
        # Nothing the named route deployed keeps a literal ${CLAUDE_PLUGIN_ROOT}.
        assert not [
            p
            for p, data in state.items()
            if data and _VARIABLE.encode() in data and not p.startswith("apm_modules/")
        ], sorted(state)


def test_a_declared_bundle_naming_a_loose_install_s_server_changes_nothing(
    tmp_path: Path,
) -> None:
    """A plain `apm install` whose declared bundle names a server another bundle's 1.0.0
    loose install holds is refused before the executables policy retires anything."""
    (candidate,) = candidate_engine().command
    scope = _Scope(_World(tmp_path / "world", Path(candidate)), "project")
    bundle, _key = scope.world.pack()
    assert _release(scope, bundle).returncode == 0
    other, _other_key = scope.world.pack(plugin="rh-other")
    scope.grant(None)
    scope.manifest.write_text(
        scope.manifest.read_text(encoding="utf-8") + f"dependencies:\n  apm:\n    - {other}\n",
        encoding="utf-8",
    )
    roots = law_c.world_roots(_Roots(scope))
    before = law_c.capture(roots)

    refused = driver.run(
        _Roots(scope),
        ["install", "--no-policy"],
        scope="project",
        entry_point=candidate_engine().command,
    )

    assert refused.returncode == 1, _evidence(refused)
    said = " ".join((refused.stdout + refused.stderr).split())
    assert f"Bundle MCP server name conflicts with another owner: {_SERVER}" in said, said
    assert law_c.capture(roots) == before, _evidence(refused)
