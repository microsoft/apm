"""Uninstall through links: -g follows a link the user owns, refuses any other (B-LS2).

PROMISE: P-LAW-links.scope_policy -- at user scope (``apm uninstall -g``) a
dotfiles ``~/.claude`` the user owns is followed: only files APM can prove it
deployed unedited are removed through it, an edited one is kept and named once,
and the link stays. A link another user owns, or a directory replaced by one
after install, refuses with exit 1, named once, and nothing is deleted. At
project scope every link stays refused (#5578, #5598, R168).
CELL: OP=uninstall SRC=local PRIM={skill, hook(merged)} SCOPE={user, project}
LINK={user-owned harness dir, foreign harness dir, foreign skills dir, project link}
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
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
        "P-INV-I5",
        "P-INV-I7",
        "P-INV-I9",
    ),
]

_SKILLS = ("one", "two")


def _package(root: Path) -> None:
    """Two skills and one merged Claude hook running a packaged script."""
    write(root / "apm.yml", "name: p\nversion: 1.0.0\n")
    for name in _SKILLS:
        write(
            root / ".apm" / "skills" / name / "SKILL.md",
            f"---\nname: {name}\ndescription: {name}\n---\n# {name}\n",
        )
    hook = {"type": "command", "command": "bash ./scripts/p.sh"}
    write(
        root / ".apm" / "hooks" / "p.json",
        json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [hook]}]}}),
    )
    write(root / ".apm" / "hooks" / "scripts" / "p.sh", "#!/bin/bash\nexit 0\n")


def _world(tmp_path: Path, apm_binary_path: Path, manifest_root: Path | None = None):
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    package = world.isolated.package_root / "p"
    _package(package)
    dump_yaml(
        {
            "name": "consumer",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": [str(package)]},
            "executables": {"allow": {str(package): {"hooks": True}}},
        },
        (manifest_root or world.isolated.config_root) / "apm.yml",
    )
    return world, package


def _foreign(world: ReplayWorld, *paths: Path) -> None:
    """Fake another uid owning *paths* for every later command (QL R-HK matrix)."""
    spelled = {str(path) for path in paths} | {str(path.resolve()) for path in paths}
    world.env["APM_TEST_FOREIGN_OWNED"] = os.pathsep.join(sorted(spelled))


def _files(root: Path) -> dict[str, bytes]:
    """Every regular file under *root* (links not followed), by relative path."""
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }


def _home_state(home: Path) -> dict[str, bytes]:
    transient = (home / ".apm" / "apm_modules", home / ".cache")
    return {
        rel: data
        for rel, data in _files(home).items()
        if not rel.endswith(".apm-lifecycle.lock")
        and not any((home / rel).is_relative_to(root) for root in transient)
    }


def _text(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


def _linked_claude(home: Path) -> tuple[Path, Path]:
    """~/.claude -> ~/dotfiles/claude, both the user's; return (link, target)."""
    target = home / "dotfiles" / "claude"
    target.mkdir(parents=True)
    link = home / ".claude"
    os.symlink(target, link, target_is_directory=True)
    return link, target


@pytest.mark.parametrize("edited", [False, True], ids=["unedited", "edited"])
def test_g_uninstall_through_a_user_owned_link_removes_only_proven_files(
    tmp_path: Path, apm_binary_path: Path, edited: bool
) -> None:
    """(a) -g through a user-owned ~/.claude: uninstall removes every proven-unedited
    skill, hook script and hook entry through the link, prints no "replaced by a
    symlink" line, and the link stays. An edited skill keeps the shipped R94b contract
    through the link too: refused before any change, the file named once."""
    world, package = _world(tmp_path, apm_binary_path)
    home = world.isolated.home
    link, target = _linked_claude(home)
    pointer = os.readlink(link)
    world.apm("install", "-g", cwd=home)
    for name in _SKILLS:
        assert (target / "skills" / name / "SKILL.md").is_file(), name
    assert "p.sh" in (target / "settings.json").read_text(encoding="utf-8")
    mine = target / "skills" / "two" / "SKILL.md"
    if edited:
        mine.write_text("mine\n", encoding="utf-8")
    before = _files(target)

    result = world.apm("uninstall", "-g", str(package), cwd=home, expect=None)

    text = _text(result)
    assert link.is_symlink() and os.readlink(link) == pointer
    assert "replaced by a symlink" not in text, text
    if edited:
        assert result.returncode == 1, text
        assert text.count("skills/two/SKILL.md") == 1, text  # named once (I9)
        assert _files(target) == before, text  # refused before any change
        return
    assert result.returncode == 0, text
    assert not (target / "skills").exists() or not any((target / "skills").iterdir()), text
    settings = target / "settings.json"
    assert not settings.exists() or "p.sh" not in settings.read_text(encoding="utf-8"), text
    assert not any(path.name == "p.sh" for path in target.rglob("*")), text


