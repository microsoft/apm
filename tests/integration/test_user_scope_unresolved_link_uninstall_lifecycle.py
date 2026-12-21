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
CELL: OP=uninstall SRC=local-bundle PRIM=hook SCOPE=user TGT={copilot, claude}
ROOT=relocated outside HOME (COPILOT_HOME, CLAUDE_CONFIG_DIR) LINK=loop|dangling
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

_NAME = "nb-hooked"  # --as keeps the bundle route on every target (pgm-t6 pin, QL)
_REMOVED = "Removed hooks from local bundle 'nb-hooked'"


def _world(
    tmp_path: Path, apm_binary_path: Path, target: str = "copilot"
) -> tuple[ReplayWorld, Path]:
    """A user scope targeting *target*, and a packed hooks-only bundle nb-hooked."""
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
        {"name": "me", "version": "1.0.0", "targets": [target]},
        world.isolated.config_root / "apm.yml",
    )
    return world, source / "dist" / "nb-hooked-1.0.0"


def _state(home: Path, *extra: Path) -> dict[str, bytes | str]:
    """Every file under HOME and *extra* (links by their pointer), the transient caches aside."""
    transient = (home / ".apm" / "apm_modules", home / ".cache")
    found: dict[str, bytes | str] = {}
    for path in sorted(p for root in (home, *extra) for p in root.rglob("*")):
        if any(path.is_relative_to(root) for root in transient):
            continue
        rel = path.relative_to(home).as_posix() if path.is_relative_to(home) else str(path)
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
    world.apm("install", "-g", "--as", _NAME, str(bundle), cwd=home)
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
        f"Refusing to remove through the link {link} -> {os.readlink(link)}: it "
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
    world.apm("install", "-g", "--as", _NAME, str(bundle), cwd=home)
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
    world.apm("install", "-g", "--as", _NAME, str(bundle), cwd=home)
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


@pytest.mark.parametrize("kind", ["loop", "dangling"])
@pytest.mark.parametrize(
    ("target", "variable"), [("copilot", "COPILOT_HOME"), ("claude", "CLAUDE_CONFIG_DIR")]
)
def test_uninstall_g_refuses_an_unresolved_hooks_link_under_a_relocated_root(
    tmp_path: Path, apm_binary_path: Path, target: str, variable: str, kind: str
) -> None:
    """The harness root is relocated to an absolute folder outside HOME: its hooks link,
    looping or dangling, is judged like one under HOME, before any change."""
    world, bundle = _world(tmp_path, apm_binary_path, target)
    home = world.isolated.home
    root = tmp_path / "relocated" / target
    folder = tmp_path / "relocated" / "dotfiles-hooks"
    folder.mkdir(parents=True)
    root.mkdir(parents=True)
    world.env[variable] = str(root)
    link = root / "hooks"
    os.symlink(folder, link, target_is_directory=True)
    world.apm("install", "-g", "--as", _NAME, str(bundle), cwd=home)
    assert [p for p in folder.rglob("*") if p.is_file()], "install -g wrote nothing through it"
    link.unlink()
    os.symlink("hooks" if kind == "loop" else str(tmp_path / "relocated" / "gone"), link)
    lock = world.isolated.config_root / "apm.lock.yaml"
    before = _state(home, root.parent)

    refused = world.apm("uninstall", "-g", str(bundle), cwd=home, expect=None)

    said = " ".join((refused.stdout + refused.stderr).split())
    why = "it is a symlink loop" if kind == "loop" else "its target does not exist"
    assert refused.returncode == 1, said
    assert f"Refusing to remove through the link {link} -> {os.readlink(link)}" in said, said
    assert f"it resolves nowhere ({why})" in said and "No APM writes were made." in said, said
    assert _REMOVED not in said, said
    assert _state(home, root.parent) == before
    assert "nb-hooked" in lock.read_text(encoding="utf-8")

    link.unlink()
    os.symlink(folder, link, target_is_directory=True)
    removed = world.apm("uninstall", "-g", str(bundle), cwd=home, expect=None)
    removed_said = " ".join((removed.stdout + removed.stderr).split())
    assert removed.returncode == 0 and _REMOVED in removed_said, removed_said
    assert [p for p in folder.rglob("*") if p.is_file()] == [], removed_said
    assert "nb-hooked" not in lock.read_text(encoding="utf-8"), removed_said


