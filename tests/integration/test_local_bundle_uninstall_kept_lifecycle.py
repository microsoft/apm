"""'apm uninstall <bundle>' says what it left installed (#7391).

Uninstalling a local bundle removes its hooks only (#3700). Its MCP servers and its
other files stay installed (#7390 plans their removal), and the command says so in
one line: the MCP servers by name and how many other files. Nothing else about the
command changes: the files on disk, the lockfile and the exit code are as before.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from apm_cli.bundle.local_bundle import detect_local_bundle
from apm_cli.security.executables import local_bundle_approval_key
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._marketplace_pack_kit import (
    MarketplacePackWorld,
    output,
    skill_md,
    tree_bytes,
    write,
)
from tests.lifecycle.known import KnownFailure

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-outcome.status_matches_state", "P-INV-I7"),
]

_SERVER = "kept-server"
# The bundle's one skill: the other file its uninstall leaves installed.
_KEPT_FILES = 1
# With approvals off nothing on disk links an installed name to its package id.
_CROSSING_GATE_OFF = KnownFailure(
    "#7495",
    "with approvals off, two crossing bundle aliases can name each other's server",
    r"MCP server\(s\) kept-server, other MCP server\(s\)",
)
# What a hook retirement rewrites besides the hook files themselves.
_HOOK_BOOKKEEPING = (
    "settings.json",
    "apm-hooks.json",
    "apm.lock.yaml",
    ".local-bundle-pending.json",
)
# On whitespace-collapsed output: what stays, named once.
_STAYS = re.compile(r"\[i\] ([^\[]*?) from local bundles stay installed: ")


def _bundle(
    world: MarketplacePackWorld,
    tmp_path: Path,
    *,
    skill: bool,
    mcp: bool,
    name: str = "keptpkg",
    server: str = _SERVER,
    hooks: bool = True,
) -> tuple[Path, str]:
    """Pack bundle *name* with hooks (unless *hooks* is false), plus a skill and MCP
    server *server* when asked."""
    root = world.isolated.work_root / name
    write(
        root / "apm.yml",
        f"name: {name}\nversion: 1.0.0\ndescription: k\nlicense: MIT\ntargets: [claude]\n"
        "dependencies:\n  apm: []\n",
    )
    if hooks:
        hook = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "./scripts/x.sh"}]}]}}
        write(root / ".apm" / "hooks" / "hooks.json", json.dumps(hook))
        write(root / ".apm" / "hooks" / "scripts" / "x.sh", "#!/bin/sh\necho kept\n").chmod(0o755)
    if skill:
        write(root / ".apm" / "skills" / "ks" / "SKILL.md", skill_md("ks"))
    if mcp:
        config = {"type": "stdio", "command": "npx", "args": ["y"]}
        write(root / ".mcp.json", json.dumps({"mcpServers": {server: config}}))
    (root / ".claude").mkdir()
    world.apm(root, "install", "--no-policy")
    world.apm(root, "pack", "-o", str(tmp_path / "out"))
    bundle = tmp_path / "out" / f"{name}-1.0.0"
    info = detect_local_bundle(bundle)
    key = local_bundle_approval_key(
        info.package_id, str(info.plugin_json.get("version") or ""), info.source_dir, info.lockfile
    )
    return bundle, key


def _allow(manifest_path: Path, key: str) -> None:
    manifest = load_yaml(manifest_path)
    manifest["executables"] = {"allow": {key: {"hooks": True, "mcp": True}}}
    dump_yaml(manifest, manifest_path)


def _world(
    tmp_path: Path,
    apm_binary_path: Path,
    scope: str,
    *,
    extras: bool,
    mcp: bool = False,
    gate: bool = True,
):
    """The world, the bundle, the scope's root, its apm dir and the scope flag.

    *gate* opts the scope into the executables gate with an exact grant; without it
    no layer opts in, so the gate is off and the install records no approval key.
    """
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle, key = _bundle(world, tmp_path, skill=extras, mcp=extras or mcp)
    if scope == "user":
        apm_dir = world.isolated.home / ".apm"
        write(apm_dir / "apm.yml", "name: user\nversion: 0.1.0\ntargets: [claude]\n")
        if gate:
            _allow(apm_dir / "apm.yml", key)
        return world, bundle, world.isolated.home, apm_dir, ["-g"]
    project = world.consumer("kept-consumer", targets=("claude",))
    if gate:
        _allow(project / "apm.yml", key)
    return world, bundle, project, project, []


def _run(world: MarketplacePackWorld, scope: str, root: Path, *args: str):
    cwd = world.isolated.work_root if scope == "user" else root
    return world.apm(cwd, *args)


def _without_hooks(lock: dict) -> dict:
    """*lock* without its hook claims and ledger records, its write time and its format
    version (the writer picks the version for the content that remains)."""
    kept = {k: v for k, v in lock.items() if k not in ("generated_at", "lockfile_version")}
    kept["local_deployed_files"] = [
        p for p in lock.get("local_deployed_files") or [] if not _hook_owned(p)
    ]
    kept["local_deployed_file_hashes"] = {
        p: h
        for p, h in (lock.get("local_deployed_file_hashes") or {}).items()
        if not _hook_owned(p)
    }
    kept["deployments"] = [
        record
        for record in lock.get("deployments") or []
        if not any(isinstance(v, str) and _hook_owned(v) for v in record.values())
    ]
    return kept


def _hook_owned(path: str) -> bool:
    """A hook file, a hook config, its receipt or the hook bookkeeping APM keeps."""
    return (
        "/hooks/" in path
        or path.endswith(_HOOK_BOOKKEEPING)
        or "/deployment-receipts/config-files/" in path
    )


def _changes(before: dict[str, bytes], after: dict[str, bytes]) -> tuple[set, set, set]:
    removed = set(before) - set(after)
    added = set(after) - set(before)
    modified = {p for p in set(before) & set(after) if before[p] != after[p]}
    return removed, added, modified


@pytest.mark.parametrize("scope", ["project", "user"])
def test_uninstalling_a_bundle_names_the_mcp_servers_and_files_that_stay(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    world, bundle, root, apm_dir, flag = _world(tmp_path, apm_binary_path, scope, extras=True)
    _run(world, scope, root, "install", *flag, str(bundle))
    lock_before = load_yaml(apm_dir / "apm.lock.yaml")
    assert lock_before["mcp_config_provenance"] == {_SERVER: "bundle:keptpkg"}, lock_before
    before = tree_bytes(root)

    removed = _run(world, scope, root, "uninstall", *flag, str(bundle))

    text = output(removed)
    assert removed.returncode == 0, text
    assert removed.stdout.isascii() and removed.stderr.isascii(), text
    assert "Removed hooks from local bundle 'keptpkg'" in text, text
    expected = f"MCP server(s) {_SERVER} and {_KEPT_FILES} other file(s)"
    assert _STAYS.findall(text) == [expected], text
    # Nothing else changes: only the hooks and their bookkeeping leave or change.
    after = tree_bytes(root)
    gone, added, modified = _changes(before, after)
    assert gone and all(_hook_owned(p) for p in gone), sorted(gone)
    # A user-scope write keeps its rollback copy of the manifest and lockfile.
    assert all(p.startswith(".apm/previous/") for p in added), sorted(added)
    assert all(_hook_owned(p) for p in modified), sorted(modified)
    assert _without_hooks(load_yaml(apm_dir / "apm.lock.yaml")) == _without_hooks(lock_before)
    skills = [p for p in before if p.endswith("skills/ks/SKILL.md")]
    assert len(skills) == _KEPT_FILES and all(after.get(p) == before[p] for p in skills), skills


@pytest.mark.parametrize("scope", ["project", "user"])
def test_uninstalling_a_hooks_only_bundle_says_nothing_stays(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    world, bundle, root, apm_dir, flag = _world(tmp_path, apm_binary_path, scope, extras=False)
    _run(world, scope, root, "install", *flag, str(bundle))
    lock_before = load_yaml(apm_dir / "apm.lock.yaml")
    before = tree_bytes(root)

    removed = _run(world, scope, root, "uninstall", *flag, str(bundle))

    text = output(removed)
    assert removed.returncode == 0, text
    assert removed.stdout.isascii() and removed.stderr.isascii(), text
    assert "Removed hooks from local bundle 'keptpkg'" in text, text
    assert _STAYS.findall(text) == [], text
    gone, added, modified = _changes(before, tree_bytes(root))
    assert gone and all(_hook_owned(p) for p in gone), sorted(gone)
    # A user-scope write keeps its rollback copy of the manifest and lockfile.
    assert all(p.startswith(".apm/previous/") for p in added), sorted(added)
    assert all(_hook_owned(p) for p in modified), sorted(modified)
    assert _without_hooks(load_yaml(apm_dir / "apm.lock.yaml")) == _without_hooks(lock_before)


@pytest.mark.parametrize("gate", ["gate-on", "gate-off", "gate-off-legacy-record"])
@pytest.mark.parametrize("scope", ["project", "user"])
def test_an_aliased_bundle_with_only_an_mcp_server_left_names_it(
    tmp_path: Path, apm_binary_path: Path, scope: str, gate: str
) -> None:
    """Installed under another name (--as), the bundle's MCP server is owned by its
    package id, not its installed name, and no other file stays: the line still names
    the server, once, and the server's MCP config is untouched. With the executables
    gate off the install records no approval key, so nothing links the installed name
    to the package id: the line still says MCP servers stay, without naming one as the
    bundle's. A record APM 1.0.0 wrote for that install (no entry at all, the same as
    today's) says the same."""
    world, bundle, root, apm_dir, flag = _world(
        tmp_path, apm_binary_path, scope, extras=False, mcp=True, gate=gate == "gate-on"
    )
    _run(world, scope, root, "install", *flag, str(bundle), "--as", "kept-alias")
    if gate == "gate-off-legacy-record":
        # APM 1.0.0 recorded nothing for a bundle installed with the gate off; nor does this.
        record = apm_dir / "apm_modules" / ".local-bundle-pending.json"
        recorded = json.loads(record.read_text(encoding="utf-8")) if record.exists() else {}
        assert "kept-alias" not in recorded.get("bundles", {}), recorded
    lock_before = load_yaml(apm_dir / "apm.lock.yaml")
    assert lock_before["mcp_config_provenance"] == {_SERVER: "bundle:keptpkg"}, lock_before
    before = tree_bytes(root)
    mcp_files = [p for p in before if p.endswith((".mcp.json", ".claude.json"))]
    assert mcp_files, sorted(before)

    # Gate off: no content identity is recorded, so the bundle is named as installed.
    target = str(bundle) if gate == "gate-on" else "kept-alias"
    removed = _run(world, scope, root, "uninstall", *flag, target)

    text = output(removed)
    assert removed.returncode == 0, text
    assert removed.stdout.isascii() and removed.stderr.isascii(), text
    assert "Removed hooks from local bundle 'kept-alias'" in text, text
    expected = f"MCP server(s) {_SERVER}" if gate == "gate-on" else "MCP server(s)"
    assert _STAYS.findall(text) == [expected], text
    after = tree_bytes(root)
    assert all(after.get(p) == before[p] for p in mcp_files), mcp_files
    assert load_yaml(apm_dir / "apm.lock.yaml")["mcp_config_provenance"] == {
        _SERVER: "bundle:keptpkg"
    }


