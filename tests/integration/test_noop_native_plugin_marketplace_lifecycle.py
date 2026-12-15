"""APMLifecycle: a no-op install leaves the native plugin catalog alone and says so.

PROMISE: P-INV-I2 -- repeating a converged ``apm install`` writes nothing and its
summary reports no change; a real change still writes and reports. A project
Claude Code has not trusted takes the full install every run (its marketplace
registration never settles), so the full run's catalog write and its summary are
the ones under test (source: src/apm_cli/native_plugins/layout.py write_catalog,
src/apm_cli/install/phases/claude_plugins.py).
CELL: OP=install(repeat) SRC=git PRIM=plugin(native) SCOPE=project TGT=claude+copilot
DEPLOYED=intact|plugin-edited|plugin-added
"""

from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path

import pytest

from tests.integration._install_audit_replay_kit import ReplayWorld, Shape, tree_digest, write

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I2"),
]

_CATALOG = ".agents/plugins/.claude-plugin/marketplace.json"
_NO_CHANGES = "No changes -- install state already up to date"
_TARGETS = ("claude", "copilot")


def _plugin(root: Path, name: str) -> None:
    write(root / ".claude-plugin/plugin.json", json.dumps({"name": name, "version": "1.0.0"}))
    write(root / "skills/alpha/SKILL.md", "---\nname: alpha\ndescription: alpha\n---\nAlpha.\n")


def _pin(world: ReplayWorld, name: str) -> str:
    sha = world.git(world.repos[name].worktree, "rev-parse", "HEAD").strip()
    return f"test/{name}#{sha}"


def _world(tmp_path: Path, apm_binary_path: Path, *, trusted: bool = False) -> ReplayWorld:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    world.publish("kit", _plugin)
    world.manifest(Shape(deps=[_pin(world, "kit")], uninstall="", targets=_TARGETS))
    if trusted:  # Claude Code trusts the folder, so install lists its marketplace
        trust = {"projects": {str(world.project.resolve()): {"hasTrustDialogAccepted": True}}}
        (world.isolated.home / ".claude.json").write_text(json.dumps(trust), encoding="utf-8")
    world.env = {**world.env, "APM_INSTALL_FAST_PATH": "trace", "NO_COLOR": "1"}
    first = world.apm("install")
    assert "Installed 1 APM dependency" in first.stdout, first.stdout
    return world


def _stamp(path: Path) -> tuple[int, int, bytes]:
    stat = os.stat(path)
    return stat.st_ino, stat.st_mtime_ns, path.read_bytes()


def test_a_repeat_install_of_a_native_plugin_rewrites_nothing_and_reports_no_changes(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(tmp_path, apm_binary_path)
    catalog, lock = world.project / _CATALOG, world.project / "apm.lock.yaml"
    before = (_stamp(catalog), _stamp(lock))
    tree = tree_digest(world.project)

    for _ in range(2):
        again = world.apm("install")
        assert "install fast path: full run" in again.stderr, again.stderr  # the phase ran
        assert _NO_CHANGES in again.stdout, again.stdout
        assert "Installed" not in again.stdout, again.stdout
        assert (_stamp(catalog), _stamp(lock)) == before  # same inode and mtime: not rewritten
        assert tree_digest(world.project) == tree


def test_a_real_plugin_change_still_writes_and_reports_it(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(tmp_path, apm_binary_path)
    catalog = world.project / _CATALOG
    before = _stamp(catalog)

    kit = world.repos["kit"]
    write(kit.worktree / "skills/alpha/SKILL.md", "---\nname: alpha\ndescription: a\n---\nNew.\n")
    world.factory.commit(kit, message="edit kit")
    world.manifest(Shape(deps=[_pin(world, "kit")], uninstall="", targets=_TARGETS))
    edited = world.apm("install")
    assert "Installed 1 APM dependency" in edited.stdout, edited.stdout
    assert (
        (world.project / ".agents/plugins/kit/skills/alpha/SKILL.md")
        .read_text(encoding="utf-8")
        .endswith("New.\n")
    )
    assert _stamp(catalog) == before  # the catalog names the same plugin: same bytes, kept

    world.publish("kit2", _plugin)
    world.manifest(
        Shape(deps=[_pin(world, "kit"), _pin(world, "kit2")], uninstall="", targets=_TARGETS)
    )
    added = world.apm("install")
    # Only kit2 is new: kit's own root, catalog entry and settings entry are untouched.
    assert "Installed 1 APM dependency" in added.stdout, added.stdout
    names = [entry["name"] for entry in json.loads(catalog.read_text(encoding="utf-8"))["plugins"]]
    assert names == ["kit", "kit2"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_a_permission_repair_on_unchanged_plugin_bytes_is_reported(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The install tightens a widened mode on a deployed plugin file: that is a write."""
    world = _world(tmp_path, apm_binary_path)
    skill = world.project / ".agents/plugins/kit/skills/alpha/SKILL.md"
    content = skill.read_bytes()
    skill.chmod(0o664)

    repaired = world.apm("install")

    assert "Installed 1 APM dependency" in repaired.stdout, repaired.stdout
    assert stat.S_IMODE(skill.stat().st_mode) & 0o077 == 0
    assert skill.read_bytes() == content


def test_a_repaired_claude_marketplace_listing_is_reported(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A trusted project's registry entry removed by hand comes back, and the summary says so."""
    world = _world(tmp_path, apm_binary_path, trusted=True)
    known = world.isolated.home / ".claude/plugins/known_marketplaces.json"
    entries = json.loads(known.read_text(encoding="utf-8"))
    (name,) = [key for key in entries if key.startswith("apm-p-")]
    known.write_text(json.dumps({k: v for k, v in entries.items() if k != name}), "utf-8")

    relisted = world.apm("install")

    assert "Installed 1 APM dependency" in relisted.stdout, relisted.stdout
    assert name in json.loads(known.read_text(encoding="utf-8"))
    settled = world.apm("install")  # the negative control: nothing left to write
    assert _NO_CHANGES in settled.stdout, settled.stdout


def test_a_lock_only_declaration_stamp_repair_is_reported(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The lock row lost its native_declared stamp; the install writes it back and says so."""
    world = _world(tmp_path, apm_binary_path)
    lock = world.project / "apm.lock.yaml"
    stripped = re.sub(r"(?m)^( *)native_declared:\n(?:\1- .*\n)+", "", lock.read_text("utf-8"))
    assert "native_declared" not in stripped
    lock.write_text(stripped, encoding="utf-8")

    stamped = world.apm("install")

    assert _NO_CHANGES not in stamped.stdout, stamped.stdout
    assert "Installed 1 APM dependency" in stamped.stdout, stamped.stdout
    assert "native_declared" in lock.read_text(encoding="utf-8")
