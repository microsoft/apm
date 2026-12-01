"""A -g write killed through a user's config link replays on the next install (#5578).

PROMISE: P-INV-I7 -- a command that does not commit leaves durable state as it
found it, and the next command recovers. ``apm install -g`` writes the merged
hook config (``write_seam.atomic_write_text``) and an MCP config
(``write_seam.write_json_config``) through a stow-style link into dotfiles.
The deploy journal records the link and its destination. A process killed
after the write but before its seal leaves that journal behind; the next
``apm install -g`` must replay it and converge: exit 0, the link kept, the
user's own keys kept, APM's entry present once.

The kill is deterministic: ``tests/integration/_deploy_kill/sitecustomize.py``
(``path+kill``) exits once the write to the named path finished.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, write
from tests.lifecycle import driver

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I7"),
    pytest.mark.skipif(os.name == "nt", reason="POSIX process kill and user symlinks"),
]

_KILL_HOOK = Path(__file__).with_name("_deploy_kill")
_KILLED_EXIT = 137
_SERVER = {"name": "echo-srv", "registry": False, "transport": "stdio", "command": "echo"}


def _text(result) -> str:
    return " ".join(f"{result.stdout} {result.stderr}".split())


def _hook_package(root: Path) -> None:
    write(root / "apm.yml", "name: p\nversion: 1.0.0\n")
    entry = {"matcher": "Bash", "hooks": [{"type": "command", "command": "bash ./scripts/p.sh"}]}
    write(root / ".apm" / "hooks" / "p.json", json.dumps({"hooks": {"PreToolUse": [entry]}}))
    write(root / ".apm" / "hooks" / "scripts" / "p.sh", "#!/bin/bash\nexit 0\n")


def _linked(world: ReplayWorld, relative: str, content: str, where: str):
    """A stow-style link at HOME/*relative* into dotfiles inside or outside HOME."""
    home = world.isolated.home
    base = home if where == "in-home" else world.isolated.work_root
    real = base / "dotfiles" / Path(relative).name
    real.parent.mkdir(parents=True, exist_ok=True)
    real.write_text(content, encoding="utf-8")
    link = home / relative
    link.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(real, link)
    return link, real, os.readlink(link)


def _killed_install(world: ReplayWorld, kill_path: str) -> None:
    """``apm install -g`` on the engine, killed once the write to *kill_path* finished."""
    env = {**world.env, "APM_TEST_DEPLOY_FAULT": "path+kill"}
    env["APM_TEST_DEPLOY_KILL_PATH"] = kill_path
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(_KILL_HOOK), env.get("PYTHONPATH", "")) if part
    )
    command = (*driver.driver_command("engine"), "install", "-g")  # writes through the link
    result = subprocess.run(
        command, cwd=world.isolated.home, env=env, capture_output=True, text=True, timeout=300
    )
    assert result.returncode == _KILLED_EXIT, (command, result.stdout, result.stderr)


_WHERE = ["in-home", "outside-home"]


@pytest.mark.parametrize("where", _WHERE)
def test_a_killed_hook_write_through_a_config_link_replays(
    tmp_path: Path, apm_binary_path: Path, where: str
) -> None:
    """write_seam.atomic_write_text (merged hooks) through ~/.claude/settings.json -> dotfiles."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = world.isolated.home
    package = world.isolated.package_root / "p"
    _hook_package(package)
    dump_yaml(
        {
            "name": "user",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": [str(package)]},
            "executables": {"allow": {str(package): {"hooks": True}}},
        },
        world.isolated.config_root / "apm.yml",
    )
    link, real, pointer = _linked(world, ".claude/settings.json", '{"theme": "dark"}\n', where)

    _killed_install(world, "dotfiles/settings.json")  # the -g write lands on the destination
    result = world.apm("install", "-g", cwd=home, expect=None)

    text = _text(result)
    assert result.returncode == 0, text
    assert link.is_symlink() and os.readlink(link) == pointer, text
    doc = json.loads(real.read_text(encoding="utf-8"))
    assert doc.get("theme") == "dark", doc
    assert json.dumps(doc.get("hooks", {})).count("p.sh") == 1, doc


@pytest.mark.parametrize("where", _WHERE)
def test_a_killed_mcp_write_through_a_config_link_replays(
    tmp_path: Path, apm_binary_path: Path, where: str
) -> None:
    """write_seam.write_json_config (MCP) through ~/.cursor/mcp.json -> dotfiles."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = world.isolated.home
    dump_yaml(
        {
            "name": "me",
            "version": "1.0.0",
            "targets": ["cursor"],
            "dependencies": {"mcp": [_SERVER]},
        },
        world.isolated.config_root / "apm.yml",
    )
    mine = '{"mcpServers": {"mine": {"command": "true"}}}\n'
    link, real, pointer = _linked(world, ".cursor/mcp.json", mine, where)

    _killed_install(world, "dotfiles/mcp.json")
    result = world.apm("install", "-g", cwd=home, expect=None)

    text = _text(result)
    assert result.returncode == 0, text
    assert link.is_symlink() and os.readlink(link) == pointer, text
    servers = json.loads(real.read_text(encoding="utf-8")).get("mcpServers", {})
    assert set(servers) == {"mine", "echo-srv"}, servers