@pytest.mark.parametrize("via", ["path", "name"])
@pytest.mark.parametrize(
    ("target", "variable"),
    [("copilot", None), ("copilot", "COPILOT_HOME"), ("claude", "CLAUDE_CONFIG_DIR")],
    ids=["copilot-default", "copilot-relocated", "claude-relocated"],
)
def test_uninstall_g_names_an_unsearchable_hooks_root_as_itself(
    tmp_path: Path, apm_binary_path: Path, target: str, variable: str | None, via: str
) -> None:
    """The folder holding the hooks link loses search permission after install -g: the
    uninstall refuses before any change, naming the link and the permission error, never
    "not installed" (the lock still names the bundle) nor a raw errno line."""
    if os.geteuid() == 0:
        pytest.skip("chmod 000 is not enforced for root")
    world, bundle = _world(tmp_path, apm_binary_path, target)
    home = world.isolated.home
    if variable is None:
        root = home / f".{target}"
    else:
        root = tmp_path / "relocated" / target
        world.env[variable] = str(root)
    root.mkdir(parents=True)
    folder = home / "dotfiles" / "hooks"
    folder.mkdir(parents=True)
    link = root / "hooks"
    os.symlink(folder, link, target_is_directory=True)
    world.apm("install", "-g", "--as", _NAME, str(bundle), cwd=home)
    lock = world.isolated.config_root / "apm.lock.yaml"
    before = _state(home, root)
    root.chmod(0)
    try:
        refused = world.apm(
            "uninstall", "-g", str(bundle) if via == "path" else "nb-hooked", cwd=home, expect=None
        )
    finally:
        root.chmod(0o755)

    said = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode == 1, said
    assert (
        f"Refusing to remove through the link {link}: it cannot be followed (EACCES: "
        "Permission denied). Make its target reachable, then retry. No APM writes were made."
        in said
    ), said
    assert "is not installed" not in said and "[Errno" not in said, said
    assert _REMOVED not in said, said
    assert _state(home, root) == before
    assert "nb-hooked" in lock.read_text(encoding="utf-8")


def _claude_plugin_bundle(world: ReplayWorld, name: str) -> Path:
    """A hooks-only claude-plugin bundle *name* (Cloud A's world): two skills and a
    SessionStart hook running ${CLAUDE_PLUGIN_ROOT}/scripts/start.sh."""
    source = world.isolated.package_root / name
    for skill in ("s", "t"):
        write(
            source / ".apm" / "skills" / skill / "SKILL.md",
            f"---\nname: {skill}\ndescription: d\n---\nS.\n",
        )
    write(source / "scripts" / "start.sh", "#!/bin/sh\necho hi\n")
    hook = {"type": "command", "command": "${CLAUDE_PLUGIN_ROOT}/scripts/start.sh"}
    write(
        source / ".apm" / "hooks" / "start.json",
        json.dumps({"hooks": {"SessionStart": [{"hooks": [hook]}]}}) + "\n",
    )
    write(
        source / "apm.yml",
        f"name: {name}\nversion: 1.0.0\nlicense: MIT\ndescription: d\ntargets: [claude]\n"
        "dependencies:\n  apm: []\n",
    )
    world.apm("install", "--no-policy", cwd=source)
    world.apm("pack", "--format", "claude-plugin", "-o", "dist", cwd=source)
    return source / "dist" / f"{name}-1.0.0"


_ROOT_VARS = {"copilot": "COPILOT_HOME", "claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME"}


