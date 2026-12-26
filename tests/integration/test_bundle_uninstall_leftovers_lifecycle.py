"""``apm uninstall <bundle>`` names the MCP servers a local bundle leaves installed (#7391).

PROMISE: P-LAW-outcome.status_matches_state -- uninstall removes a local bundle's hooks
only, so its last line names the MCP servers of that bundle that stay. The lockfile records
one owner for the files of every local bundle, so the file count claims no bundle's files.

CELL. OP=uninstall SRC=local packed bundle with a hook, an MCP server and a skill x SCOPE in
{project, user}; next to a second bundle; without a skill; installed under another name.
Control: a hooks-only bundle leaves nothing, and nothing is said.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from tests.integration._marketplace_pack_kit import MarketplacePackWorld, tree_bytes, write
from tests.integration.test_local_bundle_hooks_lifecycle import (
    _allow,
    _hook_entries,
    _named_bundle,
    _source_apm,
)
from tests.utils.apm_lifecycle_runner import CommandResult

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-outcome.status_matches_state"),
]

_HOOKS_ONLY = (
    "'apm uninstall' removes a local bundle's hooks only. See "
    "https://microsoft.github.io/apm/reference/cli/uninstall/#local-bundles"
)


def _stay_lines(result: CommandResult) -> list[str]:
    return [
        line
        for stream in (result.stdout, result.stderr)
        for line in stream.splitlines()
        if "stay installed" in line
    ]


@pytest.mark.parametrize("scope", ["project", "user"])
def test_uninstall_names_the_mcp_server_a_bundle_leaves(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """#7391: one line names the bundle's MCP server; only its hooks leave, as before."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle, key = _named_bundle(world, tmp_path, "pkga", server="pkga-server")
    if scope == "user":
        root, cwd, flags = world.isolated.home, world.isolated.work_root, ("-g",)
        state, state_files = root / ".apm", set()
        (root / ".claude").mkdir(exist_ok=True)
        write(state / "apm.yml", "name: user\nversion: 0.1.0\ntargets: [claude]\n")
    else:
        root = cwd = state = world.consumer("leftovers-consumer", targets=("claude",))
        flags = ()
        state_files = {"apm.lock.yaml", "apm_modules/.local-bundle-pending.json"}
    _allow(state, key, types=("hooks", "mcp"))
    world.apm(cwd, "install", *flags, str(bundle))
    servers = {"pkga-server": "bundle:pkga"}
    assert world.lock(state)["mcp_config_provenance"] == servers
    before = tree_bytes(root)

    removed = world.apm(cwd, "uninstall", *flags, "pkga")

    after = tree_bytes(root)
    # ~/.apm also holds recovery records; its lockfile is read below.
    changed = {
        p
        for p in before.keys() | after.keys()
        if before.get(p) != after.get(p) and not p.startswith(".apm/")
    }
    hook_files = {
        ".claude/settings.json",
        ".claude/apm-hooks.json",
        ".claude/hooks/pkga/hooks/scripts/x.sh",
    }
    assert changed == hook_files | state_files, changed
    lock = world.lock(state)
    assert lock["mcp_config_provenance"] == servers
    assert lock["local_deployed_files"] == [".claude/skills/pkga-skill/SKILL.md"]
    assert removed.stdout.isascii() and removed.stderr.isascii()
    assert _stay_lines(removed) == [
        "[i] This bundle's MCP server(s) stay installed: pkga-server. 1 file(s) from local "
        f"bundles stay installed (not tracked per bundle). {_HOOKS_ONLY}"
    ]


