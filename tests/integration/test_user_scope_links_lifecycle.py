"""User scope follows the links a user owns in their harness roots (#5578).

PROMISE: P-LAW-ownership.preserve_unowned -- at user scope (``apm install -g``)
a dotfiles-managed harness root (``~/.claude``, ``~/.cursor``) or merged hook
config (``~/.claude/settings.json``) that the user linked is followed: install,
reinstall and uninstall read and write through it and the link stays a link to
the same place; APM never replaces a link with a regular file and never deletes
a link's target. At project scope a committed link stays refused with a named
message and no write (source: #5578 apm-scope:v1 record; LINK POLICY R45/A2/S113).
CELL: OP=install|uninstall SRC=local PRIM=hook(merged) SCOPE=user TGT=claude|cursor
LINK=harness-dir|config-file|broken-config
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
from pathlib import Path

import pytest

from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, write

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink"),
    pytest.mark.promise(
        "P-LAW-links.scope_policy",
        "P-LAW-ownership.preserve_unowned",
        "P-INV-I1",
        "P-INV-I2",
        "P-INV-I5",
        "P-INV-I7",
    ),
]

# The record names Claude and Cursor; both merge hooks into one shared config.
_LINKED_TARGETS = ("claude", "cursor")
# An enforcing org policy for cells that run with policy on (it denies nothing they install).
_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny: ['acme/never-installed']\n"
)


def _hook_package(root: Path) -> None:
    write(root / "apm.yml", "name: p\nversion: 1.0.0\n")
    hooks = {
        "PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": "bash ./scripts/p.sh"}]}
        ]
    }
    write(root / ".apm" / "hooks" / "p.json", json.dumps({"hooks": hooks}))
    write(root / ".apm" / "hooks" / "scripts" / "p.sh", "#!/bin/bash\nexit 0\n")


def _user_world(tmp_path: Path, apm_binary_path: Path, target: str) -> tuple[ReplayWorld, Path]:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    package = world.isolated.package_root / "p"
    _hook_package(package)
    dump_yaml(
        {
            "name": "user",
            "version": "1.0.0",
            "targets": [target],
            "dependencies": {"apm": [str(package)]},
            "executables": {"allow": {str(package): {"hooks": True}}},
        },
        world.isolated.config_root / "apm.yml",
    )
    return world, package


def _home_state(home: Path) -> dict[str, bytes]:
    """Durable state under HOME: the user manifest, the lockfile and deployed files."""
    transient = (home / ".apm" / "apm_modules", home / ".cache")
    return {
        path.relative_to(home).as_posix(): path.read_bytes()
        for path in sorted(home.rglob("*"))
        if path.is_file()
        and not path.is_symlink()
        and path.name != ".apm-lifecycle.lock"
        and not any(path.is_relative_to(root) for root in transient)
    }


def _assert_logical_lock_rows(world: ReplayWorld) -> None:
    """R45 lock integrity: every -g row names the configured path, never the link target."""
    lock = world.isolated.config_root / "apm.lock.yaml"
    data = (load_yaml(lock) or {}) if lock.exists() else {}
    rows = [*(data.get("local_deployed_files") or [])]
    for dependency in data.get("dependencies") or []:
        rows += dependency.get("deployed_files") or []
    rows += [entry.get("value", "") for entry in data.get("deployments") or []]
    bad = [row for row in rows if row.startswith("/") or "dotfiles" in row]
    assert not bad, bad


def _root(target: str) -> str:
    return KNOWN_TARGETS[target].for_scope(user_scope=True).root_dir


def _config(target: str) -> str:
    return _MERGE_HOOK_TARGETS[target].config_filename


@pytest.mark.parametrize("target", _LINKED_TARGETS)
def test_user_scope_writes_through_a_linked_harness_root(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """install, reinstall and uninstall -g go through a linked ~/.<harness>; the link stays."""
    world, package = _user_world(tmp_path, apm_binary_path, target)
    home = world.isolated.home
    real = home / "dotfiles" / target
    real.mkdir(parents=True)
    link = home / _root(target)
    link.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(real, link, target_is_directory=True)
    pointer = os.readlink(link)

    world.apm("install", "-g", cwd=home)

    assert link.is_symlink() and os.readlink(link) == pointer
    assert "p.sh" in (real / _config(target)).read_text(encoding="utf-8")
    before = (real / _config(target)).read_bytes()
    world.apm("install", "-g", cwd=home)  # I2: converged, still through the link
    _assert_logical_lock_rows(world)
    assert link.is_symlink() and os.readlink(link) == pointer
    assert (real / _config(target)).read_bytes() == before

    removed = world.apm("uninstall", "-g", str(package), cwd=home)

    assert link.is_symlink() and os.readlink(link) == pointer and real.is_dir()
    config = real / _config(target)
    # APM created the config through the user's link: emptied, it goes, unnamed (R158).
    text = " ".join((removed.stdout + removed.stderr).split())
    assert not config.exists(), text
    assert "Kept " not in text, text


@pytest.mark.parametrize("target", _LINKED_TARGETS)
def test_user_scope_writes_through_a_linked_hook_config(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """A stow-style linked config is merged in place: the link stays and its target gets the hook."""
    world, package = _user_world(tmp_path, apm_binary_path, target)
    home = world.isolated.home
    dotfiles = home / "dotfiles"
    dotfiles.mkdir()
    real = dotfiles / _config(target)
    real.write_text("{}\n", encoding="utf-8")
    link = home / _root(target) / _config(target)
    link.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(real, link)
    pointer = os.readlink(link)

    world.apm("install", "-g", cwd=home)
    _assert_logical_lock_rows(world)

    assert link.is_symlink() and os.readlink(link) == pointer
    assert "p.sh" in real.read_text(encoding="utf-8")
    world.apm("install", "-g", cwd=home)
    _assert_logical_lock_rows(world)
    assert link.is_symlink() and os.readlink(link) == pointer
    # I3 (#5662 review): the user-scope audit reads the config through the link,
    # as install wrote it, so a converged install is clean (no unintegrated drift).
    world.audit_clean(cwd=world.isolated.config_root)
    assert link.is_symlink() and os.readlink(link) == pointer

    world.apm("uninstall", "-g", str(package), cwd=home)

    assert link.is_symlink() and os.readlink(link) == pointer
    assert real.is_file() and "p.sh" not in real.read_text(encoding="utf-8")


@pytest.mark.parametrize("kind", ["dangling", "directory", "loop"])
def test_user_scope_never_replaces_an_unusable_config_link(
    tmp_path: Path, apm_binary_path: Path, kind: str
) -> None:
    """A -g config link APM cannot write through is named and left alone, never replaced."""
    world, _ = _user_world(tmp_path, apm_binary_path, "claude")
    home = world.isolated.home
    link = home / ".claude" / "settings.json"
    link.parent.mkdir(parents=True, exist_ok=True)
    if kind == "dangling":
        os.symlink(home / "missing.json", link)
    elif kind == "directory":
        (home / "a-dir").mkdir()
        os.symlink(home / "a-dir", link)
    else:
        os.symlink(link, link)
    pointer = os.readlink(link)
    before = _home_state(home)

    result = world.apm("install", "-g", cwd=home, expect=None)

    # I7: refused before any write; the link, the user manifest, the lockfile
    # and every deployed file are exactly as they were.
    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, text
    assert link.is_symlink() and os.readlink(link) == pointer
    assert _home_state(home) == before, text
    if kind == "loop":  # named once, as a loop, with the way out (#5648, R81a)
        refusal = (
            f"Refusing deployment through a symlinked path component: .claude/settings.json -> {pointer}. "
            "It is a symlink loop: point it at a real directory or file, or remove it, "
            "then retry."
        )
        assert text.count(refusal) == 1, text
        return
    assert f".claude/settings.json -> {pointer}" in text, text
    assert "Point the link at a regular file or remove it, then retry." in text, text


def test_user_scope_refusal_creates_no_other_target_root(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5654 review: explicit -g targets [claude, cursor] with ~/.claude missing and a
    dangling ~/.cursor link: the refusal of the link comes before any root is created,
    so ~/.claude is not left behind and HOME is unchanged."""
    world, _ = _user_world(tmp_path, apm_binary_path, "claude")
    manifest = world.isolated.config_root / "apm.yml"
    data = load_yaml(manifest)
    data["targets"] = ["claude", "cursor"]
    dump_yaml(data, manifest)
    home = world.isolated.home
    claude, cursor = home / _root("claude"), home / _root("cursor")
    assert not os.path.lexists(claude)
    os.symlink(home / "missing-cursor", cursor, target_is_directory=True)
    pointer, before = os.readlink(cursor), _home_state(home)

    result = world.apm("install", "-g", cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, text
    assert not os.path.lexists(claude), "a target root was created before the refusal"
    assert cursor.is_symlink() and os.readlink(cursor) == pointer
    assert (
        text.count(f"Refusing deployment through a symlinked path component: {_root('cursor')}")
        == 1
    ), text
    assert _home_state(home) == before, text


def _home_project(
    tmp_path: Path, apm_binary_path: Path, *, link_config: bool = True
) -> tuple[ReplayWorld, Path, Path, Path]:
    """A project rooted at HOME (no -g) whose installed settings.json is then linked."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = world.isolated.home
    package = world.isolated.package_root / "p"
    _hook_package(package)
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": [str(package)]},
            "executables": {"allow": {str(package): {"hooks": True}}},
        },
        home / "apm.yml",
    )
    world.apm("install", cwd=home)
    if not link_config:
        return world, package, home / ".claude" / "settings.json", home / "dotfiles"
    link = home / ".claude" / "settings.json"
    real = home / "dotfiles" / "settings.json"
    real.parent.mkdir()
    link.rename(real)
    link.symlink_to(real)
    return world, package, link, real


@pytest.mark.parametrize(
    ("op", "code"),
    [
        ("install", 1),
        ("uninstall", 1),
        ("prune", 1),
        ("update", 0),
    ],
)
def test_home_rooted_project_refuses_a_linked_config(
    tmp_path: Path, apm_binary_path: Path, op: str, code: int
) -> None:
    """A HOME-rooted project is project scope: every command refuses the link alike (#5587).

    install, uninstall and prune refuse with exit 1 and name the link and its
    target; prune refuses before any change. update has nothing to merge and
    writes nothing. The link, its target and the durable state stay
    byte-for-byte.
    """
    world, package, link, real = _home_project(tmp_path, apm_binary_path)
    home = world.isolated.home
    if op == "prune":
        dump_yaml({"name": "proj", "version": "1.0.0", "targets": ["claude"]}, home / "apm.yml")
    pointer, kept, before = os.readlink(link), real.read_bytes(), _home_state(home)
    argv = ("uninstall", str(package)) if op == "uninstall" else (op,)

    result = world.apm(*argv, cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == code, text
    assert link.is_symlink() and os.readlink(link) == pointer
    assert real.read_bytes() == kept
    if code:
        assert f".claude/settings.json -> {pointer}" in text, text
    if op == "prune":
        line = f"[!] Refusing to rewrite a linked hook config: .claude/settings.json -> {pointer}"
        assert line in result.stdout + result.stderr, text
    assert _home_state(home) == before, f"state changed after a refused {op}: {text}"


def test_a_prune_with_nothing_to_do_ignores_a_linked_config(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R132r (red at 2a7fed09): a clean project prunes nothing and rewrites no hook config,
    so a linked settings.json never stops it. Exit 0 as in v0.39.2, no refusal line, and
    the link, its target and the durable state stay byte-for-byte."""
    world, _package, link, real = _home_project(tmp_path, apm_binary_path)
    home = world.isolated.home
    pointer, kept, before = os.readlink(link), real.read_bytes(), _home_state(home)

    result = world.apm("prune", cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, text
    assert "Nothing to prune." in text, text
    assert "Refusing to rewrite a linked hook config" not in text, text
    assert "Prune stopped" not in text, text
    assert link.is_symlink() and os.readlink(link) == pointer
    assert real.read_bytes() == kept
    assert _home_state(home) == before, f"state changed after a no-op prune: {text}"


def test_an_orphan_prune_passes_a_linked_skills_dir_beside_a_regular_config(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5674 review (red at 90615bc8): the hook-config link preflight judges only the
    merged config and its ancestors. A linked .claude/skills next to a regular
    settings.json never stops an orphan prune, as in v0.39.2 (exit 0); the link and
    its target stay byte-for-byte and p's lock row goes."""
    world, _package, config, dotfiles = _home_project(tmp_path, apm_binary_path, link_config=False)
    home = world.isolated.home
    skills = home / ".claude" / "skills"
    if skills.exists():
        shutil.rmtree(skills)
    (dotfiles / "skills" / "mine").mkdir(parents=True)
    (dotfiles / "skills" / "mine" / "SKILL.md").write_text("mine\n", encoding="utf-8")
    skills.symlink_to(dotfiles / "skills", target_is_directory=True)
    pointer = os.readlink(skills)
    dump_yaml({"name": "proj", "version": "1.0.0", "targets": ["claude"]}, home / "apm.yml")
    assert not config.is_symlink()

    result = world.apm("prune", cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, text
    assert "Prune stopped" not in text, text
    assert "Refusing to rewrite a linked hook config" not in text, text
    assert skills.is_symlink() and os.readlink(skills) == pointer
    assert (dotfiles / "skills" / "mine" / "SKILL.md").read_text(encoding="utf-8") == "mine\n"
    lock = load_yaml(home / "apm.lock.yaml") if (home / "apm.lock.yaml").exists() else {}
    assert not (lock or {}).get("dependencies"), lock


@pytest.mark.parametrize("op", ["install-drop", "uninstall"])
@pytest.mark.parametrize("kind", ["regular", "dangling", "directory", "fifo", "loop"])
def test_home_rooted_project_cleanup_refuses_every_link_kind(
    tmp_path: Path, apm_binary_path: Path, op: str, kind: str
) -> None:
    """Cleanup at a HOME root refuses any linked config with exit 1, as merge does (#5587)."""
    world, package, link, real = _home_project(tmp_path, apm_binary_path)
    home = world.isolated.home
    link.unlink()
    if kind == "regular":
        link.symlink_to(real)
    elif kind == "dangling":
        link.symlink_to(home / "missing.json")
    elif kind == "directory":
        (home / "a-dir").mkdir()
        link.symlink_to(home / "a-dir")
    elif kind == "fifo":
        os.mkfifo(home / "pipe")
        link.symlink_to(home / "pipe")
    else:
        link.symlink_to(link)
    if op == "install-drop":
        shutil.rmtree(package / ".apm" / "hooks")
        write(package / ".apm" / "instructions" / "keep.instructions.md", "---\n---\nKeep.\n")
        argv: tuple[str, ...] = ("install",)
    else:
        argv = ("uninstall", str(package))
    pointer, kept, before = os.readlink(link), real.read_bytes(), _home_state(home)

    result = world.apm(*argv, cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, text
    assert link.is_symlink() and os.readlink(link) == pointer
    assert f".claude/settings.json -> {pointer}" in text, text
    assert real.read_bytes() == kept
    assert _home_state(home) == before, f"state changed after a refused {op}: {text}"


def test_user_scope_twin_writes_through_the_same_link(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The -g twin of the HOME-root cells: install, update and uninstall write through."""
    world, package = _user_world(tmp_path, apm_binary_path, "claude")
    home = world.isolated.home
    link = home / ".claude" / "settings.json"
    real = home / "dotfiles" / "settings.json"
    real.parent.mkdir()
    real.write_text("{}\n", encoding="utf-8")
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(real)
    pointer = os.readlink(link)

    for argv in (("install", "-g"), ("update", "-g")):
        world.apm(*argv, cwd=home)
        _assert_logical_lock_rows(world)
        assert link.is_symlink() and os.readlink(link) == pointer
        assert "p.sh" in real.read_text(encoding="utf-8")
    world.apm("uninstall", "-g", str(package), cwd=home)

    assert link.is_symlink() and os.readlink(link) == pointer
    assert real.is_file() and "p.sh" not in real.read_text(encoding="utf-8")


def test_user_scope_writes_through_a_linked_user_manifest(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """apm.yml is user-authored: install -g PKG writes it in place through the link (R105 amended).

    The v0.39.2 contract at every scope: the link stays the same link and its
    target gains the dependency; the link is never replaced.
    """
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = world.isolated.home
    package = world.isolated.package_root / "p"
    write(package / "apm.yml", "name: p\nversion: 1.0.0\n")
    write(package / ".apm" / "instructions" / "keep.instructions.md", "---\n---\nKeep.\n")
    real = home / "dotfiles" / "apm.yml"
    real.parent.mkdir(parents=True)
    dump_yaml(
        {"name": "user", "version": "1.0.0", "targets": ["claude"], "dependencies": {"apm": []}},
        real,
    )
    manifest = world.isolated.config_root / "apm.yml"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.symlink_to(real)
    pointer = os.readlink(manifest)

    world.apm("install", "-g", str(package), cwd=home)
    _assert_logical_lock_rows(world)

    assert manifest.is_symlink() and os.readlink(manifest) == pointer
    assert str(package) in real.read_text(encoding="utf-8")


def test_user_scope_refuses_a_linked_user_lockfile(tmp_path: Path, apm_binary_path: Path) -> None:
    """APM's own ~/.apm/apm.lock.yaml is never written through a link (R105): exit 1, unchanged."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = world.isolated.home
    packages = []
    for name in ("a", "b"):
        package = world.isolated.package_root / name
        write(package / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
        write(package / ".apm" / "instructions" / f"{name}.instructions.md", "---\n---\nKeep.\n")
        packages.append(package)
    world.apm("install", "-g", str(packages[0]), cwd=home)
    lock = world.isolated.config_root / "apm.lock.yaml"
    real = home / "dotfiles" / "apm.lock.yaml"
    real.parent.mkdir(parents=True)
    lock.rename(real)
    lock.symlink_to(real)
    pointer, before = os.readlink(lock), _home_state(home)

    result = world.apm("install", "-g", str(packages[1]), cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, text
    assert lock.is_symlink() and os.readlink(lock) == pointer
    assert "symbolic link" in text, text
    assert _home_state(home) == before, f"state changed after a refused install: {text}"


@pytest.mark.parametrize("op", ["install-drop", "uninstall"])
def test_home_rooted_project_refuses_a_directory_settings_json(
    tmp_path: Path, apm_binary_path: Path, op: str
) -> None:
    """A directory at .claude/settings.json is refused with exit 1, named, nothing changed (R94)."""
    world, package, link, _real = _home_project(tmp_path, apm_binary_path)
    home = world.isolated.home
    link.unlink()
    link.mkdir()
    if op == "install-drop":
        shutil.rmtree(package / ".apm" / "hooks")
        write(package / ".apm" / "instructions" / "keep.instructions.md", "---\n---\nKeep.\n")
        argv: tuple[str, ...] = ("install",)
    else:
        argv = ("uninstall", str(package))
    before = _home_state(home)

    result = world.apm(*argv, cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, text
    assert link.is_dir() and not link.is_symlink()
    assert ".claude/settings.json" in text and "apm-atomic" not in text, text
    assert _home_state(home) == before, f"state changed after a refused {op}: {text}"


def _foreign(world: ReplayWorld, *paths: Path) -> None:
    """Fake another uid (65534) owning *paths* for every later command (QL R-HK matrix)."""
    spelled = {str(path) for path in paths} | {str(path.resolve()) for path in paths}
    world.env["APM_TEST_FOREIGN_OWNED"] = os.pathsep.join(sorted(spelled))


def _foreign_layout(home: Path, kind: str) -> tuple[Path, Path]:
    """Lay out one -g link whose link or target another user owns; return (link, foreign)."""
    foreign = home / "foreign"
    foreign.mkdir()
    claude = home / ".claude"
    if kind == "config-target":
        claude.mkdir()
        (foreign / "settings.json").write_text("{}\n", encoding="utf-8")
        link = claude / "settings.json"
        os.symlink(foreign / "settings.json", link)
        return link, foreign
    if kind == "harness-dir":
        (foreign / "claude").mkdir()
        os.symlink(foreign / "claude", claude, target_is_directory=True)
        return claude, foreign
    if kind == "hooks-dir":
        claude.mkdir()
        (foreign / "hooks").mkdir()
        os.symlink(foreign / "hooks", claude / "hooks", target_is_directory=True)
        return claude / "hooks", foreign
    claude.mkdir()
    (home / "dotfiles").mkdir()
    (home / "dotfiles" / "settings.json").write_text("{}\n", encoding="utf-8")
    link = claude / "settings.json"
    os.symlink(home / "dotfiles" / "settings.json", link)
    return link, link


def _tree(root: Path) -> dict[str, bytes]:
    if root.is_symlink() or root.is_file():
        return {"": Path(os.path.realpath(root)).read_bytes()}
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


_FOREIGN_KINDS = ("config-target", "harness-dir", "hooks-dir", "foreign-link")


@pytest.mark.parametrize("kind", _FOREIGN_KINDS)
def test_user_scope_install_refuses_a_link_another_user_owns(
    tmp_path: Path, apm_binary_path: Path, kind: str
) -> None:
    """-g never writes through a link whose link, target or target directory is foreign."""
    world, _ = _user_world(tmp_path, apm_binary_path, "claude")
    home = world.isolated.home
    link, foreign = _foreign_layout(home, kind)
    pointer = os.readlink(link)
    _foreign(world, foreign)
    before, owned = _home_state(home), _tree(foreign)

    result = world.apm("install", "-g", cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, text
    assert link.is_symlink() and os.readlink(link) == pointer
    assert _tree(foreign) == owned, text
    assert _home_state(home) == before, text
    assert link.name in text, text


# Hook targets that still merge a -g config under a nested user root (registry-derived).
_NESTED_USER_HOOK_TARGETS = sorted(
    name
    for name in _MERGE_HOOK_TARGETS
    if KNOWN_TARGETS[name].supports_at_user_scope("hooks")
    and "/" in (KNOWN_TARGETS[name].user_root_dir or "")
)


@pytest.mark.parametrize("legacy", [False, True], ids=["empty", "older-apm-entry"])
def test_a_foreign_link_at_a_nested_user_hook_root_is_never_written_through(
    tmp_path: Path, apm_binary_path: Path, legacy: bool
) -> None:
    """A foreign-owned -g hook config link below a nested harness root is never written
    through (R81). No hook target merges under a nested user root today
    (_NESTED_USER_HOOK_TARGETS is empty), so the cell uses Windsurf's: APM writes no
    Windsurf hooks (#6694), and retiring what an older APM wrote there must not
    follow the link either: it names the link once and leaves it."""
    assert not _NESTED_USER_HOOK_TARGETS, "a nested hook root exists: point the cell at it"
    world, _ = _user_world(tmp_path, apm_binary_path, "windsurf")
    home = world.isolated.home
    profile = KNOWN_TARGETS["windsurf"]
    rel = f"{profile.user_root_dir}/hooks.json"
    link = home / rel
    link.parent.mkdir(parents=True)
    real = home / "dotfiles" / link.name
    real.parent.mkdir()
    entry = {"matcher": "Bash", "hooks": [{"type": "command", "command": "bash ./p.sh"}]}
    real.write_text(json.dumps({"hooks": {"PreToolUse": [entry]}} if legacy else {}) + "\n")
    if legacy:  # an older APM's claim on that entry
        claim = {"PreToolUse": [{**entry, "_apm_source": "p"}]}
        write(link.parent / "apm-hooks.json", json.dumps(claim))
    os.symlink(real, link)
    pointer, content = os.readlink(link), real.read_bytes()
    _foreign(world, link)
    before = _home_state(home)

    result = world.apm("install", "-g", cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert link.is_symlink() and os.readlink(link) == pointer, text
    assert real.read_bytes() == content, text
    after = _home_state(home)
    after.pop(".apm/apm.lock.yaml", None)  # the first -g install records its lockfile
    assert after == before, text
    # Retirement is best-effort: the link is kept and named once, never skipped silently (I7).
    refusal = f"[!] Refusing to write hooks through a link you do not own: ~/{rel} -> {pointer}"
    assert text.count(refusal) == (1 if legacy else 0), text  # nothing of APM's: no line
    assert result.returncode == 0, text


@pytest.mark.parametrize("kind", _FOREIGN_KINDS)
def test_user_scope_uninstall_refuses_a_link_another_user_owns(
    tmp_path: Path, apm_binary_path: Path, kind: str
) -> None:
    """A -g uninstall never rewrites or deletes through a link that became foreign."""
    world, package = _user_world(tmp_path, apm_binary_path, "claude")
    home = world.isolated.home
    link, foreign = _foreign_layout(home, kind)
    pointer = os.readlink(link)
    world.apm("install", "-g", cwd=home)
    _foreign(world, foreign)
    owned = _tree(foreign)

    result = world.apm("uninstall", "-g", str(package), cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, text
    assert link.is_symlink() and os.readlink(link) == pointer
    assert _tree(foreign) == owned, text


def test_user_scope_never_writes_the_hook_sidecar_through_a_link(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R111: APM's ownership sidecar never goes through a link, even inside ~/.claude."""
    world, _ = _user_world(tmp_path, apm_binary_path, "claude")
    home = world.isolated.home
    keep = home / "dotfiles" / "keep.json"
    keep.parent.mkdir()
    keep.write_text('{"mine": true}\n', encoding="utf-8")
    link = home / ".claude" / "apm-hooks.json"
    link.parent.mkdir()
    os.symlink(keep, link)
    pointer = os.readlink(link)
    before = _home_state(home)

    result = world.apm("install", "-g", cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, text
    assert link.is_symlink() and os.readlink(link) == pointer
    assert _home_state(home) == before, text
    assert f"apm-hooks.json -> {pointer}" in text, text


def _passwordless_sudo() -> bool:
    if not sys.platform.startswith("linux") or shutil.which("sudo") is None:
        return False
    import subprocess

    return subprocess.run(["sudo", "-n", "true"], capture_output=True, check=False).returncode == 0


@pytest.mark.skipif(not _passwordless_sudo(), reason="needs Linux with passwordless sudo (CI)")
def test_user_scope_install_refuses_a_target_chowned_to_nobody(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R117 on a REAL foreign owner (no seam): ~/.claude/settings.json -> a file owned by nobody."""
    import subprocess

    world, _ = _user_world(tmp_path, apm_binary_path, "claude")
    home = world.isolated.home
    foreign = home / "foreign" / "settings.json"
    foreign.parent.mkdir()
    foreign.write_text("{}\n", encoding="utf-8")
    foreign.chmod(0o666)
    subprocess.run(["sudo", "-n", "chown", "nobody", str(foreign)], check=True)
    link = home / ".claude" / "settings.json"
    link.parent.mkdir()
    os.symlink(foreign, link)
    pointer = os.readlink(link)
    owner = foreign.stat().st_uid
    assert owner != os.getuid()

    result = world.apm("install", "-g", cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, text
    assert link.is_symlink() and os.readlink(link) == pointer
    assert foreign.read_text(encoding="utf-8") == "{}\n" and foreign.stat().st_uid == owner, text
    assert f".claude/settings.json -> {pointer}" in text, text


def test_home_rooted_project_noop_prune_ignores_an_unrelated_linked_config(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5602 review (R132r): a prune that removes nothing rewrites no hook config,
    so a linked one is no reason to stop: exit 0, the link, its target and the
    durable state unchanged."""
    world, _package, link, real = _home_project(tmp_path, apm_binary_path)
    home = world.isolated.home
    pointer, kept, before = os.readlink(link), real.read_bytes(), _home_state(home)

    result = world.apm("prune", cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, text
    assert link.is_symlink() and os.readlink(link) == pointer
    assert real.read_bytes() == kept
    assert "Refusing to rewrite a linked hook config" not in text, text
    assert _home_state(home) == before, f"state changed after a no-op prune: {text}"


def test_an_orphan_prune_ignores_a_linked_config_no_record_names(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5602 review: pruning an instruction-only orphan leaves alone a linked
    .claude/settings.json whose apm-hooks.json records nothing (cleanup never reads
    it): exit 0, the orphan goes, the link and its target are byte-identical."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    project = world.project
    orphan = project / "vendor" / "o"
    write(orphan / "apm.yml", "name: o\nversion: 1.0.0\n")
    write(orphan / ".apm" / "instructions" / "o.instructions.md", "---\n---\nKeep.\n")
    (project / ".claude").mkdir(exist_ok=True)
    manifest = {"name": "proj", "version": "1.0.0", "targets": ["claude"]}
    dump_yaml({**manifest, "dependencies": {"apm": ["./vendor/o"]}}, project / "apm.yml")
    world.apm("install")
    real = world.isolated.work_root / "my-settings.json"
    real.write_text('{"hooks": {}}\n', encoding="utf-8")
    link = project / ".claude" / "settings.json"
    os.symlink(real, link)
    pointer, kept = os.readlink(link), real.read_bytes()
    dump_yaml({**manifest, "dependencies": {"apm": []}}, project / "apm.yml")

    result = world.apm("prune", expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, text
    assert "Refusing to rewrite a linked hook config" not in text, text
    assert link.is_symlink() and os.readlink(link) == pointer
    assert real.read_bytes() == kept
    lock = project / "apm.lock.yaml"  # prune drops an emptied lockfile
    assert not lock.exists() or "./vendor/o" not in lock.read_text(encoding="utf-8"), text
    assert not (project / ".claude" / "rules").exists() or not list(
        (project / ".claude" / "rules").glob("o*")
    ), text


@pytest.mark.parametrize("inner", ["owned", "foreign"])
def test_user_scope_follows_a_nested_dotfiles_chain(
    tmp_path: Path, apm_binary_path: Path, inner: str
) -> None:
    """~/.claude -> dotfiles/claude with dotfiles/claude/skills -> dotfiles/skills (#5648).

    -g writes the skill through both links the user owns and keeps them; the lock
    names the configured path and is no link itself. An inner link another user
    owns stays refused (R117): exit 1, named, nothing written.
    """
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = world.isolated.home
    package = world.isolated.package_root / "s"
    write(package / "apm.yml", "name: s\nversion: 1.0.0\n")
    write(
        package / ".apm" / "skills" / "s-skill" / "SKILL.md",
        "---\nname: s-skill\ndescription: S\n---\n# S\n",
    )
    dump_yaml(
        {
            "name": "user",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": [str(package)]},
        },
        world.isolated.config_root / "apm.yml",
    )
    dotfiles = home / "dotfiles"
    (dotfiles / "claude").mkdir(parents=True)
    (dotfiles / "skills").mkdir()
    outer, nested = home / ".claude", dotfiles / "claude" / "skills"
    os.symlink(dotfiles / "claude", outer, target_is_directory=True)
    os.symlink(dotfiles / "skills", nested, target_is_directory=True)
    pointers = (os.readlink(outer), os.readlink(nested))
    if inner == "foreign":
        spelled = outer / "skills"
        world.env["APM_TEST_FOREIGN_OWNED"] = os.pathsep.join(
            sorted({str(spelled), str(nested), str(dotfiles / "skills")})
        )
    before = _home_state(home)

    result = world.apm("install", "-g", cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert (os.readlink(outer), os.readlink(nested)) == pointers
    lock = world.isolated.config_root / "apm.lock.yaml"
    if inner == "foreign":
        assert result.returncode == 1, text
        assert _home_state(home) == before, text  # nothing written, checked first
        assert not any((dotfiles / "skills").iterdir()), "wrote through a foreign link"
        refusal = (
            f"Refusing deployment through a symlinked path component: .claude/skills -> {pointers[1]}. "
            "Replace the symlink with a regular directory or remove it, then retry."
        )
        assert text.count(refusal) == 1, text  # R81 / I9: the refused link, named once
        assert "Unsafe skill destination" not in text, text
        return
    assert result.returncode == 0, text
    assert (dotfiles / "skills" / "s-skill" / "SKILL.md").is_file(), text
    assert lock.is_file() and not lock.is_symlink()
    _assert_logical_lock_rows(world)
    # #5598 review: the -g audit reads the skill through both links, as install wrote it.
    state = _home_state(home)
    audit = world.apm("audit", "--ci", cwd=world.isolated.config_root, expect=None)
    audit_text = " ".join((audit.stdout + audit.stderr).split())
    assert audit.returncode == 0, audit_text
    assert "unintegrated" not in audit_text, audit_text
    assert _home_state(home) == state, "audit wrote"


def _tree_bytes(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


@pytest.mark.parametrize("destination", ["package-source", "apm-modules", "apm-cache"])
@pytest.mark.parametrize("kind", ["hooks", "skills"])
def test_user_scope_refuses_an_inner_link_into_a_package_or_apm_tree(
    tmp_path: Path, apm_binary_path: Path, kind: str, destination: str
) -> None:
    """#5648 (RT-HK, v0.39.2 parity): a user-owned ~/.claude/<kind> link that resolves
    into a package's source, an apm_modules tree or APM's cache is never written
    through: exit 1, the link named once with the standard refusal, nothing written,
    the link unchanged. A dotfiles link outside them stays written through (above)."""
    world, package = _user_world(tmp_path, apm_binary_path, "claude")
    write(
        package / ".apm" / "skills" / "s" / "SKILL.md", "---\nname: s\ndescription: S\n---\n# S\n"
    )
    home = world.isolated.home
    if destination == "package-source":
        target = package / kind
    elif destination == "apm-modules":
        target = world.isolated.config_root / "apm_modules" / "copy" / kind
    else:
        world.env["APM_CACHE_DIR"] = str(tmp_path / "apm-cache")
        target = tmp_path / "apm-cache" / "copy" / kind
    target.mkdir(parents=True)
    (home / ".claude").mkdir()
    link = home / ".claude" / kind
    os.symlink(target, link, target_is_directory=True)
    pointer = os.readlink(link)
    guarded = target.parent if destination != "package-source" else package
    before, guarded_before = _home_state(home), _tree_bytes(guarded)

    result = world.apm("install", "-g", cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, text
    assert _home_state(home) == before, text  # nothing written, checked first
    assert _tree_bytes(guarded) == guarded_before, "wrote into a package or APM tree"
    assert link.is_symlink() and os.readlink(link) == pointer
    remedy = "Replace the symlink with a regular directory or remove it, then retry."
    refusal = f"Refusing deployment through a symlinked path component: .claude/{kind} -> {pointer}. {remedy}"
    if destination == "package-source":  # R153, #7259: one message, whichever guard meets it
        refusal = (
            f"Refusing to write through the link {link} -> {pointer}. It resolves into the APM "
            f"package at {package.resolve() / 'apm.yml'}: point {link} at a directory without "
            "an apm.yml, or install at project scope (without -g)."
        )
    assert text.count(refusal) == 1, text


def test_user_scope_writes_hooks_through_an_inner_link_outside_home(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5598 thread (path_security:245): ~/.claude -> dotfiles/claude and
    ~/.claude/hooks -> a scripts dir outside HOME, both the user's: install -g
    deploys the hook script through the chain and keeps both links; the merged
    config names the configured path, and the lock is no link."""
    world, _ = _user_world(tmp_path, apm_binary_path, "claude")
    home = world.isolated.home
    # Both targets outside HOME, as in the thread: /dotfiles/claude and /scripts.
    dotfiles, scripts = tmp_path / "dotfiles" / "claude", tmp_path / "outside-scripts"
    dotfiles.mkdir(parents=True)
    scripts.mkdir()
    outer, inner = home / ".claude", dotfiles / "hooks"
    os.symlink(dotfiles, outer, target_is_directory=True)
    os.symlink(scripts, inner, target_is_directory=True)
    pointers = (os.readlink(outer), os.readlink(inner))

    result = world.apm("install", "-g", cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, text
    assert (os.readlink(outer), os.readlink(inner)) == pointers
    assert [path.name for path in scripts.rglob("p.sh")] == ["p.sh"], text
    assert "p.sh" in (dotfiles / "settings.json").read_text(encoding="utf-8")
    lock = world.isolated.config_root / "apm.lock.yaml"
    assert lock.is_file() and not lock.is_symlink()
    _assert_logical_lock_rows(world)


def test_user_scope_refuses_a_dotfiles_link_into_a_directory_holding_apm_yml(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5648, pinned for QL: a dotfiles repo that is itself an APM package (it holds an
    apm.yml) is treated as a package source, as v0.39.2 refused every such link: exit
    1, the link named once with the apm.yml found and the way out (R153), nothing
    written, the link unchanged."""
    world, _ = _user_world(tmp_path, apm_binary_path, "claude")
    home = world.isolated.home
    dotfiles = home / "dotfiles"
    (dotfiles / "claude").mkdir(parents=True)
    write(dotfiles / "apm.yml", "name: dotfiles\nversion: 1.0.0\n")
    link = home / ".claude"
    os.symlink(dotfiles / "claude", link, target_is_directory=True)
    pointer = os.readlink(link)
    before = _home_state(home)

    result = world.apm("install", "-g", cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, text
    assert _home_state(home) == before, text  # nothing written, checked first
    assert link.is_symlink() and os.readlink(link) == pointer
    assert not any((dotfiles / "claude").iterdir()), "wrote into the package"
    remedy = (
        f"Refusing to write through the link {link} -> {pointer}. It resolves into the APM "
        f"package at {dotfiles.resolve() / 'apm.yml'}: point {link} at a directory without "
        "an apm.yml, or install at project scope (without -g)."
    )
    assert text.count(remedy) == 1, text  # R153: the link, the apm.yml found, the way out

    # Step 9: the printed way out works: point .claude at a directory without an apm.yml.
    clean = home / "claude-dotfiles"
    clean.mkdir()
    link.unlink()
    os.symlink(clean, link, target_is_directory=True)
    retried = world.apm("install", "-g", cwd=home, expect=None)

    retried_text = " ".join((retried.stdout + retried.stderr).split())
    assert retried.returncode == 0, retried_text
    assert link.is_symlink() and os.readlink(link) == str(clean)
    assert "p.sh" in (clean / "settings.json").read_text(encoding="utf-8"), retried_text


@pytest.mark.parametrize("target", _LINKED_TARGETS)
def test_user_scope_keeps_the_config_inside_a_linked_root_when_its_last_hook_goes(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """R158(c) as amended by QL (RT-HK s5598g): with ~/.claude -> dotfiles/claude,
    uninstalling the last hook package removes the emptied config APM's own record
    shows it created, as without the link, and names nothing; the link and the user's
    own dotfiles bytes are intact."""
    world, package = _user_world(tmp_path, apm_binary_path, target)
    home = world.isolated.home
    dotfiles = home / "dotfiles" / target
    dotfiles.mkdir(parents=True)
    write(dotfiles / "mine.md", "the user's own file\n")
    link = home / _root(target)
    os.symlink(dotfiles, link, target_is_directory=True)
    pointer = os.readlink(link)
    world.apm("install", "-g", cwd=home)
    config = dotfiles / _config(target)
    assert "p.sh" in config.read_text(encoding="utf-8"), "the hook did not deploy"

    result = world.apm("uninstall", "-g", str(package), cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, text
    assert link.is_symlink() and os.readlink(link) == pointer
    assert not config.exists(), text
    assert "Kept " not in text, text
    assert (dotfiles / "mine.md").read_text(encoding="utf-8") == "the user's own file\n"
    assert not list(dotfiles.rglob("p.sh")), "the hook script stayed"


def _kiro_hook_package(root: Path, command: str) -> None:
    write(root / "apm.yml", "name: p\nversion: 1.0.0\n")
    hooks = {
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}]
    }
    write(root / ".apm" / "hooks" / "p.json", json.dumps({"hooks": hooks}))


@pytest.mark.parametrize("linked", ["harness-dir", "hooks-dir"])
def test_user_scope_updates_a_kiro_hook_through_a_linked_root(
    tmp_path: Path, apm_binary_path: Path, linked: str
) -> None:
    """#5578 x Kiro per-file hooks: through a linked ~/.kiro (or ~/.kiro/hooks) a changed
    hook is reinstalled in place. Its collision key is the path the user spelled, which
    the lockfile records, so the managed file is APM's: updated, never skipped as unowned."""
    world, package = _user_world(tmp_path, apm_binary_path, "kiro")
    _kiro_hook_package(package, "echo kiro-v1")
    home = world.isolated.home
    root = home / _root("kiro")
    if linked == "harness-dir":
        real = home / "dotfiles" / "kiro"
        real.mkdir(parents=True)
        os.symlink(real, root, target_is_directory=True)
        hooks_real = real / "hooks"
    else:
        hooks_real = home / "dotfiles" / "kiro-hooks"
        hooks_real.mkdir(parents=True)
        root.mkdir(parents=True)
        os.symlink(hooks_real, root / "hooks", target_is_directory=True)
    link = root if linked == "harness-dir" else root / "hooks"
    pointer = os.readlink(link)
    world.apm("install", "-g", cwd=home)
    assert link.is_symlink() and os.readlink(link) == pointer, "install replaced the link"
    deployed = sorted(hooks_real.glob("*.json"))
    assert deployed and "kiro-v1" in deployed[0].read_text(encoding="utf-8"), deployed

    _kiro_hook_package(package, "echo kiro-v2")
    result = world.apm("install", "-g", cwd=home, expect=None)

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, output
    assert link.is_symlink() and os.readlink(link) == pointer, "reinstall replaced the link"
    assert sorted(hooks_real.glob("*.json")) == deployed
    text = deployed[0].read_text(encoding="utf-8")
    assert "kiro-v2" in text and "kiro-v1" not in text, output
    assert "not managed by APM" not in output and "Skipping" not in output, output
    _assert_logical_lock_rows(world)


@pytest.mark.parametrize(
    "cycle", ["root-self", "root-chain", "hooks-json-self", "codex-home-self", "codex-home-chain"]
)
def test_user_scope_refuses_a_link_cycle(tmp_path: Path, apm_binary_path: Path, cycle: str) -> None:
    """#5648 (RT-HK): a link cycle at a -g harness root or its hook config is refused with
    one line naming the link, saying it loops, with the way out: exit 1, no Traceback,
    recursion or raw errno, no hang, nothing written, links unchanged."""
    target = {"hooks-json-self": "cursor", "codex-home-self": "codex"}.get(cycle, "claude")
    target = "codex" if cycle == "codex-home-chain" else target
    world, _ = _user_world(tmp_path, apm_binary_path, target)
    home = world.isolated.home
    root = home / _root(target)
    if cycle.startswith("codex-home"):  # CODEX_HOME names the looping root (RT-HK)
        root = home / ".codex"
        world.env["CODEX_HOME"] = str(root)
    if cycle in ("root-self", "codex-home-self"):
        links = [root]
        os.symlink(root, root, target_is_directory=True)
    elif cycle in ("root-chain", "codex-home-chain"):
        links = [root, home / "a", home / "b"]
        os.symlink(home / "a", root, target_is_directory=True)
        os.symlink(home / "b", home / "a", target_is_directory=True)
        os.symlink(home / "a", home / "b", target_is_directory=True)
    else:
        root.mkdir(parents=True)
        config = root / _config(target)
        links = [config]
        os.symlink(config, config)
    pointers = [os.readlink(link) for link in links]
    before = _home_state(home)

    result = world.apm("install", "-g", cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert _home_state(home) == before, text  # nothing written, checked first
    assert [os.readlink(link) for link in links] == pointers
    assert result.returncode == 1, text
    for crash in ("Traceback", "RecursionError", "maximum recursion depth", "Errno"):
        assert crash not in text, text
    if cycle.startswith("codex-home"):
        named = ".codex"
    elif cycle.startswith("root"):
        named = _root(target)
    else:
        named = f"{_root(target)}/{_config(target)}"
    named_target = os.readlink(home / named)
    refusal = (
        f"Refusing deployment through a symlinked path component: {named} -> {named_target}. It is a symlink "
        "loop: point it at a real directory or file, or remove it, then retry."
    )
    assert text.count(refusal) == 1, text  # R81a: the link, that it loops, the way out


def _unusable_cursor_config_link(world: ReplayWorld, kind: str) -> tuple[Path, Path]:
    """~/.cursor/hooks.json as a link -g refuses: to a FIFO, or to a file another user owns."""
    home = world.isolated.home
    elsewhere = home / "elsewhere"
    elsewhere.mkdir(parents=True)
    referent = elsewhere / "hooks.json"
    if kind == "fifo":
        os.mkfifo(referent)
    else:
        referent.write_text("{}\n", encoding="utf-8")
        # The seam matches resolved paths, so macOS (/var -> /private/var) agrees with Linux.
        world.env["APM_TEST_FOREIGN_OWNED"] = os.pathsep.join(
            os.path.realpath(path) for path in (referent, elsewhere)
        )
    link = home / ".cursor" / "hooks.json"
    link.parent.mkdir(parents=True)
    os.symlink(referent, link)
    return link, referent


@pytest.mark.parametrize("kind", ["fifo", "foreign"])
def test_a_claude_only_g_install_ignores_an_unusable_cursor_config_link(
    tmp_path: Path, apm_binary_path: Path, kind: str
) -> None:
    """#5707 review: ~/.cursor/hooks.json is a link -g refuses (to a FIFO, or to a file
    another user owns). A Claude-only install -g never writes Cursor, so it succeeds,
    deploys the Claude hook and leaves the Cursor link and its target as they were; a
    Cursor-targeted or Cursor-only install -g refuses it by name, once, and changes nothing."""
    world, _package = _user_world(tmp_path / "claude", apm_binary_path, "claude")
    home = world.isolated.home
    link, referent = _unusable_cursor_config_link(world, kind)
    pointer = os.readlink(link)
    before = None if kind == "fifo" else referent.read_bytes()

    result = world.apm("install", "-g", "--target", "claude", cwd=home)

    text = " ".join((result.stdout + result.stderr).split())
    assert "p.sh" in (home / ".claude" / "settings.json").read_text(encoding="utf-8"), text
    assert link.is_symlink() and os.readlink(link) == pointer
    assert ".cursor/hooks.json" not in text, text  # nothing named for the target not installed
    if before is not None:
        assert referent.read_bytes() == before

    # QL (1): the Cursor preflight reads the config only through a link -g follows, so a
    # Cursor-targeted install refuses the link by name before judging any overlap.
    state = _home_state(home)
    refused = world.apm("install", "-g", "--target", "cursor", cwd=home, expect=None)

    text = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode == 1, text
    assert text.count(".cursor/hooks.json") == 1, text  # named once (I9)
    assert link.is_symlink() and os.readlink(link) == pointer
    if before is not None:
        assert referent.read_bytes() == before
    assert _home_state(home) == state, text

    cursor, _package = _user_world(tmp_path / "cursor", apm_binary_path, "cursor")
    home = cursor.isolated.home
    link, referent = _unusable_cursor_config_link(cursor, kind)
    pointer = os.readlink(link)
    before = None if kind == "fifo" else referent.read_bytes()
    state = _home_state(home)

    refused = cursor.apm("install", "-g", cwd=home, expect=None)

    text = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode == 1, text
    assert text.count(".cursor/hooks.json") == 1, text  # named once (I9)
    assert link.is_symlink() and os.readlink(link) == pointer
    if before is not None:
        assert referent.read_bytes() == before
    assert _home_state(home) == state, text


@pytest.mark.parametrize("destination", ["package-source", "apm-modules"])
def test_orphan_retirement_never_writes_through_a_config_link_into_a_package_or_apm_tree(
    tmp_path: Path, apm_binary_path: Path, destination: str
) -> None:
    """#5648 review: -g dropped p from the manifest while ~/.claude/settings.json is a
    user-owned link into a package's source or an apm_modules tree. Orphan retirement
    never rewrites that file: the bytes and the link stay, and the config is named."""
    world, _package = _user_world(tmp_path, apm_binary_path, "claude")
    home = world.isolated.home
    (home / ".claude").mkdir()
    world.apm("install", "-g", cwd=home)
    settings = home / ".claude" / "settings.json"
    assert "p.sh" in settings.read_text(encoding="utf-8"), "the hook did not deploy"
    if destination == "package-source":
        holder = world.isolated.package_root / "q"
        write(holder / "apm.yml", "name: q\nversion: 1.0.0\n")
    else:
        holder = world.isolated.config_root / "apm_modules" / "copy"
        holder.mkdir(parents=True)
    target = holder / "settings.json"
    settings.rename(target)
    os.symlink(target, settings)
    kept = target.read_bytes()
    manifest = load_yaml(world.isolated.config_root / "apm.yml")
    manifest["dependencies"] = {"apm": []}
    dump_yaml(manifest, world.isolated.config_root / "apm.yml")

    result = world.apm("install", "-g", cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, text
    assert target.read_bytes() == kept, text
    assert settings.is_symlink() and os.readlink(settings) == str(target)
    assert text.count("Kept hook entries in .claude/settings.json of ") == 1, text


def _linked_cursor(world: ReplayWorld) -> tuple[Path, Path, str]:
    """~/.cursor as a link the user owns to ~/dotfiles/cursor; return (link, target, pointer)."""
    home = world.isolated.home
    dotfiles = home / "dotfiles" / "cursor"
    dotfiles.mkdir(parents=True)
    link = home / ".cursor"
    os.symlink(dotfiles, link, target_is_directory=True)
    return link, dotfiles, os.readlink(link)


@pytest.mark.parametrize("case", ["user-edited", "pre-existing", "repointed", "foreign"])
def test_uninstall_g_never_deletes_a_config_behind_a_user_link_apm_cannot_claim(
    tmp_path: Path, apm_binary_path: Path, case: str
) -> None:
    """R158(c) as amended (QL cell bar b-e): behind a user-owned ~/.cursor link, uninstall
    -g deletes an emptied hooks.json only when APM's record shows it created it and
    holds its bytes. A file the user edited after, one the user had before, one now
    behind a re-pointed link, or one behind a link another user owns, stays; the link
    is never touched and nothing outside it changes."""
    world, package = _user_world(tmp_path, apm_binary_path, "cursor")
    link, dotfiles, pointer = _linked_cursor(world)
    config = dotfiles / _config("cursor")
    if case == "pre-existing":
        config.write_text("{}\n", encoding="utf-8")
    world.apm("install", "-g", cwd=world.isolated.home)
    assert "p.sh" in config.read_text(encoding="utf-8"), "the hook did not deploy"
    elsewhere = world.isolated.home / "elsewhere-cursor"
    if case == "user-edited":
        data = json.loads(config.read_text(encoding="utf-8"))
        data["mine"] = True
        config.write_text(json.dumps(data) + "\n", encoding="utf-8")
    elif case == "repointed":
        shutil.copytree(dotfiles, elsewhere)
        link.unlink()
        os.symlink(elsewhere, link, target_is_directory=True)
        pointer = os.readlink(link)
        config = elsewhere / _config("cursor")
    elif case == "foreign":
        world.env["APM_TEST_FOREIGN_OWNED"] = os.pathsep.join(
            dict.fromkeys(str(p) for p in (link, dotfiles, dotfiles.resolve()))
        )
    files = [f for root in (dotfiles, elsewhere) for f in root.rglob("*") if f.is_file()]
    before = {f: f.read_bytes() for f in files}

    result = world.apm("uninstall", "-g", str(package), cwd=world.isolated.home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert link.is_symlink() and os.readlink(link) == pointer, text
    assert config.is_file(), text  # never deleted
    if case == "foreign":
        assert result.returncode == 1, text
        assert {f: f.read_bytes() for f in before} == before, text  # nothing written
        assert text.count("Refusing to write through the link") == 1, text
    else:
        assert result.returncode == 0, text
        assert text.count("hooks.json") <= 1, text  # named at most once (I9)


def test_uninstalling_an_instruction_package_refuses_before_any_change_beside_a_linked_config(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """G6 (#5602 review): uninstalling instruction-only package A while survivor B's hooks
    live in a linked .claude/settings.json is refused BEFORE any change: rc 1, the config
    named once, and apm.yml, the lock, apm_modules, every deployed file, the link and its
    referent byte-identical (the single uninstall preflight owns it)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    project = world.project
    hooked = world.isolated.package_root / "p"
    _hook_package(hooked)
    instructions = world.isolated.package_root / "a"
    write(instructions / "apm.yml", "name: a\nversion: 1.0.0\n")
    write(instructions / ".apm" / "instructions" / "a.instructions.md", "---\n---\nKeep.\n")
    (project / ".claude").mkdir(exist_ok=True)
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": [str(instructions), str(hooked)]},
            "executables": {"allow": {str(hooked): {"hooks": True}}},
        },
        project / "apm.yml",
    )
    world.apm("install")
    link = project / ".claude" / "settings.json"
    assert "p.sh" in link.read_text(encoding="utf-8")
    real = world.isolated.work_root / "dotfiles-settings.json"
    real.write_bytes(link.read_bytes())
    link.unlink()
    os.symlink(real, link)
    pointer = os.readlink(link)

    def state() -> dict:
        files = {
            path.relative_to(project).as_posix(): path.read_bytes()
            for path in sorted(project.rglob("*"))
            if path.is_file() and not path.is_symlink()
        }
        return {"files": files, "link": os.readlink(link), "real": real.read_bytes()}

    before = state()

    result = world.apm("uninstall", str(instructions), expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, text
    assert "Traceback" not in text, text
    assert text.count(f".claude/settings.json -> {pointer}") == 1, text
    assert text.count("Uninstall refused before any change.") == 1, text
    assert state() == before, f"a refused uninstall changed state: {text}"


def _dropped_linked_claude(tmp_path: Path, apm_binary_path: Path):
    """-g world: p and q deploy hooks to claude and codex; ~/.claude/settings.json is then
    linked into dotfiles and claude dropped from targets:. Returns (world, q, link, real)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = world.isolated.home
    packages = []
    for name in ("p", "q"):
        root = world.isolated.package_root / name
        write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
        hooks = {
            "PreToolUse": [
                {
                    "matcher": "Bash",
                    "hooks": [{"type": "command", "command": f"bash ./scripts/{name}.sh"}],
                }
            ]
        }
        write(root / ".apm" / "hooks" / f"{name}.json", json.dumps({"hooks": hooks}))
        write(root / ".apm" / "hooks" / "scripts" / f"{name}.sh", "#!/bin/bash\nexit 0\n")
        packages.append(root)
    manifest = {
        "name": "user",
        "version": "1.0.0",
        "targets": ["claude", "codex"],
        "dependencies": {"apm": [str(package) for package in packages]},
        "executables": {"allow": {str(package): {"hooks": True} for package in packages}},
    }
    dump_yaml(manifest, world.isolated.config_root / "apm.yml")
    world.apm("install", "-g", cwd=home)
    link = home / _root("claude") / _config("claude")
    real = home / "dotfiles" / _config("claude")
    real.parent.mkdir()
    link.rename(real)
    os.symlink(real, link)
    assert "q.sh" in real.read_text(encoding="utf-8")
    dump_yaml({**manifest, "targets": ["codex"]}, world.isolated.config_root / "apm.yml")
    return world, packages[1], link, real


def test_user_uninstall_names_a_kept_entry_in_a_linked_dropped_target_config(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """I7 (red at 1b6f3615: left silently, named 0 times): `apm uninstall -g q` with claude
    dropped from targets: and ~/.claude/settings.json a user-owned link keeps q's entry
    in the referent and names that config exactly once; the link, its referent and the
    exit code are unchanged, and q leaves the lock."""
    world, q, link, real = _dropped_linked_claude(tmp_path, apm_binary_path)
    pointer, kept = os.readlink(link), real.read_bytes()
    (script,) = (world.isolated.home / _root("claude") / "hooks").rglob("q.sh")
    script_bytes = script.read_bytes()

    result = world.apm("uninstall", "-g", str(q), cwd=world.isolated.home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, text
    assert "Traceback" not in text, text
    assert text.count("Kept .claude/settings.json: it is a link") == 1, text
    # I9: no second status line names that config.
    lines = [line for line in re.split(r"\[[+!x*i>]\]", text) if ".claude/settings.json" in line]
    assert len(lines) == 1, lines
    assert "Remove the entries of" in lines[0] and "keep the file" in lines[0], lines
    assert link.is_symlink() and os.readlink(link) == pointer
    assert real.read_bytes() == kept and "q.sh" in real.read_text(encoding="utf-8")
    # R189c: the kept entry still runs its script, never a deleted file.
    assert script.is_file() and script.read_bytes() == script_bytes, text
    lock = load_yaml(world.isolated.config_root / "apm.lock.yaml") or {}
    assert not [d for d in lock.get("dependencies") or [] if str(q) in json.dumps(d)], lock


def test_user_uninstall_never_adopts_a_foreign_linked_dropped_target_config(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """I7 negative control: the same layout with a link another user owns is never
    named as a kept entry and never written; the link and its referent stay."""
    world, q, link, real = _dropped_linked_claude(tmp_path, apm_binary_path)
    pointer, kept = os.readlink(link), real.read_bytes()
    _foreign(world, link)

    result = world.apm("uninstall", "-g", str(q), cwd=world.isolated.home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert "Traceback" not in text, text
    assert "Kept .claude/settings.json" not in text, text
    assert link.is_symlink() and os.readlink(link) == pointer
    assert real.read_bytes() == kept


def _linked_skills_world(tmp_path: Path, apm_binary_path: Path) -> tuple[ReplayWorld, Path, Path]:
    """install -g a skill through ~/.claude/skills -> ~/dotfiles/skills, a link the user owns."""
    world, package = _user_world(tmp_path, apm_binary_path, "claude")
    write(
        package / ".apm" / "skills" / "s" / "SKILL.md", "---\nname: s\ndescription: s\n---\nbody\n"
    )
    home = world.isolated.home
    dotfiles = home / "dotfiles" / "skills"
    dotfiles.mkdir(parents=True)
    (home / ".claude").mkdir()
    os.symlink(dotfiles, home / ".claude" / "skills", target_is_directory=True)
    world.apm("install", "-g", cwd=home)
    assert (dotfiles / "s" / "SKILL.md").is_file()
    return world, package, dotfiles


def test_user_scope_removes_through_a_user_owned_link_below_a_root(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R-5720-preflight: uninstall -g is symmetric with install -g through a
    user-owned link below a harness root: the skill goes from the link's target, the link
    stays, nothing is refused, and the next install is clean (I2)."""
    world, package, dotfiles = _linked_skills_world(tmp_path, apm_binary_path)
    home = world.isolated.home
    link = home / ".claude" / "skills"
    pointer = os.readlink(link)
    result = world.apm("uninstall", "-g", str(package), cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, text
    assert not (dotfiles / "s").exists(), text
    assert link.is_symlink() and os.readlink(link) == pointer
    assert "Refusing" not in text and "Skipped removing" not in text, text
    again = world.apm("install", "-g", cwd=home, expect=None)
    assert again.returncode == 0, " ".join((again.stdout + again.stderr).split())


def test_user_scope_refuses_a_foreign_link_below_a_root_before_any_change(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R-5720-preflight: a link below a harness root another user owns is refused in the
    preflight: rc 1, the link named once, and apm.yml, the -g lock and the link's target
    byte-identical (no refusal after a change)."""
    world, package, dotfiles = _linked_skills_world(tmp_path, apm_binary_path)
    home = world.isolated.home
    link = home / ".claude" / "skills"
    _foreign(world, dotfiles)
    state = {
        name: (world.isolated.config_root / name).read_bytes()
        for name in ("apm.yml", "apm.lock.yaml")
    }
    owned = _tree(dotfiles)

    result = world.apm("uninstall", "-g", str(package), cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, text
    assert text.count(".claude/skills ->") == 1, text
    assert _tree(dotfiles) == owned, text
    assert link.is_symlink()
    for name, data in state.items():
        assert (world.isolated.config_root / name).read_bytes() == data, name


@pytest.mark.parametrize("op", ["uninstall", "prune"])
def test_project_cleanup_refuses_a_link_below_the_root_before_any_change(
    tmp_path: Path, apm_binary_path: Path, op: str
) -> None:
    """R-5720-preflight (project scope, A2): a deployed skill directory replaced by a link
    below the project root is refused before any change: rc 1, the link named once, and
    apm.yml, the lock and the link's target byte-identical."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    package = world.isolated.package_root / "p"
    write(package / "apm.yml", "name: p\nversion: 1.0.0\n")
    write(package / ".apm" / "skills" / "s" / "SKILL.md", "---\nname: s\ndescription: s\n---\nb\n")
    write(package / ".apm" / "skills" / "s" / "ref.md", "ref\n")
    manifest = world.project / "apm.yml"
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": [str(package)]},
        },
        manifest,
    )
    world.apm("install")
    skill = world.project / ".claude" / "skills" / "s"
    outside = tmp_path / "outside" / "s"
    shutil.copytree(skill, outside)
    shutil.rmtree(skill)
    os.symlink(outside, skill, target_is_directory=True)
    if op == "prune":
        data = load_yaml(manifest)
        data["dependencies"] = {"apm": []}
        dump_yaml(data, manifest)
    state = {name: (world.project / name).read_bytes() for name in ("apm.yml", "apm.lock.yaml")}
    owned = _tree(outside)

    args = ("prune",) if op == "prune" else ("uninstall", str(package))
    result = world.apm(*args, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, text
    assert text.count(".claude/skills/s") == 1, text
    assert "No APM writes were made" in text, text
    assert _tree(outside) == owned, text
    assert skill.is_symlink()
    for name, data in state.items():
        assert (world.project / name).read_bytes() == data, name


def test_user_scope_reinstall_removes_a_dropped_file_through_a_user_owned_link(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R-5720-install-pin: install -g's own stale cleanup removes through the user-owned
    link below a root it wrote through (#5598): the dropped file goes from the link's
    target, the user's own file there stays, the link stays, rc 0."""
    world, package, dotfiles = _linked_skills_world(tmp_path, apm_binary_path)
    home = world.isolated.home
    write(package / ".apm" / "skills" / "s" / "ref.md", "ref\n")
    world.apm("install", "-g", cwd=home)
    assert (dotfiles / "s" / "ref.md").is_file()
    (dotfiles / "s" / "mine.md").write_text("mine\n", encoding="utf-8")
    (package / ".apm" / "skills" / "s" / "ref.md").unlink()

    result = world.apm("install", "-g", cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, text
    assert not (dotfiles / "s" / "ref.md").exists(), text
    assert (dotfiles / "s" / "mine.md").read_text(encoding="utf-8") == "mine\n"
    assert (dotfiles / "s" / "SKILL.md").is_file()
    assert (home / ".claude" / "skills").is_symlink()
    assert "Refusing" not in text, text


def test_user_scope_reinstall_refuses_a_foreign_link_below_a_root(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R-5720-install-pin: the same reinstall with ~/.claude/skills now a link another user
    owns: refused, the link named once, nothing deleted at its target, and the lock still
    claims the dropped file."""
    world, package, dotfiles = _linked_skills_world(tmp_path, apm_binary_path)
    home = world.isolated.home
    write(package / ".apm" / "skills" / "s" / "ref.md", "ref\n")
    world.apm("install", "-g", cwd=home)
    (package / ".apm" / "skills" / "s" / "ref.md").unlink()
    _foreign(world, dotfiles)
    owned = _tree(dotfiles)
    lock_path = world.isolated.config_root / "apm.lock.yaml"
    lock_before = lock_path.read_bytes()

    result = world.apm("install", "-g", cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, text
    assert text.count(".claude/skills") == 1, text  # refused at install's first write
    assert _tree(dotfiles) == owned, text
    assert lock_path.read_bytes() == lock_before  # still claims the dropped file
    assert ".claude/skills/s/ref.md" in lock_before.decode("utf-8")


def test_user_scope_drop_only_reinstall_under_a_foreign_link_is_incomplete_then_repaired(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R-5720-install-pin (AUD drop-only edge): a reinstall that only drops a file behind a
    below-root link another user owns is refused before any change (rc 1, the link named
    once): nothing at the target changes and the lock keeps the claim. Removing the link,
    as the remedy says, lets the next install drop the claim without touching the foreign
    target, and a rerun is a no-op (I2)."""
    world, package, dotfiles = _linked_skills_world(tmp_path, apm_binary_path)
    home = world.isolated.home
    write(package / ".apm" / "skills" / "s" / "ref.md", "ref\n")
    world.apm("install", "-g", cwd=home)
    (package / ".apm" / "skills" / "s" / "ref.md").unlink()
    _foreign(world, dotfiles)
    owned = _tree(dotfiles)
    lock_path = world.isolated.config_root / "apm.lock.yaml"
    lock_before = lock_path.read_bytes()

    result = world.apm("install", "-g", cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    # Refused before any change: install judges the skill's deploy path through the link
    # even when no file under it is rewritten, so the drop never reaches cleanup.
    assert result.returncode == 1, text
    assert text.count(".claude/skills") == 1, text
    assert "Replace the symlink with a regular directory" in text, text
    assert _tree(dotfiles) == owned, text
    assert lock_path.read_bytes() == lock_before
    assert ".claude/skills/s/ref.md" in lock_before.decode("utf-8")

    link = home / ".claude" / "skills"
    link.unlink()  # the remedy: remove the link (its foreign target is never touched)
    repaired = world.apm("install", "-g", cwd=home, expect=None)
    assert repaired.returncode == 0, " ".join((repaired.stdout + repaired.stderr).split())
    assert (link / "s" / "SKILL.md").is_file() and not (link / "s" / "ref.md").exists()
    assert ".claude/skills/s/ref.md" not in lock_path.read_text(encoding="utf-8")
    assert _tree(dotfiles) == owned
    settled = lock_path.read_bytes()
    again = world.apm("install", "-g", cwd=home, expect=None)
    assert again.returncode == 0
    assert lock_path.read_bytes() == settled


def _packed_hook_bundle(world: ReplayWorld) -> Path:
    """A packed hooks-only bundle (E2's #7276 layout): one hook config and its script."""
    source = world.isolated.package_root / "hooked"
    write(
        source / "apm.yml",
        "name: hooked\nversion: 1.0.0\ndescription: d\nlicense: MIT\ndependencies:\n  apm: []\n",
    )
    hook = {"type": "command", "command": "${PLUGIN_ROOT}/scripts/check.sh", "timeout": 5}
    write(
        source / ".apm" / "hooks" / "guard.json",
        json.dumps({"hooks": {"PreToolUse": [{"hooks": [hook]}]}}, indent=2) + "\n",
    )
    write(source / "scripts" / "check.sh", "#!/bin/sh\nexit 0\n")
    world.apm("install", "--no-policy", "--target", "copilot", cwd=source)
    world.apm("pack", "-o", "dist", cwd=source)
    return source / "dist" / "hooked-1.0.0"


@pytest.mark.parametrize("where", ["under-home", "outside-home"])
@pytest.mark.parametrize("target", ["copilot", "claude"])
def test_user_scope_uninstall_removes_hooks_through_a_linked_hooks_folder(
    tmp_path: Path, apm_binary_path: Path, target: str, where: str
) -> None:
    """#7276: ~/.<harness>/hooks links to a dotfiles folder; install -g writes the bundle's
    hooks through it, and uninstall -g removes them through it, exit 0, keeping the link
    under HOME, and drops the bundle from the user lock. Outside HOME is the control."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = world.isolated.home
    bundle = _packed_hook_bundle(world)
    dump_yaml(
        {"name": "me", "version": "1.0.0", "targets": [target]},
        world.isolated.config_root / "apm.yml",
    )
    folder = home / "dotfiles" / "hooks" if where == "under-home" else tmp_path / "dotfiles-hooks"
    folder.mkdir(parents=True)
    link = home / _root(target) / "hooks"
    link.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(folder, link, target_is_directory=True)
    world.apm("install", "-g", str(bundle), cwd=home)
    placed = sorted(path for path in folder.rglob("*") if path.is_file())
    assert any(path.name == "check.sh" for path in placed), placed
    lock = world.isolated.config_root / "apm.lock.yaml"

    removed = world.apm("uninstall", "-g", str(bundle), cwd=home, expect=None)

    said = " ".join((removed.stdout + removed.stderr).split())
    assert removed.returncode == 0, said
    assert "Removed hooks from local bundle 'hooked'" in said, said
    assert [path for path in folder.rglob("*") if path.is_file()] == [], said
    assert "hooked" not in lock.read_text(encoding="utf-8"), said
    assert folder.is_dir(), said
    assert link.is_symlink() and Path(os.readlink(link)) == folder, said
    _assert_logical_lock_rows(world)


def _skill_package(root: Path) -> None:
    write(root / "apm.yml", "name: pl\nversion: 1.0.0\n")
    write(
        root / ".apm" / "skills" / "pl" / "SKILL.md",
        "---\nname: pl\ndescription: sample skill\n---\n\n# pl\n",
    )


@pytest.mark.parametrize(
    ("target", "symlink_home", "link_dotfiles"),
    [
        ("claude", True, True),
        ("copilot", True, True),
        ("claude", False, True),
        ("claude", True, False),
    ],
    ids=[
        "claude-symhome-dotfiles",
        "agents-symhome-dotfiles",
        "claude-realhome-dotfiles",
        "claude-symhome-plain",
    ],
)
def test_user_scope_skill_install_with_symlinked_home_and_dotfiles_link(
    tmp_path: Path,
    apm_binary_path: Path,
    target: str,
    symlink_home: bool,
    link_dotfiles: bool,
) -> None:
    """#7477: symlinked HOME plus dotfiles-linked ~/.claude or ~/.agents deploys skills cleanly."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    real_home = world.isolated.home
    package = world.isolated.package_root / "pl"
    _skill_package(package)
    dump_yaml(
        {"name": "user", "version": "1.0.0", "targets": [target]},
        world.isolated.config_root / "apm.yml",
    )

    if symlink_home:
        sym_home = tmp_path / "sym-home"
        sym_home.symlink_to(real_home)
        effective_home = sym_home
        real_str = str(real_home)
        sym_str = str(sym_home)
        for key, value in list(world.env.items()):
            if isinstance(value, str) and value.startswith(real_str):
                world.env[key] = sym_str + value[len(real_str) :]
        world.env["HOME"] = sym_str
        world.env["USERPROFILE"] = sym_str
    else:
        effective_home = real_home

    root_rel = ".claude" if target == "claude" else ".agents"
    link = real_home / root_rel
    dotfiles_dir = tmp_path / f"dotfiles-{root_rel.lstrip('.')}"
    keep_file = dotfiles_dir / "keep.txt"
    pointer: str | None = None
    if link_dotfiles:
        dotfiles_dir.mkdir(parents=True)
        keep_file.write_bytes(b"keep-me\n")
        os.symlink(dotfiles_dir, link, target_is_directory=True)
        pointer = os.readlink(link)

    # Policy ON: an enforcing org policy the -g commands and the audit load.
    policy = write(tmp_path / "org-policy.yml", _POLICY)
    policy_cmd = world.apm("config", "set", "policy-source", str(policy), cwd=effective_home)
    assert (policy_cmd.stdout + policy_cmd.stderr).isascii(), policy_cmd.stdout + policy_cmd.stderr

    first = world.apm("install", "-g", str(package), cwd=effective_home)
    out = first.stdout + first.stderr
    assert out.isascii(), out
    assert "enforcement=block" in out, out  # policy ON, applied

    skill_root = dotfiles_dir if link_dotfiles else link
    deployed_skill = skill_root / "skills" / "pl" / "SKILL.md"
    assert deployed_skill.is_file(), out
    if link_dotfiles:
        assert link.is_symlink() and os.readlink(link) == pointer, out
        assert keep_file.read_bytes() == b"keep-me\n", out
        _assert_logical_lock_rows(world)
    lock_data = load_yaml(world.isolated.config_root / "apm.lock.yaml") or {}
    locators = [
        entry.get("value", "")
        for entry in lock_data.get("deployments") or []
        if isinstance(entry, dict)
    ]
    assert any(
        f"{root_rel}/skills/pl/SKILL.md" in v or v == "skills/pl/SKILL.md" for v in locators
    ), locators

    before_state = _home_state(real_home)
    before_dotfiles = _home_state(dotfiles_dir) if link_dotfiles else None
    before_skill = deployed_skill.read_bytes()
    rerun = world.apm("install", "-g", str(package), cwd=effective_home)
    assert (rerun.stdout + rerun.stderr).isascii(), rerun.stdout + rerun.stderr
    assert deployed_skill.read_bytes() == before_skill
    assert _home_state(real_home) == before_state
    if before_dotfiles is not None:
        assert link.is_symlink() and os.readlink(link) == pointer
        assert _home_state(dotfiles_dir) == before_dotfiles

    frozen = world.apm("install", "-g", "--frozen", cwd=effective_home)
    assert (frozen.stdout + frozen.stderr).isascii(), frozen.stdout + frozen.stderr
    assert deployed_skill.read_bytes() == before_skill
    assert _home_state(real_home) == before_state
    if before_dotfiles is not None:
        assert link.is_symlink() and os.readlink(link) == pointer
        assert _home_state(dotfiles_dir) == before_dotfiles

    config_cwd = (
        effective_home / world.isolated.config_root.relative_to(real_home)
        if symlink_home
        else world.isolated.config_root
    )
    audited = world.apm("audit", "--ci", "--no-fail-fast", cwd=config_cwd)
    assert audited.returncode == 0, audited.stdout + audited.stderr
    assert (audited.stdout + audited.stderr).isascii(), audited.stdout + audited.stderr
    if link_dotfiles:
        assert link.is_symlink() and os.readlink(link) == pointer
        assert keep_file.read_bytes() == b"keep-me\n"


def test_user_scope_copilot_skill_receipt_keeps_its_target_at_claude_config_dir_home(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7488: with Claude and Copilot, a symlinked HOME, a linked ~/.agents and
    CLAUDE_CONFIG_DIR=$HOME, Claude's general root never claims the Copilot skill: its
    receipt stays under Copilot's skills root and --frozen verifies it."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    real_home = world.isolated.home
    package = world.isolated.package_root / "pl"
    _skill_package(package)
    dump_yaml(
        {"name": "user", "version": "1.0.0", "targets": ["claude", "copilot"]},
        world.isolated.config_root / "apm.yml",
    )
    sym_home = tmp_path / "sym-home"
    sym_home.symlink_to(real_home)
    real_str, sym_str = str(real_home), str(sym_home)
    for key, value in list(world.env.items()):
        if isinstance(value, str) and value.startswith(real_str):
            world.env[key] = sym_str + value[len(real_str) :]
    world.env.update(HOME=sym_str, USERPROFILE=sym_str, CLAUDE_CONFIG_DIR=sym_str)
    dotfiles = tmp_path / "dotfiles-agents"
    dotfiles.mkdir()
    os.symlink(dotfiles, real_home / ".agents", target_is_directory=True)
    policy = write(tmp_path / "org-policy.yml", _POLICY)
    world.apm("config", "set", "policy-source", str(policy), cwd=sym_home)

    installed = world.apm("install", "-g", str(package), cwd=sym_home)

    out = installed.stdout + installed.stderr
    assert "enforcement=block" in out, out  # policy ON, applied
    assert out.isascii(), out
    assert (dotfiles / "skills" / "pl" / "SKILL.md").is_file(), out
    lock = load_yaml(world.isolated.config_root / "apm.lock.yaml") or {}
    rows = [
        (entry.get("target"), entry.get("value"))
        for entry in lock.get("deployments") or []
        if isinstance(entry, dict)
    ]
    assert ("copilot", ".agents/skills/pl/SKILL.md") in rows, rows
    _assert_logical_lock_rows(world)
    frozen = world.apm("install", "-g", "--frozen", cwd=sym_home)
    assert (frozen.stdout + frozen.stderr).isascii(), frozen.stdout + frozen.stderr
    # audit --ci in this world is #7567 (APM_HOME's store read as Claude content).


def test_frozen_refuses_an_edited_skill_under_a_linked_claude_root_at_a_symlinked_home(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7488 with #7514: HOME reached through a symlink (macOS /var -> /private/var) and a
    dotfiles-linked ~/.claude. An edited deployed skill makes --frozen list that file with
    the tip, never a raw encoder error; the tip, run verbatim, converges."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    real_home = world.isolated.home
    package = world.isolated.package_root / "pl"
    _skill_package(package)
    dump_yaml(
        {"name": "user", "version": "1.0.0", "targets": ["claude"]},
        world.isolated.config_root / "apm.yml",
    )
    sym_home = tmp_path / "sym-home"
    sym_home.symlink_to(real_home)
    real_str, sym_str = str(real_home), str(sym_home)
    for key, value in list(world.env.items()):
        if isinstance(value, str) and value.startswith(real_str):
            world.env[key] = sym_str + value[len(real_str) :]
    world.env.update(HOME=sym_str, USERPROFILE=sym_str)
    dotfiles = tmp_path / "dotfiles-claude"
    dotfiles.mkdir()
    os.symlink(dotfiles, real_home / ".claude", target_is_directory=True)
    policy = write(tmp_path / "org-policy.yml", _POLICY)
    world.apm("config", "set", "policy-source", str(policy), cwd=sym_home)
    installed = world.apm("install", "-g", str(package), cwd=sym_home)
    assert "enforcement=block" in installed.stdout + installed.stderr  # policy ON, applied
    skill = dotfiles / "skills" / "pl" / "SKILL.md"
    deployed = skill.read_bytes()
    skill.write_bytes(deployed + b"\nMy own note.\n")
    before = _home_state(dotfiles)
    before_home = _home_state(real_home)

    refused = world.apm("install", "-g", "--frozen", cwd=sym_home, expect=1)

    text = " ".join((refused.stdout + refused.stderr).split())
    assert "Cannot encode deployment path" not in text, text
    assert "- .claude/skills/pl/SKILL.md: expected" in text, text
    tip = (
        "Tip: nothing was deployed. Move the edited files aside, then run 'apm install -g' to "
        "restore the locked content."
    )
    assert tip in text, text
    assert _home_state(dotfiles) == before, "the refused --frozen wrote"
    assert _home_state(real_home) == before_home, "the refused --frozen wrote under HOME"
    # The tip, verbatim: move the edited file aside, then run 'apm install -g'.
    skill.rename(tmp_path / "SKILL.md.mine")
    world.apm("install", "-g", cwd=sym_home)
    assert skill.read_bytes() == deployed
    world.apm("install", "-g", "--frozen", cwd=sym_home)
    world.apm("audit", "--ci", "--no-fail-fast", cwd=sym_home / ".apm")
