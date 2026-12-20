"""APMLifecycle: a bundle install's dry run names every file the install writes (#7272).

PROMISE: P-LAW-outcome.status_matches_state -- ``apm install --dry-run`` of a
local bundle lists exactly the paths the install then writes, the MCP and LSP
configuration its servers are written to included, and the count it prints is
the number of paths it lists (source: tests/fixtures/lifecycle_bug_ledger
property_catalog; src/apm_cli/install/local_bundle_handler.py _list_dry_run).
CELL: OP=install --dry-run,install SRC=local-bundle PRIM=skills,hooks,mcp SCOPE=user
TGT=every target that writes MCP configuration at user scope (from KNOWN_TARGETS).
OWNER: install/bundle_admission.py ``service_config_files`` (the planned server configs).
"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

import pytest

from apm_cli.bundle.local_bundle import detect_local_bundle
from apm_cli.security.executables import local_bundle_approval_key
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._marketplace_pack_kit import MarketplacePackWorld, evidence, write
from tests.integration.test_copilot_home_bundle_hooks_lifecycle import (
    _apm,
    _changed,
    _rel,
    _state,
    _under,
)
from tests.integration.test_local_bundle_hooks_lifecycle import _allow, _hooked_package

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-outcome.status_matches_state"),
]

_SERVER = {
    "name": "plan-mcp",
    "registry": False,
    "transport": "stdio",
    "command": "node",
    "args": ["--version"],
}


def _world(
    tmp_path: Path, apm_binary_path: Path, target: str, *, mcp: bool = True, args: tuple = ()
):
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    producer = _hooked_package(world.isolated.work_root / "hookpkg", "hookpkg", "Bash", "hs")
    manifest = load_yaml(producer / "apm.yml")
    manifest["targets"] = ["claude", "copilot", "codex", "hermes", "opencode", "pi"]
    if mcp:
        manifest["dependencies"]["mcp"] = [{**_SERVER, **({"args": list(args)} if args else {})}]
    dump_yaml(manifest, producer / "apm.yml")
    # The author builds the bundle under another HOME: its own MCP setup is not the user's.
    user_env = dict(world.env)
    producer_home = tmp_path / "author-home"
    producer_home.mkdir()
    world.env = {**user_env, "HOME": str(producer_home), "USERPROFILE": str(producer_home)}
    world.apm(producer, "install", "--no-policy")
    world.apm(producer, "pack", "-o", str(tmp_path / "out"))
    world.env = user_env
    bundle = tmp_path / "out" / "hookpkg-1.0.0"
    info = detect_local_bundle(bundle)
    key = local_bundle_approval_key(
        info.package_id, str(info.plugin_json.get("version") or ""), info.source_dir, info.lockfile
    )
    home = world.isolated.home
    from apm_cli.integration.targets import KNOWN_TARGETS

    profile = KNOWN_TARGETS[target]
    (home / (profile.user_root_dir or profile.root_dir)).mkdir(parents=True, exist_ok=True)
    write(home / ".apm" / "apm.yml", f"name: user\nversion: 0.1.0\ntargets: [{target}]\n")
    _allow(home / ".apm", key)
    manifest = load_yaml(home / ".apm" / "apm.yml")
    manifest["executables"]["allow"][key]["mcp"] = True
    dump_yaml(manifest, home / ".apm" / "apm.yml")
    return world, bundle


def _plan(stdout: str) -> tuple[int, list[str]]:
    """The counts the dry run prints, summed, and every path listed under them."""
    count, listed, open_group = 0, [], False
    for line in stdout.splitlines():
        found = re.search(r"Would (?:deploy|write) (\d+) (?:config )?file", line)
        if found:
            count, open_group = count + int(found.group(1)), True
            continue
        text = line.strip()
        if open_group and text and not text.startswith("["):
            listed.append(text)
        elif text.startswith("["):
            open_group = False
    return count, listed


def _bytes(world: MarketplacePackWorld) -> dict[str, str]:
    """Every entry under the world root, staging included, but the shared download cache."""
    isolated = world.isolated
    download_cache = isolated.cache_root  # APM_CACHE_DIR, the one path a dry run may fill
    state: dict[str, str] = {}
    for path in sorted(isolated.root.rglob("*")):
        if path == download_cache or download_cache in path.parents:
            continue
        rel = path.relative_to(isolated.root).as_posix()
        if path.is_symlink():
            state[rel] = "link:" + os.readlink(path)
        elif path.is_dir():
            state[rel] = "dir"
        else:
            state[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return state


def _plan_and_write(world: MarketplacePackWorld, bundle: Path) -> tuple:
    """(dry run, planned count, listed paths, written paths): the dry run changes no byte."""
    home = world.isolated.home
    keep = (
        f"{_rel(world, home)}/.apm/",
        f"{_rel(world, home)}/.apm-local/",
        f"{_rel(world, home)}/.cache/",
        f"{_rel(world, world.isolated.config_root)}/",
    )
    untouched = _bytes(world)
    before = _state(world)
    planned = _apm(world, "install", "-g", str(bundle), "--dry-run", expect=0)
    after_dry_run = _bytes(world)
    # Every apm command takes the empty deployment-root mutex and stamps its daily
    # update check; main's dry run writes the same two files (named, nothing else).
    every_command = {
        "home/.apm-local": "dir",
        "home/.apm-local/.apm-lifecycle.lock": hashlib.sha256(b"").hexdigest(),
        "home/.cache": "dir",
        "home/.cache/apm": "dir",
        "home/.cache/apm/last_version_check": hashlib.sha256(b"").hexdigest(),
    }
    changed = sorted(
        path
        for path in _changed(untouched, after_dry_run)
        if not (path not in untouched and after_dry_run.get(path) == every_command.get(path))
    )
    assert changed == [], f"{changed}\n{evidence(planned)}"
    installed = _apm(world, "install", "-g", str(bundle), expect=0)
    root = world.isolated.root
    written = {
        (root / c).relative_to(home).as_posix()
        for c in _changed(before, _state(world))
        if not _under(c, keep) and (root / c).is_file()
    }
    count, listed = _plan(planned.stdout)
    return planned, count, listed, written, installed


def _skips(result) -> list[str]:
    return [
        line.strip()
        for line in (result.stdout + result.stderr).splitlines()
        if line.strip().startswith("[!] Skipping MCP server")
    ]


def _user_mcp_targets() -> list[str]:
    """Every target with a user-scope MCP client config, from the target registry."""
    from apm_cli.factory import ClientFactory
    from apm_cli.integration.targets import KNOWN_TARGETS

    names = []
    for name, profile in KNOWN_TARGETS.items():
        if not profile.user_supported or profile.user_root_resolver is not None:
            continue
        try:
            ClientFactory.create_client(name, project_root=Path.home(), user_scope=True)
        except ValueError:
            continue
        names.append(name)
    return sorted(names)


@pytest.mark.parametrize("target", _user_mcp_targets())
def test_a_bundle_dry_run_lists_the_mcp_configuration_the_install_writes(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    world, bundle = _world(tmp_path, apm_binary_path, target)

    planned, count, listed, written, _installed = _plan_and_write(world, bundle)

    assert planned.returncode == 0
    assert count == len(listed), evidence(planned)
    assert set(listed) == written, evidence(planned)
    assert [p for p in listed if p.endswith((".json", ".yaml")) and "skills" not in p]


def _placeholder_targets() -> list:
    # These two refuse the server at write time until the local-bundle route skips it (#6823).
    pending = {"antigravity", "codex"}
    return [
        pytest.param(name, marks=pytest.mark.xfail(strict=True, reason="refused at write time"))
        if name in pending
        else name
        for name in _user_mcp_targets()
    ]


@pytest.mark.parametrize("target", _placeholder_targets())
def test_a_bundle_dry_run_skips_the_servers_the_install_skips(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """A server whose launcher keeps the plugin-root variable is planned as it is written."""
    world, bundle = _world(
        tmp_path, apm_binary_path, target, args=("${CLAUDE_PLUGIN_ROOT}/skills/hs/server.js",)
    )

    planned, count, listed, written, installed = _plan_and_write(world, bundle)

    assert planned.returncode == 0
    assert count == len(listed), evidence(planned)
    assert set(listed) == written, f"{evidence(planned)}\n{evidence(installed)}"
    assert _skips(planned) == _skips(installed), f"{evidence(planned)}\n{evidence(installed)}"


def test_a_bundle_without_servers_plans_what_it_writes_as_before(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: a bundle that declares no server lists the same paths as on main."""
    world, bundle = _world(tmp_path, apm_binary_path, "claude", mcp=False)

    planned, _count, listed, written, _installed = _plan_and_write(world, bundle)

    assert planned.returncode == 0
    assert set(listed) == written, evidence(planned)
    assert not [p for p in listed if p.endswith(".claude.json")]