def test_uninstall_never_names_another_bundles_mcp_server(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7391: with two bundles, only the removed one's server is named; files are never its own."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle_a, key_a = _named_bundle(world, tmp_path, "pkga", server="pkga-server")
    bundle_b, key_b = _named_bundle(world, tmp_path, "pkgb", server="pkgb-server")
    consumer = world.consumer("two-bundles-consumer", targets=("claude",))
    _allow(consumer, key_a, key_b, types=("hooks", "mcp"))
    world.apm(consumer, "install", str(bundle_a))
    world.apm(consumer, "install", str(bundle_b))
    servers = {"pkga-server": "bundle:pkga", "pkgb-server": "bundle:pkgb"}

    removed = world.apm(consumer, "uninstall", "pkga")

    lock = world.lock(consumer)
    assert lock["mcp_config_provenance"] == servers
    # One lockfile owner holds them all: pkga's skill, pkgb's skill and pkgb's hook script.
    assert lock["local_deployed_files"] == [
        ".claude/hooks/pkgb/hooks/scripts/x.sh",
        ".claude/skills/pkga-skill/SKILL.md",
        ".claude/skills/pkgb-skill/SKILL.md",
    ]
    assert _stay_lines(removed) == [
        "[i] This bundle's MCP server(s) stay installed: pkga-server. 3 file(s) from local "
        f"bundles stay installed (not tracked per bundle). {_HOOKS_ONLY}"
    ]

    # Both bundles in one command: still one line, naming both servers.
    world.apm(consumer, "install", str(bundle_a))
    removed = world.apm(consumer, "uninstall", "pkga", "pkgb")
    assert world.lock(consumer)["mcp_config_provenance"] == servers
    assert _stay_lines(removed) == [
        "[i] These bundles' MCP server(s) stay installed: pkga-server, pkgb-server. 2 file(s) "
        f"from local bundles stay installed (not tracked per bundle). {_HOOKS_ONLY}"
    ]


@pytest.mark.parametrize("server", [None, "pkga-server"])
def test_uninstall_of_a_bundle_without_other_files_names_its_mcp_server_or_nothing(
    tmp_path: Path, apm_binary_path: Path, server: str | None
) -> None:
    """#7391: a hooks-only bundle leaves nothing, so nothing is said; a server is named alone."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle, key = _named_bundle(world, tmp_path, "pkga", server=server, with_skill=False)
    consumer = world.consumer("no-files-consumer", targets=("claude",))
    _allow(consumer, key, types=("hooks", "mcp"))
    world.apm(consumer, "install", str(bundle))
    assert _hook_entries(consumer) == {"PreToolUse": ["Bash"]}

    removed = world.apm(consumer, "uninstall", "pkga")

    text = " ".join((removed.stdout + removed.stderr).split())
    assert "Removed hooks from local bundle 'pkga'" in text, text
    assert _hook_entries(consumer) == {}
    assert _stay_lines(removed) == (
        [f"[i] This bundle's MCP server(s) stay installed: {server}. {_HOOKS_ONLY}"]
        if server
        else []
    )


@pytest.mark.parametrize("key_kept_in", ["hook-records", "pending-record"])
def test_uninstall_names_the_mcp_server_of_a_renamed_bundle(
    tmp_path: Path, apm_binary_path: Path, key_kept_in: str
) -> None:
    """#7391: ``--as`` hides the package id a server is recorded under; the approval key names it.

    A fresh clone has the key in the hook records only (``apm_modules/`` is not committed).
    A retry after a failed record update (#4987) has it in the pending record only.
    """
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle, key = _named_bundle(world, tmp_path, "pkga", server="pkga-server")
    consumer = world.consumer("renamed-consumer", targets=("claude",))
    _allow(consumer, key, types=("hooks", "mcp"))
    world.apm(consumer, "install", str(bundle), "--as", "team-hooks")
    if key_kept_in == "hook-records":
        shutil.rmtree(consumer / "apm_modules")
    else:
        _source_apm(world, consumer, "uninstall", "team-hooks", expect=1)
        assert _hook_entries(consumer) == {}

    removed = world.apm(consumer, "uninstall", "team-hooks")

    text = " ".join((removed.stdout + removed.stderr).split())
    assert "Removed hooks from local bundle 'team-hooks'" in text, text
    assert _stay_lines(removed) == [
        "[i] This bundle's MCP server(s) stay installed: pkga-server. 1 file(s) from local "
        f"bundles stay installed (not tracked per bundle). {_HOOKS_ONLY}"
    ]