def test_g_uninstall_refuses_a_harness_link_another_user_owns(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """(b) After install, ~/.claude's target is owned by another user: uninstall -g
    exits 1, names the link once and changes nothing, the foreign tree included."""
    world, package = _world(tmp_path, apm_binary_path)
    home = world.isolated.home
    link, target = _linked_claude(home)
    pointer = os.readlink(link)
    world.apm("install", "-g", cwd=home)
    _foreign(world, target)
    before, owned = _home_state(home), _files(target)

    result = world.apm("uninstall", "-g", str(package), cwd=home, expect=None)

    text = _text(result)
    assert result.returncode == 1, text
    assert text.count(f"{link} -> {pointer}") + text.count(f"~/.claude -> {pointer}") == 1, text
    assert link.is_symlink() and os.readlink(link) == pointer
    assert _files(target) == owned, text
    assert _home_state(home) == before, text


def test_project_uninstall_refuses_any_linked_harness_root(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """(c) Project scope: .claude replaced by a link to a copy the user owns after
    install. Uninstall exits 1, names the link once, and deletes nothing in either tree."""
    world, package = _world(tmp_path, apm_binary_path)
    project = world.isolated.work_root / "linked-proj"
    project.mkdir(parents=True)
    _world_manifest = world.isolated.config_root / "apm.yml"
    shutil.copy(_world_manifest, project / "apm.yml")
    (project / ".claude").mkdir()
    world.apm("install", cwd=project)
    copy = world.isolated.work_root / "copy-claude"
    shutil.copytree(project / ".claude", copy, symlinks=True)
    shutil.rmtree(project / ".claude")
    os.symlink(copy, project / ".claude", target_is_directory=True)
    before, kept = _files(project), _files(copy)

    result = world.apm("uninstall", str(package), cwd=project, expect=None)

    text = _text(result)
    assert result.returncode == 1, text
    named = f"symlinked path component: .claude -> {os.readlink(project / '.claude')}."
    assert text.count(named) == 1, text  # named once
    assert (project / ".claude").is_symlink()
    assert _files(copy) == kept, text
    assert _files(project) == before, text


def test_g_uninstall_refuses_a_skills_dir_replaced_by_a_foreign_link(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """(d) After install -g, ~/.claude/skills is replaced by a link to another user's
    directory holding the same names. Uninstall exits 1, names the path once, and
    deletes nothing there or anywhere else."""
    world, package = _world(tmp_path, apm_binary_path)
    home = world.isolated.home
    (home / ".claude").mkdir()
    world.apm("install", "-g", cwd=home)
    skills = home / ".claude" / "skills"
    foreign = home / "foreign-skills"
    shutil.copytree(skills, foreign)
    shutil.rmtree(skills)
    os.symlink(foreign, skills, target_is_directory=True)
    _foreign(world, foreign)
    before, owned = _home_state(home), _files(foreign)

    result = world.apm("uninstall", "-g", str(package), cwd=home, expect=None)

    text = _text(result)
    assert result.returncode == 1, text
    assert text.count(".claude/skills") == 1, text  # named once (I9)
    assert skills.is_symlink()
    assert _files(foreign) == owned, text
    assert _home_state(home) == before, text


@pytest.mark.parametrize("where", ["skill", "hook"])
def test_g_uninstall_through_a_deployed_directory_the_user_linked_out(
    tmp_path: Path, apm_binary_path: Path, where: str
) -> None:
    """B-LS2: after install -g, a deployed directory (a skill, or the hook script
    directory) is replaced by a link the user owns to a directory outside HOME holding
    APM-named copies and a user file. -g follows a link the user owns (#5578), so the
    message must match that action: exit 0, the APM files are removed through the link
    and listed, the user's file and the link stay, and no "Skipped removing" line."""
    world, package = _world(tmp_path, apm_binary_path)
    home = world.isolated.home
    (home / ".claude").mkdir()
    world.apm("install", "-g", cwd=home)
    deployed = home / ".claude" / ("skills/one" if where == "skill" else "hooks/p")
    assert deployed.is_dir(), deployed
    apm_files = sorted(
        p.relative_to(deployed).as_posix() for p in deployed.rglob("*") if p.is_file()
    )
    outside = tmp_path / "outside" / deployed.name
    shutil.copytree(deployed, outside)
    (outside / "mine.txt").write_text("mine\n", encoding="utf-8")
    shutil.rmtree(deployed)
    os.symlink(outside, deployed, target_is_directory=True)
    pointer = os.readlink(deployed)

    kept_before = _files(outside)

    result = world.apm("uninstall", "-g", str(package), cwd=home, expect=None)

    text = _text(result)
    rel = deployed.relative_to(home).as_posix()
    assert "Skipped removing" not in text, text  # never a skip line beside the action
    assert deployed.is_symlink() and os.readlink(deployed) == pointer
    assert (outside / "mine.txt").read_text(encoding="utf-8") == "mine\n"
    if result.returncode == 0:  # followed: removed through the link, the link kept, named once
        for name in apm_files:
            assert not (outside / name).exists(), (name, text)
        assert text.count(f"Kept {rel}") == 1, text  # named once, hooks too
        return
    # Refused: nothing deleted at the target, the link named once, no "Kept" line.
    assert result.returncode == 1, text
    assert _files(outside) == kept_before, text
    assert text.count(f"symlinked path component: {rel}") == 1, text
    assert f"Kept {rel}" not in text, text
    assert "cleanup is incomplete" in text or "could not remove tracked target files" in text, text
