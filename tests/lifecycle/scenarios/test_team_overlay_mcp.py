"""An MCP install for a harness outside the team is personal or refused (#6609, #6608).

``apm install --mcp X --target <h>`` in a declared project (``targets:`` names the
team's harnesses) follows the overlay rule for an out-of-team ``--target``: the
harness's MCP config is the developer's personal file (recorded in the clone's
overlay receipt, never in ``apm.lock.yaml``), or the install refuses and writes
nothing. A declared harness keeps the team behaviour: its config is locked.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.team_world import Dev, TeamWorld
from tests.lifecycle.world import World
from tests.lifecycle.world.packages import INERT_COMMAND

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-INV-I5", "P-INV-I7"),
]

_SERVER = ("--", "apm-lifecycle-inert-server", "--stdio")
_TRACEBACK = "Traceback (most recent call last)"
_CLAUDE_LSP = ".claude/skills/apm-lsp/.claude-plugin/plugin.json"


def _declared_team(world: TeamWorld) -> Dev:
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("CLAUDE.md", "# Team\n")
    ana.write("apm.yml", "name: team\nversion: 1.0.0\ntargets: [claude]\n")
    setup = ana.apm("install")
    assert setup.returncode == 0, setup.stdout + setup.stderr
    ana.commit_push("team setup")
    return ana


def _receipt(dev: Dev) -> dict:
    """``receipt.files`` of the clone's overlay state (``<git-dir>/apm/harness-overlay.json``)."""
    git_dir = subprocess.run(
        ["git", "-C", str(dev.project), "rev-parse", "--absolute-git-dir"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    path = Path(git_dir) / "apm" / "harness-overlay.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    return (data.get("receipt") or {}).get("files") or {}


def test_an_mcp_install_for_an_undeclared_target_is_personal_or_refused(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    _declared_team(world)
    bob = world.dev("bob", harness="cursor")
    lock_before = world.lock_bytes(bob)
    manifest_before = (bob.project / "apm.yml").read_bytes()

    result = bob.apm("install", "--mcp", "p-inline", "--target", "cursor", *_SERVER)

    output = result.stdout + result.stderr
    assert _TRACEBACK not in output, output
    lock_after = world.lock_bytes(bob) or b""
    config = bob.project / ".cursor" / "mcp.json"
    if result.returncode != 0:  # refused: nothing written, the fix named
        assert world.lock_bytes(bob) == lock_before, output
        assert (bob.project / "apm.yml").read_bytes() == manifest_before, output
        assert not config.exists(), output
        assert not (bob.project / ".mcp.json").exists(), output
        assert "apm targets add cursor" in " ".join(output.split()), output
    else:  # personal: the clone's receipt holds the config, the team lock never does
        assert config.is_file(), f"--target cursor wrote no cursor MCP config:\n{output}"
        assert "p-inline" in config.read_text(encoding="utf-8"), output
        assert (_receipt(bob).get(".cursor/mcp.json") or {}).get("harness") == "cursor", (
            f"{sorted(_receipt(bob))}\n{output}"
        )
        assert b".cursor" not in lock_after, lock_after.decode("utf-8")


def test_an_mcp_server_for_a_personal_harness_is_refused(tmp_path: Path) -> None:
    """Pinned (#6608): an MCP server for a harness outside the team's targets is refused
    with exit 2 and the fix named; apm.yml, the lock and every MCP config stay as they
    were (the either-outcome cell above accepts both readings; this one pins it)."""
    world = TeamWorld(tmp_path)
    _declared_team(world)
    bob = world.dev("bob", harness="cursor")
    lock_before = world.lock_bytes(bob)
    manifest_before = (bob.project / "apm.yml").read_bytes()
    team_config = bob.project / ".mcp.json"
    team_before = team_config.read_bytes() if team_config.is_file() else None

    result = bob.apm("install", "--mcp", "p-inline", "--target", "cursor", *_SERVER)

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 2, output
    assert "--target cursor is not a team target of this project" in output, output
    assert "nothing was written" in output, output
    assert "apm targets add cursor" in output, output
    assert world.lock_bytes(bob) == lock_before
    assert (bob.project / "apm.yml").read_bytes() == manifest_before
    assert not (bob.project / ".cursor" / "mcp.json").exists()
    assert (team_config.read_bytes() if team_config.is_file() else None) == team_before
    assert ".cursor/mcp.json" not in _receipt(bob)


def test_an_lsp_server_for_a_personal_harness_writes_no_config(lifecycle_world: World) -> None:
    """Pinned (#6608): an LSP server never lands in a config for a harness outside the
    team's targets; the run falls back to the team set, so the personal harness's LSP
    config is never written and nothing about it enters the lock or the receipt."""
    world = lifecycle_world
    subprocess.run(["git", "init", "--quiet", str(world.project)], check=True)
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    assert "claude" not in (data.get("targets") or ())
    data.setdefault("dependencies", {})["lsp"] = [
        {
            "name": "root-lsp",
            "command": INERT_COMMAND,
            "args": ["--stdio"],
            "extensionToLanguage": {".fixture": "fixture"},
        }
    ]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")

    result = driver.run(world, ("install", "--target", "claude"))

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert _TRACEBACK not in output, output
    assert not (world.project / _CLAUDE_LSP).exists(), output
    lock = (world.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert _CLAUDE_LSP not in lock, lock
    git_dir = world.project / ".git"
    state = git_dir / "apm" / "harness-overlay.json"
    receipt = json.loads(state.read_text(encoding="utf-8")) if state.is_file() else {}
    assert _CLAUDE_LSP not in ((receipt.get("receipt") or {}).get("files") or {}), receipt


def test_an_mcp_install_for_a_declared_target_keeps_the_team_behaviour(tmp_path: Path) -> None:
    """Negative control: the team's own harness locks its MCP server, none of it personal."""
    world = TeamWorld(tmp_path)
    ana = _declared_team(world)

    result = ana.apm("install", "--mcp", "p-inline", "--target", "claude", *_SERVER)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert _TRACEBACK not in output, output
    lock = (world.lock_bytes(ana) or b"").decode("utf-8")
    assert "p-inline" in lock, lock
    assert "p-inline" in (ana.project / ".mcp.json").read_text(encoding="utf-8"), output
    assert ".mcp.json" not in _receipt(ana), sorted(_receipt(ana))


def test_an_mcp_install_with_no_declared_targets_takes_any_target(tmp_path: Path) -> None:
    """Legacy control: apm.yml declares no ``targets:``, so ``--target cursor`` installs the
    server for cursor exactly as before (no team set, nothing to refuse)."""
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="cursor")
    ana.write("apm.yml", "name: team\nversion: 1.0.0\n")

    result = ana.apm("install", "--mcp", "p-inline", "--target", "cursor", *_SERVER)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "not a team target" not in output, output
    assert "p-inline" in (ana.project / ".cursor" / "mcp.json").read_text(encoding="utf-8")
    assert "p-inline" in (world.lock_bytes(ana) or b"").decode("utf-8"), output


def test_a_user_scope_mcp_install_is_never_a_team_refusal(tmp_path: Path) -> None:
    """``-g`` control: team targets are a project-manifest concept, so a user-scope MCP
    install for a harness ~/.apm/apm.yml does not declare is not refused."""
    dev = TeamWorld(tmp_path).dev("ana", harness=("claude", "copilot"))
    manifest = dev.home / ".apm" / "apm.yml"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text("name: me\nversion: 1.0.0\ntargets: [copilot]\n", encoding="utf-8")

    result = dev.apm("install", "--mcp", "p-inline", "--target", "claude", *_SERVER, scope="user")

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "not a team target" not in output, output
    assert "p-inline" in manifest.read_text(encoding="utf-8"), output


def test_outside_git_an_mcp_install_for_any_target_is_legacy(lifecycle_world: World) -> None:
    """Outside git a project is legacy (#6608 item 4): every harness is the team's, so a
    ``--target`` the declared targets do not name installs as on main, never refused."""
    world = lifecycle_world
    assert not (world.project / ".git").exists()

    result = driver.run(world, ("install", "--mcp", "p-inline", "--target", "claude", *_SERVER))

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "not a team target" not in output, output
    assert "p-inline" in (world.project / "apm.yml").read_text(encoding="utf-8"), output
    assert not (world.project / ".git").exists()