@pytest.mark.parametrize(
    "gate", ["gate-on", pytest.param("gate-off", marks=_CROSSING_GATE_OFF.mark())]
)
@pytest.mark.parametrize("scope", ["project", "user"])
def test_an_alias_equal_to_another_bundles_package_id_names_only_its_own_servers(
    tmp_path: Path, apm_binary_path: Path, scope: str, gate: str
) -> None:
    """Bundle otherpkg installed as 'keptpkg', bundle keptpkg installed as 'kept-c':
    uninstalling 'keptpkg' names only otherpkg's server, never keptpkg's. With the gate
    off no approval key links an installed name to its package id (known, tracked)."""
    world, kept, root, apm_dir, flag = _world(
        tmp_path, apm_binary_path, scope, extras=False, mcp=True, gate=gate == "gate-on"
    )
    other, other_key = _bundle(
        world, tmp_path, skill=False, mcp=True, name="otherpkg", server="other-server"
    )
    if gate == "gate-on":
        manifest = load_yaml(apm_dir / "apm.yml")
        manifest["executables"]["allow"][other_key] = {"hooks": True, "mcp": True}
        dump_yaml(manifest, apm_dir / "apm.yml")
    _run(world, scope, root, "install", *flag, str(kept), "--as", "kept-c")
    _run(world, scope, root, "install", *flag, str(other), "--as", "keptpkg")
    provenance = {_SERVER: "bundle:keptpkg", "other-server": "bundle:otherpkg"}
    assert load_yaml(apm_dir / "apm.lock.yaml")["mcp_config_provenance"] == provenance

    removed = _run(world, scope, root, "uninstall", *flag, "keptpkg")

    text = output(removed)
    assert removed.returncode == 0, text
    assert removed.stdout.isascii() and removed.stderr.isascii(), text
    assert "Removed hooks from local bundle 'keptpkg'" in text, text
    assert "Removed hooks from local bundle 'kept-c'" not in text, text
    # kept-c's files still count among what stays; its server is never named.
    (stays,) = _STAYS.findall(text)
    assert re.fullmatch(r"MCP server\(s\) other-server and \d+ other file\(s\)", stays), text
    assert load_yaml(apm_dir / "apm.lock.yaml")["mcp_config_provenance"] == provenance


