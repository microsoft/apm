"""``apm uninstall -g`` through a dotfiles hooks link that resolves nowhere (#7279).

PROMISE: P-INV-I7 / P-INV-I1 -- after ``apm install -g`` wrote a bundle's hooks through
a user-owned link (``~/.copilot/hooks -> ~/dotfiles/hooks``), a link that now resolves
nowhere (a loop, or a missing target) makes ``apm uninstall -g`` refuse before any
change: exit 1, the link named with "it resolves nowhere" and the fix, the user lock
and every file byte-identical. Once the link points at its directory again, the same
uninstall removes the hooks and the lock row. An ordinary hooks folder is the control
(source: #7279 record 7886569016; install.md "Dotfiles-managed links (-g)").
PROMISE: P-INV-I8 -- uninstalling a name that is no longer installed exits 1, says it
is not installed, and changes nothing (source: QL ruling on #7279, U-GONE).

CELL: OP=uninstall SRC=local-bundle PRIM=hook SCOPE=user TGT=copilot
LINK=loop|dangling|none
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, write

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink"),
    pytest.mark.promise("P-INV-I1", "P-INV-I7", "P-INV-I8"),
]

_REMOVED = "Removed hooks from local bundle 'nb-hooked'"


def _world(tmp_path: Path, apm_binary_path: Path) -> tuple[ReplayWorld, Path]:
    """A user scope targeting copilot, and a packed hooks-only bundle nb-hooked."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    source = world.isolated.package_root / "nb-hooked"
    write(
        source / "apm.yml",
        "name: nb-hooked\nversion: 1.0.0\ndescription: d\nlicense: MIT\ndependencies:\n  apm: []\n",
    )
    hook = {"type": "command", "command": "${PLUGIN_ROOT}/scripts/check.sh", "timeout": 5}
    write(
        source / ".apm" / "hooks" / "guard.json",
        json.dumps({"hooks": {"PreToolUse": [{"hooks": [hook]}]}}, indent=2) + "\n",
    )
    write(source / "scripts" / "check.sh", "#!/bin/sh\nexit 0\n")
    world.apm("install", "--no-policy", "--target", "copilot", cwd=source)
    world.apm("pack", "-o", "dist", cwd=source)
    dump_yaml(
        {"name": "me", "version": "1.0.0", "targets": ["copilot"]},
        world.isolated.config_root / "apm.yml",
    )
    return world, source / "dist" / "nb-hooked-1.0.0"


def _state(home: Path) -> dict[str, bytes | str]:
    """Every file under HOME (links by their pointer), the transient caches aside."""
    transient = (home / ".apm" / "apm_modules", home / ".cache")
    found: dict[str, bytes | str] = {}
    for path in sorted(home.rglob("*")):
        if any(path.is_relative_to(root) for root in transient):
            continue
        rel = path.relative_to(home).as_posix()
        if path.is_symlink():
            found[rel] = "-> " + os.readlink(path)
        elif path.is_file():
            found[rel] = path.read_bytes()
    return found


@pytest.mark.parametrize("kind", ["loop", "dangling"])
def test_uninstall_g_refuses_a_hooks_link_that_resolves_nowhere(
    tmp_path: Path, apm_binary_path: Path, kind: str
) -> None:
    world, bundle = _world(tmp_path, apm_binary_path)
    home = world.isolated.home
    folder = home / "dotfiles" / "hooks"
    folder.mkdir(parents=True)
    link = home / ".copilot" / "hooks"
    link.parent.mkdir(parents=True)
    os.symlink(folder, link, target_is_directory=True)
    world.apm("install", "-g", str(bundle), cwd=home)
    placed = sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())
    assert placed, "install -g wrote nothing through the link"
    link.unlink()
    os.symlink("hooks" if kind == "loop" else str(home / "dotfiles" / "gone"), link)
    lock = world.isolated.config_root / "apm.lock.yaml"
    before = _state(home)

    refused = world.apm("uninstall", "-g", str(bundle), cwd=home, expect=None)

    said = " ".join((refused.stdout + refused.stderr).split())
    why = "it is a symlink loop" if kind == "loop" else "its target does not exist"
    assert refused.returncode == 1, said
    assert (
        f"Refusing to remove through the link .copilot/hooks -> {os.readlink(link)}: it "
        f"resolves nowhere ({why}). Point it at the directory it named when APM installed "
        "through it, then retry. No APM writes were made." in said
    ), said
    assert _REMOVED not in said, said
    assert _state(home) == before  # the lock, the hook files and the link, byte for byte
    assert "nb-hooked" in lock.read_text(encoding="utf-8")

    # The printed fix, followed: the link points at its directory again.
    link.unlink()
    os.symlink(folder, link, target_is_directory=True)
    removed = world.apm("uninstall", "-g", str(bundle), cwd=home, expect=None)
    removed_said = " ".join((removed.stdout + removed.stderr).split())
    assert removed.returncode == 0 and _REMOVED in removed_said, removed_said
    assert [p for p in folder.rglob("*") if p.is_file()] == [], removed_said
    assert "nb-hooked" not in lock.read_text(encoding="utf-8"), removed_said
    assert link.is_symlink() and Path(os.readlink(link)) == folder


def test_uninstall_g_through_an_ordinary_hooks_folder_is_unchanged(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: no link on the way; the hooks go and the lock row goes, as on main."""
    world, bundle = _world(tmp_path, apm_binary_path)
    home = world.isolated.home
    (home / ".copilot").mkdir()
    world.apm("install", "-g", str(bundle), cwd=home)
    hooks = home / ".copilot" / "hooks"
    assert [p for p in hooks.rglob("*") if p.is_file()]

    removed = world.apm("uninstall", "-g", str(bundle), cwd=home, expect=None)

    said = " ".join((removed.stdout + removed.stderr).split())
    assert removed.returncode == 0 and _REMOVED in said, said
    assert [p for p in hooks.rglob("*") if p.is_file()] == [], said
    lock = world.isolated.config_root / "apm.lock.yaml"
    assert "nb-hooked" not in lock.read_text(encoding="utf-8"), said


def test_uninstalling_a_name_no_longer_installed_says_so(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """After uninstall -g removed bundle nb-hooked by name, the same uninstall exits 1,
    says it is not installed (never 'Invalid package format'), and changes nothing."""
    world, bundle = _world(tmp_path, apm_binary_path)
    home = world.isolated.home
    (home / ".copilot").mkdir()
    world.apm("install", "-g", str(bundle), cwd=home)
    first = world.apm("uninstall", "-g", "nb-hooked", cwd=home)
    assert _REMOVED in first.stdout + first.stderr
    before = _state(home)

    again = world.apm("uninstall", "-g", "nb-hooked", cwd=home, expect=None)

    said = " ".join((again.stdout + again.stderr).split())
    assert again.returncode == 1, said
    assert (
        "nb-hooked is not installed: no apm.yml dependency or local bundle has that name." in said
    ), said
    assert "Invalid package format" not in said, said
    assert _state(home) == before
