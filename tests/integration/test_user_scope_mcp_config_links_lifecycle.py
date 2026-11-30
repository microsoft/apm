"""User scope writes MCP config through the links a user owns, never replacing them.

PROMISE: P-LAW-links.scope_policy -- at user scope (``apm install -g``) a
dotfiles-managed MCP config (``~/.cursor/mcp.json``, ``~/.codex/config.toml``,
``~/.copilot/mcp-config.json``, ``~/.claude.json``) that the user linked is
written through: the link stays a link to the same file, the file gains the
server and keeps the user's own keys. At project scope a linked MCP config stays
refused: the link and its target are unchanged (source: AUD L6 / regent 18:42
ruling on #5578; LINK POLICY R45/A2/S113; owner utils/atomic_io.publish_target).
CELL: OP=install SRC=local PRIM=mcp SCOPE=user|project TGT=cursor|codex|copilot|claude
LINK=config-file
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink"),
    pytest.mark.promise("P-LAW-links.scope_policy", "P-INV-I5"),
]

_SERVER = {"name": "echo-srv", "registry": False, "transport": "stdio", "command": "echo"}

# target -> (user MCP config under HOME, the user's own content kept by the merge)
_USER_CONFIGS = {
    "cursor": (".cursor/mcp.json", '{"mcpServers": {"mine": {"command": "true"}}}\n'),
    "codex": (".codex/config.toml", '[mcp_servers.mine]\ncommand = "true"\n'),
    "copilot": (".copilot/mcp-config.json", '{"mcpServers": {"mine": {"command": "true"}}}\n'),
    "claude": (".claude.json", '{"mcpServers": {"mine": {"command": "true"}}}\n'),
}


def _manifest(directory: Path, target: str) -> None:
    dump_yaml(
        {
            "name": "me",
            "version": "1.0.0",
            "targets": [target],
            "dependencies": {"mcp": [_SERVER]},
        },
        directory / "apm.yml",
    )


def _linked_config(home: Path, relative: str, content: str) -> tuple[Path, Path, str]:
    real = home / "dotfiles" / Path(relative).name
    real.parent.mkdir(parents=True, exist_ok=True)
    real.write_text(content, encoding="utf-8")
    link = home / relative
    link.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(real, link)
    return link, real, os.readlink(link)


@pytest.mark.parametrize("target", sorted(_USER_CONFIGS))
def test_user_scope_mcp_writes_through_a_linked_config(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """install -g merges the server into the link's target; the link and user keys stay."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = world.isolated.home
    _manifest(world.isolated.config_root, target)
    relative, content = _USER_CONFIGS[target]
    link, real, pointer = _linked_config(home, relative, content)

    world.apm("install", "-g", cwd=home)

    assert link.is_symlink() and os.readlink(link) == pointer, "the link was replaced"
    text = real.read_text(encoding="utf-8")
    assert "echo-srv" in text and "mine" in text, text
    before = real.read_bytes()
    world.apm("install", "-g", cwd=home)  # I2: converged, still through the link
    assert link.is_symlink() and os.readlink(link) == pointer
    assert real.read_bytes() == before


def test_project_scope_refuses_a_linked_mcp_config(tmp_path: Path, apm_binary_path: Path) -> None:
    """QL VF2 probe: full-state compare with apm.lock.yaml RESTORED (nothing popped)."""
    from tests.integration._install_audit_replay_kit import tree_digest

    world = ReplayWorld.create(tmp_path, apm_binary_path)
    _manifest(world.project, "cursor")
    link, real, pointer = _linked_config(
        world.project, ".cursor/mcp.json", _USER_CONFIGS["cursor"][1]
    )
    project_before, real_before = tree_digest(world.project), real.read_bytes()

    result = world.apm("install", expect=None)

    output = " ".join((result.stdout + result.stderr).split())
    assert link.is_symlink() and os.readlink(link) == pointer
    assert real.read_bytes() == real_before, "the linked project config was written through"
    after = tree_digest(world.project)
    changed = sorted(k for k in set(after) | set(project_before) if after.get(k) != project_before.get(k))
    assert tree_digest(world.project) == project_before, f"changed: {changed} rc={result.returncode} :: {output}"
    assert result.returncode == 1, output