def _linked_hooks_world(tmp_path: Path, apm_binary_path: Path, target: str, relocated: bool):
    """Cloud A's world: the target's user root (relocated outside HOME, or the default),
    its hooks folder a link to a dotfiles folder under HOME made before install -g of the
    claude-plugin bundle nb-hooked."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = world.isolated.home
    dump_yaml(
        {"name": "user", "version": "1.0.0", "targets": ["claude", "copilot", "codex"]},
        world.isolated.config_root / "apm.yml",
    )
    if relocated:
        root = tmp_path / "elsewhere" / f"{target}-root"
        world.env[_ROOT_VARS[target]] = str(root)
    else:
        root = home / f".{target}"
    root.mkdir(parents=True)
    folder = home / "dotfiles" / f"{target}-hooks"
    folder.mkdir(parents=True)
    os.symlink(folder, root / "hooks", target_is_directory=True)
    bundle = _claude_plugin_bundle(world, "nb-hooked")
    world.apm("install", "-g", "--as", _NAME, "--target", target, str(bundle), cwd=home)
    assert any(p.name == "start.sh" for p in folder.rglob("*")), "nothing written through it"
    return world, home, root, folder


def _relocated_claude_world(tmp_path: Path, apm_binary_path: Path):
    return _linked_hooks_world(tmp_path, apm_binary_path, "claude", True)


@pytest.mark.parametrize("kind", ["loop", "dangling", "unsearchable"])
@pytest.mark.parametrize("relocated", [False, True], ids=["default", "relocated"])
@pytest.mark.parametrize("target", sorted(_ROOT_VARS))
def test_uninstall_g_by_name_refuses_an_unfollowable_hooks_link(
    tmp_path: Path, apm_binary_path: Path, target: str, relocated: bool, kind: str
) -> None:
    """Cloud A's matrix: whatever the lockfile records (the script may sit at its resolved
    dotfiles path), `uninstall -g nb-hooked` judges the hooks link its hook entries run
    through and refuses before any change with one absolute-path line naming that link."""
    if kind == "unsearchable" and os.geteuid() == 0:
        pytest.skip("chmod 000 is not enforced for root")
    world, home, root, _folder = _linked_hooks_world(tmp_path, apm_binary_path, target, relocated)
    link = root / "hooks"
    if kind != "unsearchable":
        link.unlink()
        os.symlink("hooks" if kind == "loop" else str(home / "dotfiles" / "gone"), link)
    lock = world.isolated.config_root / "apm.lock.yaml"
    before = _state(home, root)
    if kind == "unsearchable":
        root.chmod(0)
    try:
        refused = world.apm("uninstall", "-g", "nb-hooked", cwd=home, expect=None)
    finally:
        root.chmod(0o755)

    said = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode == 1, said
    if kind == "unsearchable":
        expected = (
            f"Refusing to remove through the link {link}: it cannot be followed (EACCES: "
            "Permission denied). Make its target reachable, then retry."
        )
    else:
        why = "it is a symlink loop" if kind == "loop" else "its target does not exist"
        expected = (
            f"Refusing to remove through the link {link} -> {os.readlink(link)}: it "
            f"resolves nowhere ({why}). Point it at the directory it named when APM "
            "installed through it, then retry."
        )
    assert f"{expected} No APM writes were made." in said, said
    assert said.count("Refusing to remove through the link") == 1, said
    assert "is not installed" not in said and "[Errno" not in said, said
    assert _REMOVED not in said, said
    assert _state(home, root) == before
    assert "nb-hooked" in lock.read_text(encoding="utf-8")


def test_a_broken_claude_hooks_link_never_blocks_another_bundle(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Two bundles: A's hooks sit behind the relocated Claude hooks link (now a loop), B
    is copilot-only. `uninstall -g B` removes B and leaves A byte-identical; `uninstall -g
    A` still refuses."""
    world, home, root, _folder = _relocated_claude_world(tmp_path, apm_binary_path)
    b_world_bundle = _claude_plugin_bundle(world, "nb-other")
    (home / ".copilot").mkdir(exist_ok=True)
    world.apm(
        "install", "-g", "--as", "nb-other", "--target", "copilot", str(b_world_bundle), cwd=home
    )
    link = root / "hooks"
    link.unlink()
    os.symlink("hooks", link)
    a_files = {k: v for k, v in _state(home, root).items() if "nb-hooked" in k or str(root) in k}

    removed = world.apm("uninstall", "-g", "nb-other", cwd=home, expect=None)

    said = " ".join((removed.stdout + removed.stderr).split())
    assert removed.returncode == 0, said
    assert "Removed hooks from local bundle 'nb-other'" in said, said
    after = _state(home, root)
    assert {k: v for k, v in after.items() if k in a_files} == a_files
    lock = (world.isolated.config_root / "apm.lock.yaml").read_text(encoding="utf-8")
    assert "nb-hooked" in lock, lock
    refused = world.apm("uninstall", "-g", "nb-hooked", cwd=home, expect=None)
    assert refused.returncode == 1, refused.stdout + refused.stderr
    assert f"Refusing to remove through the link {link} -> hooks" in " ".join(
        (refused.stdout + refused.stderr).split()
    )


# --- review folds on #7326 (traced against pgm-t3/7285 6548fcfb) ------------------------


