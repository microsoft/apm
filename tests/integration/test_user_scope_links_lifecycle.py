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

    world.apm("uninstall", "-g", str(package), cwd=home)

    assert link.is_symlink() and os.readlink(link) == pointer and real.is_dir()
    config = real / _config(target)
    assert "p.sh" not in (config.read_text(encoding="utf-8") if config.exists() else "")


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
    assert f".claude/settings.json -> {pointer}" in text, text
    assert "Point the link at a regular file or remove it, then retry." in text, text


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


def test_foreign_link_refusal_names_the_full_user_path(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A foreign-owned -g config link below a nested harness root is named in full,
    ``~/.codeium/windsurf/hooks.json -> <target>``, never by its last two parts (R81)."""
    world, _ = _user_world(tmp_path, apm_binary_path, "windsurf")
    home = world.isolated.home
    profile = KNOWN_TARGETS["windsurf"]
    rel = f"{profile.user_root_dir or profile.root_dir}/{_MERGE_HOOK_TARGETS['windsurf'].config_filename}"
    link = home / rel
    link.parent.mkdir(parents=True)
    real = home / "dotfiles" / link.name
    real.parent.mkdir()
    real.write_text("{}\n", encoding="utf-8")
    os.symlink(real, link)
    pointer = os.readlink(link)
    _foreign(world, link)
    before = _home_state(home)

    result = world.apm("install", "-g", cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, text
    assert f"link you do not own: ~/{rel} -> {pointer}" in text, text
    assert link.is_symlink() and os.readlink(link) == pointer
    assert real.read_text(encoding="utf-8") == "{}\n"
    assert _home_state(home) == before, text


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
