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
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
]

_SERVER = "kept-server"
# On whitespace-collapsed output: what stays, named once.
_STAYS = re.compile(r"\[i\] ([^\[]*?) from local bundles stay installed: ")


def _bundle(world: MarketplacePackWorld, tmp_path: Path, *, extras: bool) -> tuple[Path, str]:
    """Pack a bundle with hooks; *extras* adds an MCP server and a skill."""
    root = world.isolated.work_root / "keptpkg"
    write(
        root / "apm.yml",
        "name: keptpkg\nversion: 1.0.0\ndescription: k\nlicense: MIT\ntargets: [claude]\n"
        "dependencies:\n  apm: []\n",
    )
    hook = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "./scripts/x.sh"}]}]}}
    write(root / ".apm" / "hooks" / "hooks.json", json.dumps(hook))
    write(root / ".apm" / "hooks" / "scripts" / "x.sh", "#!/bin/sh\necho kept\n").chmod(0o755)
    if extras:
        write(root / ".apm" / "skills" / "ks" / "SKILL.md", skill_md("ks"))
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


def _world(tmp_path: Path, apm_binary_path: Path, scope: str, *, extras: bool):
    """The world, the bundle, the scope's root, its apm dir and the scope flag."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle, key = _bundle(world, tmp_path, extras=extras)
    if scope == "user":
        apm_dir = world.isolated.home / ".apm"
        write(apm_dir / "apm.yml", "name: user\nversion: 0.1.0\ntargets: [claude]\n")
        _allow(apm_dir / "apm.yml", key)
        return world, bundle, world.isolated.home, apm_dir, ["-g"]
    project = world.consumer("kept-consumer", targets=("claude",))
    _allow(project / "apm.yml", key)
    return world, bundle, project, project, []


def _run(world: MarketplacePackWorld, scope: str, root: Path, *args: str):
    cwd = world.isolated.work_root if scope == "user" else root
    return world.apm(cwd, *args)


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
    lock_after = load_yaml(apm_dir / "apm.lock.yaml")
    kept = len(lock_after.get("local_deployed_files") or [])
    assert kept >= 1, lock_after
    assert _STAYS.findall(text) == [f"MCP server(s) {_SERVER} and {kept} other file(s)"], text
    # Nothing else changes: the server and the other files stay as they were.
    assert lock_after["mcp_config_provenance"] == lock_before["mcp_config_provenance"]
    after = tree_bytes(root)
    mcp_files = [p for p in before if p.endswith((".mcp.json", ".claude.json"))]
    assert mcp_files, sorted(before)
    assert all(after.get(p) == before[p] for p in mcp_files), mcp_files
    skills = [p for p in before if p.endswith("skills/ks/SKILL.md")]
    assert skills and all(after.get(p) == before[p] for p in skills), skills


@pytest.mark.parametrize("scope", ["project", "user"])
def test_uninstalling_a_hooks_only_bundle_says_nothing_stays(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    world, bundle, root, _apm_dir, flag = _world(tmp_path, apm_binary_path, scope, extras=False)
    _run(world, scope, root, "install", *flag, str(bundle))

    removed = _run(world, scope, root, "uninstall", *flag, str(bundle))

    text = output(removed)
    assert removed.returncode == 0, text
    assert "Removed hooks from local bundle 'keptpkg'" in text, text
    assert _STAYS.findall(text) == [], text