def _gate_off(manifest_path: Path) -> None:
    """No layer opts into the executables gate any more: later installs record no key."""
    manifest = load_yaml(manifest_path)
    manifest.pop("executables", None)
    dump_yaml(manifest, manifest_path)


@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_keyless_alias_is_not_hidden_by_a_keyed_bundle_installed_under_its_package_id(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """otherpkg installed as 'keptpkg' with its approval key recorded, then keptpkg
    installed as 'kept-c' with the gate off: uninstalling 'kept-c' still says its MCP
    server stays. The keyed bundle owns otherpkg, not the name 'keptpkg'."""
    world, kept, root, apm_dir, flag = _world(
        tmp_path, apm_binary_path, scope, extras=False, mcp=True, gate=False
    )
    other, other_key = _bundle(
        world, tmp_path, skill=False, mcp=True, name="otherpkg", server="other-server"
    )
    _allow(apm_dir / "apm.yml", other_key)
    _run(world, scope, root, "install", *flag, str(other), "--as", "keptpkg")
    _gate_off(apm_dir / "apm.yml")
    _run(world, scope, root, "install", *flag, str(kept), "--as", "kept-c")

    removed = _run(world, scope, root, "uninstall", *flag, "kept-c")

    text = output(removed)
    assert removed.returncode == 0, text
    assert removed.stdout.isascii() and removed.stderr.isascii(), text
    assert "Removed hooks from local bundle 'kept-c'" in text, text
    (stays,) = _STAYS.findall(text)
    assert re.fullmatch(r"MCP server\(s\) and \d+ other file\(s\)", stays), text


@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_hooks_only_bundle_beside_an_mcp_only_bundle_names_no_server(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """With the gate off, an MCP-only bundle installed as 'm-alias' leaves no trace of
    that name: uninstalling the hooks-only bundle beside it names no server as its own."""
    world, kept, root, _apm_dir, flag = _world(
        tmp_path, apm_binary_path, scope, extras=False, mcp=False, gate=False
    )
    only_mcp, _key = _bundle(
        world, tmp_path, skill=False, mcp=True, name="mcponly", server="m-server", hooks=False
    )
    _run(world, scope, root, "install", *flag, str(kept))
    _run(world, scope, root, "install", *flag, str(only_mcp), "--as", "m-alias")

    removed = _run(world, scope, root, "uninstall", *flag, "keptpkg")

    text = output(removed)
    assert removed.returncode == 0, text
    assert removed.stdout.isascii() and removed.stderr.isascii(), text
    assert "Removed hooks from local bundle 'keptpkg'" in text, text
    assert "m-server" not in text, text
    assert _STAYS.findall(text) == ["MCP server(s)"], text


@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_server_an_earlier_uninstall_left_is_never_named_as_another_bundles(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """keptpkg is uninstalled first and its MCP server stays; uninstalling a hooks-only
    bundle later never names that server as its own."""
    world, kept, root, _apm_dir, flag = _world(
        tmp_path, apm_binary_path, scope, extras=False, mcp=True, gate=False
    )
    hooks_only, _key = _bundle(world, tmp_path, skill=False, mcp=False, name="hookspkg")
    _run(world, scope, root, "install", *flag, str(kept))
    first = _run(world, scope, root, "uninstall", *flag, "keptpkg")
    assert _STAYS.findall(output(first)) == [f"MCP server(s) {_SERVER}"], output(first)
    _run(world, scope, root, "install", *flag, str(hooks_only))

    removed = _run(world, scope, root, "uninstall", *flag, "hookspkg")

    text = output(removed)
    assert removed.returncode == 0, text
    assert "Removed hooks from local bundle 'hookspkg'" in text, text
    assert _SERVER not in text, text
    assert _STAYS.findall(text) == ["MCP server(s)"], text
