"""Hook records on a folder Claude Code and Copilot CLI share (#7493).

PROMISE: P-INV-I2 / I5 / I7 -- with ``CLAUDE_CONFIG_DIR`` and ``COPILOT_HOME`` on one
folder, each hook record there belongs to the harness that wrote it: ``apm install -g
--frozen`` on an untouched folder writes nothing and refuses nothing, a normal install
keeps the Copilot hooks, and a real edit is still reported with a tip that converges.
(source: #7493 record; docs/src/content/docs/reference/cli/install.md, --frozen)
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.integration._install_audit_replay_kit import ReplayWorld, tree_digest, write

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.e2e,
    pytest.mark.promise("P-INV-I2", "P-INV-I5", "P-INV-I7", "P-LAW-outcome.status_matches_state"),
    pytest.mark.skipif(os.name == "nt", reason="the bundle ships a POSIX hook script"),
]

_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny: ['acme/never-installed']\n"
)
_NAME = "nb-hookonly"


def _bundle(world: ReplayWorld, tmp_path: Path, event: str = "SessionStart") -> Path:
    """A packed claude-plugin bundle whose one hook runs scripts/start.sh."""
    source = world.sources / _NAME
    hook = {"type": "command", "command": "${CLAUDE_PLUGIN_ROOT}/scripts/start.sh"}
    write(source / ".apm/hooks/start.json", json.dumps({"hooks": {event: [{"hooks": [hook]}]}}))
    write(source / "scripts/start.sh", "#!/bin/sh\necho hi\n").chmod(0o755)
    write(
        source / "apm.yml",
        f"name: {_NAME}\nversion: 1.0.0\nlicense: MIT\ndescription: d\ntargets: [claude]\n"
        "dependencies:\n  apm: []\n",
    )
    world.apm("install", "--no-policy", cwd=source)
    dist = tmp_path / "dist"
    world.apm("pack", "--format", "claude-plugin", "-o", str(dist), cwd=source)
    (bundle,) = sorted(dist.iterdir())
    return bundle


def _shared_world(tmp_path: Path, apm_binary_path: Path, targets: str, user_settings: bool):
    """HOME with one folder for both harnesses, policy on, and the user's own settings."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = Path(world.env["HOME"])
    write(home / ".apm/apm.yml", f"name: user\nversion: 1.0.0\ntargets: [{targets}]\n")
    world.apm("config", "set", "policy-source", str(write(tmp_path / "org-policy.yml", _POLICY)))
    shared = home / "agent-shared"
    shared.mkdir()
    if user_settings:
        write(shared / "settings.json", '{"model": "mine"}\n')
    world.env["CLAUDE_CONFIG_DIR"] = world.env["COPILOT_HOME"] = str(shared)
    return world, home, shared


def _frozen_twice_writes_nothing(world: ReplayWorld, home: Path) -> None:
    before = tree_digest(home)
    for _ in range(2):
        frozen = world.apm("install", "-g", "--frozen", expect=None)
        said = frozen.stdout + frozen.stderr
        assert frozen.returncode == 0, said
        assert "Disabled APM's hooks" not in said and "edited or removed" not in said, said
        assert said.isascii(), said
        after = tree_digest(home)
        assert after == before, sorted(
            k for k in set(after) | set(before) if after.get(k) != before.get(k)
        )


@pytest.mark.parametrize("user_settings", [False, True], ids=["no-settings", "user-settings"])
def test_copilot_only_targets_on_a_shared_folder_frozen_writes_nothing(
    tmp_path: Path, apm_binary_path: Path, user_settings: bool
) -> None:
    """World T: targets [copilot] on the shared folder. `install -g --frozen` keeps the
    Copilot hook record and every receipt (main: deletes apm-hooks.json and two receipts,
    "Disabled APM's hooks ... its harness is no longer in targets"); a normal install
    converges with the Copilot hooks still enabled."""
    world, home, shared = _shared_world(tmp_path, apm_binary_path, "copilot", user_settings)
    installed = world.apm("install", "-g", str(_bundle(world, tmp_path)))
    assert "enforcement=block" in installed.stdout + installed.stderr
    hook_file = shared / f"hooks/{_NAME}-hooks.json"
    assert hook_file.is_file() and (shared / "apm-hooks.json").is_file()

    _frozen_twice_writes_nothing(world, home)

    again = world.apm("install", "-g")
    said = again.stdout + again.stderr
    assert "Disabled APM's hooks" not in said, said
    assert hook_file.is_file(), "the Copilot hooks were disabled"
    assert _NAME in (shared / "apm-hooks.json").read_text(encoding="utf-8")
    _frozen_twice_writes_nothing(world, home)


def test_a_copilot_bundle_beside_the_users_claude_settings_is_not_a_claude_edit(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """World L (Cloud D's pinned argv): targets [claude, copilot], the user's own
    settings.json in the shared folder, a Claude plugin bundle installed with
    `--target copilot`. Frozen exits 0 twice with nothing written (main: rc 1 "an
    APM-managed hook entry was edited or removed", and its tip does not converge)."""
    world, home, _shared = _shared_world(tmp_path, apm_binary_path, "claude, copilot", True)
    world.apm("install", "-g", "--target", "copilot", str(_bundle(world, tmp_path)))

    _frozen_twice_writes_nothing(world, home)