def _command_only_claude_bundle(world: ReplayWorld, name: str) -> Path:
    """A claude-plugin bundle whose one hook runs a bare command: no script, no hooks folder."""
    source = world.isolated.package_root / name
    write(source / ".apm" / "skills" / "s" / "SKILL.md", "---\nname: s\ndescription: d\n---\nS.\n")
    hook = {"type": "command", "command": "echo guard"}
    write(
        source / ".apm" / "hooks" / "guard.json",
        json.dumps({"hooks": {"SessionStart": [{"hooks": [hook]}]}}) + "\n",
    )
    write(
        source / "apm.yml",
        f"name: {name}\nversion: 1.0.0\nlicense: MIT\ndescription: d\ntargets: [claude]\n"
        "dependencies:\n  apm: []\n",
    )
    world.apm("install", "--no-policy", cwd=source)
    world.apm("pack", "--format", "claude-plugin", "-o", "dist", cwd=source)
    return source / "dist" / f"{name}-1.0.0"


def test_uninstall_g_of_a_bundle_named_twice_removes_it_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The same bundle path given twice selects one bundle: the same result as once."""
    world, bundle = _world(tmp_path, apm_binary_path)
    home = world.isolated.home
    (home / ".copilot").mkdir()
    world.apm("install", "-g", "--as", _NAME, str(bundle), cwd=home)

    removed = world.apm("uninstall", "-g", str(bundle), str(bundle), cwd=home, expect=None)

    said = " ".join((removed.stdout + removed.stderr).split())
    assert removed.returncode == 0, said
    assert said.count(_REMOVED) == 1, said
    assert "cannot be uninstalled with other packages" not in said, said
    lock = (world.isolated.config_root / "apm.lock.yaml").read_text(encoding="utf-8")
    assert "nb-hooked" not in lock, lock


@pytest.mark.parametrize("kind", ["dangling", "unsearchable"])
def test_uninstall_g_of_a_command_only_bundle_ignores_a_broken_hooks_link(
    tmp_path: Path, apm_binary_path: Path, kind: str
) -> None:
    """A Claude bundle whose hooks only run commands never writes through ~/.claude/hooks:
    a dangling or unsearchable link there does not stop its uninstall, its settings
    entry is removed, and the link is left alone."""
    if kind == "unsearchable" and (os.name != "posix" or os.geteuid() == 0):
        pytest.skip("chmod 000 binds non-root")
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = world.isolated.home
    dump_yaml(
        {"name": "user", "version": "1.0.0", "targets": ["claude"]},
        world.isolated.config_root / "apm.yml",
    )
    (home / ".claude").mkdir()
    bundle = _command_only_claude_bundle(world, "nb-cmd")
    world.apm("install", "-g", "--as", "nb-cmd", "--target", "claude", str(bundle), cwd=home)
    settings = home / ".claude" / "settings.json"
    assert "echo guard" in settings.read_text(encoding="utf-8")
    link = home / ".claude" / "hooks"
    locked = home / "dotfiles"
    if kind == "unsearchable":
        (locked / "gone").mkdir(parents=True)
        locked.chmod(0)
    os.symlink(home / "dotfiles" / "gone", link)
    try:
        removed = world.apm("uninstall", "-g", "nb-cmd", cwd=home, expect=None)
    finally:
        if kind == "unsearchable":
            locked.chmod(0o755)

    said = " ".join((removed.stdout + removed.stderr).split())
    assert removed.returncode == 0, said
    assert "Refusing to remove through the link" not in said, said
    assert "Removed hooks from local bundle 'nb-cmd'" in said, said
    assert not settings.exists() or "echo guard" not in settings.read_text(encoding="utf-8")
    assert link.is_symlink() and os.readlink(link) == str(home / "dotfiles" / "gone")


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="chmod 000 binds non-root")
def test_uninstall_g_never_reports_success_with_hooks_left_behind_an_unsearchable_root(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A bundle with Claude and Copilot hooks, ~/.claude unsearchable: the uninstall
    refuses before any change and names the root, never "Removed" with Claude's hooks
    still in place (I7); the lock still matches disk (I1)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = world.isolated.home
    dump_yaml(
        {"name": "user", "version": "1.0.0", "targets": ["claude", "copilot"]},
        world.isolated.config_root / "apm.yml",
    )
    claude = home / ".claude"
    claude.mkdir()
    (home / ".copilot").mkdir()
    bundle = _claude_plugin_bundle(world, "nb-two")
    world.apm(
        "install", "-g", "--as", "nb-two", "--target", "claude,copilot", str(bundle), cwd=home
    )
    assert "start.sh" in (claude / "settings.json").read_text(encoding="utf-8")
    lock = world.isolated.config_root / "apm.lock.yaml"
    before = _state(home)
    claude.chmod(0)
    try:
        refused = world.apm("uninstall", "-g", "nb-two", cwd=home, expect=None)
    finally:
        claude.chmod(0o755)

    said = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode == 1, said
    assert "Removed hooks from local bundle 'nb-two'" not in said, said
    assert str(claude) in said and "No APM writes were made." in said, said
    assert _state(home) == before
    assert "nb-two" in lock.read_text(encoding="utf-8")


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="chmod 000 binds non-root")
def test_uninstall_g_of_a_bundle_with_nothing_behind_an_unsearchable_hooks_folder_cleans_it(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control for the refusal above: ~/.claude/hooks links into a folder -g cannot
    search, and the bundle was installed for Copilot only. Nothing it recorded sits
    behind that folder, so the uninstall removes its hooks, drops its record and adds
    no line about the folder (I7, I9); the link is left alone."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = world.isolated.home
    dump_yaml(
        {"name": "user", "version": "1.0.0", "targets": ["claude", "copilot"]},
        world.isolated.config_root / "apm.yml",
    )
    claude = home / ".claude"
    claude.mkdir()
    locked = home / "locked"
    (locked / "hooks").mkdir(parents=True)
    os.symlink(locked / "hooks", claude / "hooks", target_is_directory=True)
    copilot = home / ".copilot"
    copilot.mkdir()
    bundle = _claude_plugin_bundle(world, "nb-copilot")
    world.apm("install", "-g", "--as", "nb-copilot", "--target", "copilot", str(bundle), cwd=home)
    lock = world.isolated.config_root / "apm.lock.yaml"
    assert "start.sh" in lock.read_text(encoding="utf-8")
    assert any(p.name == "start.sh" for p in copilot.rglob("*"))
    locked.chmod(0)
    try:
        removed = world.apm("uninstall", "-g", "nb-copilot", cwd=home, expect=None)
    finally:
        locked.chmod(0o755)

    said = " ".join((removed.stdout + removed.stderr).split())
    assert removed.returncode == 0, said
    assert "Removed hooks from local bundle 'nb-copilot'" in said, said
    assert "cannot search" not in said and str(claude) not in said, said
    assert not any(p.name == "start.sh" for p in copilot.rglob("*"))
    assert "start.sh" not in lock.read_text(encoding="utf-8")
    assert os.readlink(claude / "hooks") == str(locked / "hooks")


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="chmod 000 binds non-root")
def test_uninstall_g_refuses_a_command_only_bundle_whose_root_cannot_be_searched(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """~/.claude itself unsearchable: the hook records of a command-only bundle sit in
    it, so the uninstall cannot rule its entries out and refuses before any change,
    naming the root, never a raw errno or a half-done success (I7, I1)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = world.isolated.home
    dump_yaml(
        {"name": "user", "version": "1.0.0", "targets": ["claude"]},
        world.isolated.config_root / "apm.yml",
    )
    claude = home / ".claude"
    claude.mkdir()
    bundle = _command_only_claude_bundle(world, "nb-cmd")
    world.apm("install", "-g", "--as", "nb-cmd", "--target", "claude", str(bundle), cwd=home)
    assert "echo guard" in (claude / "settings.json").read_text(encoding="utf-8")
    assert "nb-cmd" in (claude / "apm-hooks.json").read_text(encoding="utf-8")
    before = _state(home)
    claude.chmod(0)
    try:
        refused = world.apm("uninstall", "-g", "nb-cmd", cwd=home, expect=None)
    finally:
        claude.chmod(0o755)

    said = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode == 1, said
    assert str(claude) in said and "No APM writes were made." in said, said
    assert "Make its target reachable, then retry." in said, said
    assert "[Errno" not in said and "Removed hooks" not in said, said
    assert _state(home) == before
    assert "echo guard" in (claude / "settings.json").read_text(encoding="utf-8")

    # The printed fix, run as written: the root is reachable again, then the same uninstall.
    retried = world.apm("uninstall", "-g", "nb-cmd", cwd=home, expect=None)
    said = " ".join((retried.stdout + retried.stderr).split())
    assert retried.returncode == 0, said
    assert "Removed hooks from local bundle 'nb-cmd'" in said, said
    settings = claude / "settings.json"
    assert not settings.exists() or "echo guard" not in settings.read_text(encoding="utf-8")
    sidecar = claude / "apm-hooks.json"
    assert not sidecar.exists() or "nb-cmd" not in sidecar.read_text(encoding="utf-8")
