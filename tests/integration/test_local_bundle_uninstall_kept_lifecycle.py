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
    world: MarketplacePackWorld, tmp_path: Path, *, skill: bool, mcp: bool
) -> tuple[Path, str]:
    """Pack a bundle with hooks, plus a skill and an MCP server when asked."""
    root = world.isolated.work_root / "keptpkg"
    write(
        root / "apm.yml",
        "name: keptpkg\nversion: 1.0.0\ndescription: k\nlicense: MIT\ntargets: [claude]\n"
        "dependencies:\n  apm: []\n",
    )
    hook = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "./scripts/x.sh"}]}]}}
    write(root / ".apm" / "hooks" / "hooks.json", json.dumps(hook))
    write(root / ".apm" / "hooks" / "scripts" / "x.sh", "#!/bin/sh\necho kept\n").chmod(0o755)
    if skill:
        write(root / ".apm" / "skills" / "ks" / "SKILL.md", skill_md("ks"))
    if mcp:
        server = {"type": "stdio", "command": "npx", "args": ["y"]}
        write(root / ".mcp.json", json.dumps({"mcpServers": {_SERVER: server}}))
    (root / ".claude").mkdir()
    world.apm(root, "install", "--no-policy")
    world.apm(root, "pack", "-o", str(tmp_path / "out"))
    bundle = tmp_path / "out" / "keptpkg-1.0.0"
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


@pytest.mark.parametrize("gate", ["gate-on", "gate-off"])
@pytest.mark.parametrize("scope", ["project", "user"])
def test_an_aliased_bundle_with_only_an_mcp_server_left_names_it(
    tmp_path: Path, apm_binary_path: Path, scope: str, gate: str
) -> None:
    """Installed under another name (--as), the bundle's MCP server is owned by its
    package id, not its installed name, and no other file stays: the line still names
    the server, once, and the server's MCP config is untouched. With the executables
    gate off the install records no approval key, and the owner is still known."""
    world, bundle, root, apm_dir, flag = _world(
        tmp_path, apm_binary_path, scope, extras=False, mcp=True, gate=gate == "gate-on"
    )
    _run(world, scope, root, "install", *flag, str(bundle), "--as", "kept-alias")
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
    assert _STAYS.findall(text) == [f"MCP server(s) {_SERVER}"], text
    after = tree_bytes(root)
    assert all(after.get(p) == before[p] for p in mcp_files), mcp_files
    assert load_yaml(apm_dir / "apm.lock.yaml")["mcp_config_provenance"] == {
        _SERVER: "bundle:keptpkg"
    }
