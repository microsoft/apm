"""A -g hook reference that escapes its package never reaches a linked user root (R109).

PROMISE: P-LAW-hooks.untranslatable_fail_closed -- a hook entry whose script
path resolves outside the package root is refused with one warning naming the
package and the path; the package's contained entries deploy.
PROMISE: P-LAW-links.scope_policy -- at user scope APM writes through links the
user owns and keeps them links; a followed link never exposes a file outside
the package to the deployment.
CELL: OP=install SCOPE=user SRC=local PRIM=hook TGT=claude
      FTYPE=link-dir-root (~/.claude) + link-dir-inner (~/.claude/stash)
      PATHSHAPE={contained, plugin-root ../..}
Train-only cell: it crosses #5598 (-g writes through user links) with #5600
(an escaping hook path is refused); both exist together only on the train.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, write
from tests.utils.durable_tree import durable_tree

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-hooks.untranslatable_fail_closed", "P-LAW-links.scope_policy"),
    pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink"),
]

_OK = "${CLAUDE_PLUGIN_ROOT}/hooks/ok.py"
# From the deployed plugin root (~/.claude/hooks/p) this names ~/.claude/stash/secret.py,
# the user's file behind the inner link; from the package source it leaves the package.
_ESCAPE = "${CLAUDE_PLUGIN_ROOT}/../../stash/secret.py"
_MARKER = b"USER-SECRET-5598x5600"
_WARNING = "Hook path escapes package"


def _hook(command: str) -> dict:
    return {"type": "command", "command": f"python3 {command}"}


def _package(root: Path, commands: list[str]) -> None:
    write(root / "apm.yml", "name: p\nversion: 1.0.0\n")
    write(root / "hooks" / "ok.py", "print('ok')\n")
    entries = [{"matcher": "Bash", "hooks": [_hook(c) for c in commands]}]
    write(root / "hooks" / "hooks.json", json.dumps({"hooks": {"PreToolUse": entries}}, indent=2))


def _linked_home(world: ReplayWorld) -> tuple[Path, Path, Path]:
    """~/.claude -> dotfiles/claude and ~/.claude/stash -> dotfiles/stash/secret.py."""
    home = world.isolated.home
    dotfiles = world.isolated.root / "dotfiles"
    claude_target = dotfiles / "claude"
    stash_target = dotfiles / "stash"
    claude_target.mkdir(parents=True)
    stash_target.mkdir()
    secret = write(stash_target / "secret.py", _MARKER.decode() + "\n")
    claude = home / ".claude"
    if claude.exists() and not claude.is_symlink():
        claude.rmdir()
    claude.symlink_to(claude_target, target_is_directory=True)
    (claude_target / "stash").symlink_to(stash_target, target_is_directory=True)
    # The same relative path from the package source lands here: a decoy outside it.
    write(world.isolated.package_root.parent / "stash" / "secret.py", _MARKER.decode() + "\n")
    return claude, claude_target, secret


def _user_manifest(world: ReplayWorld, package: Path) -> None:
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


def _carriers(root: Path, secret: Path, decoy: Path) -> list[str]:
    """Regular files under *root* holding the user's marker, other than the originals."""
    hits = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file() or path in (secret, decoy):
            continue
        if _MARKER in path.read_bytes():
            hits.append(str(path))
    return hits


@pytest.mark.parametrize("shape", ["contained", "escaping"])
def test_a_user_scope_hook_never_reaches_through_a_linked_claude_root(
    tmp_path: Path, apm_binary_path: Path, shape: str
) -> None:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = world.isolated.home
    package = world.isolated.package_root / "p"
    claude, claude_target, secret = _linked_home(world)
    decoy = world.isolated.package_root.parent / "stash" / "secret.py"
    commands = [_OK] if shape == "contained" else [_OK, _ESCAPE]
    _package(package, commands)
    _user_manifest(world, package)
    stash_before = durable_tree(secret.parent)

    result = world.apm("install", "-g", cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, text
    assert claude.is_symlink() and os.readlink(claude) == str(claude_target), text
    assert (claude_target / "stash").is_symlink(), text
    assert durable_tree(secret.parent) == stash_before, text
    settings = json.loads((claude_target / "settings.json").read_text(encoding="utf-8"))
    deployed = [h["command"] for g in settings["hooks"]["PreToolUse"] for h in g["hooks"]]
    assert len(deployed) == 1 and deployed[0].rstrip('"').endswith("hooks/p/hooks/ok.py"), deployed
    assert (claude_target / "hooks" / "p" / "hooks" / "ok.py").is_file(), text
    assert not _carriers(world.isolated.root, secret, decoy), text
    lock = (world.isolated.config_root / "apm.lock.yaml").read_text(encoding="utf-8")
    assert "secret" not in lock, lock
    # The warning may wrap across terminal lines; compare the unwrapped stdout.
    out = " ".join(result.stdout.split())
    if shape == "contained":
        assert _WARNING not in out, text
    else:
        assert out.count(_WARNING) == 1, text
        assert f"[!] {_WARNING} 'p': {_ESCAPE}" in out, text
    for stream in (result.stdout, result.stderr):
        assert stream.isascii(), text
