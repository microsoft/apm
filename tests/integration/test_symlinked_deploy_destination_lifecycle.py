"""A deploy destination reached through a symlinked directory is refused before any write.

``apm install`` refuses to deploy through a symlinked skills directory (#5156).
A project link that points outside the root is covered in
tests/lifecycle/scenarios/test_platform.py. These cells add the link kinds that
resolve nowhere: a dangling link and a link loop, at project and user scope.
Each install exits 1, writes nothing through the link and leaves the project,
the user root and the lockfile unchanged. Every scope and link kind prints the
same refusal, naming the link and the next step (#5287). At user scope a
healthy link the user owns is written through instead (#5578 R45).
Owners: integration/targets.py (_validate_project_target_root) and
install/deployed_paths.py (deployed_path_entry).
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.integration._install_audit_replay_kit import ReplayWorld, tree_digest
from tests.integration.test_claude_config_dir_home_skill_lifecycle import _World
from tests.integration.test_uninstall_local_reanchor_lifecycle import _manifest, _skill_package

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I7", "P-LAW-links.scope_policy"),
    pytest.mark.skipif(os.name == "nt", reason="needs an unprivileged symlink"),
]

_REMEDY = "Replace the symlink with a regular directory or remove it, then retry."
# One owner, one wording per fact (R126): a looping link is named as a loop (#5648).
_LOOP_REMEDY = (
    "It is a symlink loop: point it at a real directory or file, or remove it, then retry."
)


def _remedy(kind: str) -> str:
    return _LOOP_REMEDY if kind == "loop" else _REMEDY


def _project(tmp_path: Path, apm_binary_path: Path, kind: str) -> tuple[ReplayWorld, Path]:
    """A project whose .claude/skills is a *kind* link; return it and the link's target."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    _skill_package(world.project / "vendor" / "e", "e")
    _manifest(world, ["./vendor/e"], [])
    (world.project / ".claude").mkdir()
    outside = world.project.parent / "outside-skills"
    if kind == "outside":
        outside.mkdir()
    link = world.project / ".claude" / "skills"
    link.symlink_to("skills" if kind == "loop" else outside, target_is_directory=True)
    return world, outside


def _user(tmp_path: Path, apm_binary_path: Path, kind: str) -> tuple[_World, Path]:
    """The #5156 world (CLAUDE_CONFIG_DIR at HOME) with a *kind* skills link."""
    world = _World(tmp_path, apm_binary_path)
    outside = world.root / "outside"
    if kind == "outside":
        outside.mkdir()
    link = world.home / "skills"
    link.symlink_to("skills" if kind == "loop" else outside, target_is_directory=True)
    return world, outside


def _squeezed(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


@pytest.mark.parametrize("kind", ["dangling", "loop"])
def test_install_refuses_a_broken_project_skills_link_before_any_write(
    kind: str, tmp_path: Path, apm_binary_path: Path
) -> None:
    world, outside = _project(tmp_path, apm_binary_path, kind)
    link = world.project / ".claude" / "skills"
    target = os.readlink(link)
    before = tree_digest(world.project)

    result = world.apm("install", expect=None)
    text = _squeezed(result)

    assert result.returncode == 1, text
    assert "Traceback" not in text and "This is a bug" not in text, text
    refusal = (
        f"Refusing deployment through a symlinked path component: .claude/skills -> {target}. "
        f"{_remedy(kind)}"
    )
    assert text.count(refusal) == 1, text
    assert not outside.exists(), "wrote through the link"
    assert not (world.project / "apm.lock.yaml").exists()
    assert tree_digest(world.project) == before
    # tree_digest skips links: the refused link itself must survive unchanged.
    assert link.is_symlink() and os.readlink(link) == target


# R76 (regent 17:47): -g writes through a user's healthy link (R45), but a link
# that resolves nowhere has no target to write: it stays refused and named.
@pytest.mark.parametrize("kind", ["dangling", "loop"])
def test_install_g_refuses_a_broken_skills_link_before_any_write(
    kind: str, tmp_path: Path, apm_binary_path: Path
) -> None:
    world, outside = _user(tmp_path, apm_binary_path, kind)
    target = os.readlink(world.home / "skills")
    before = world.state()

    result = world.install()
    text = _squeezed(result)

    assert result.returncode == 1, text
    assert "Traceback" not in text and "This is a bug" not in text, text
    refusal = (
        f"Refusing deployment through a symlinked path component: skills -> {target}. "
        f"{_remedy(kind)}"
    )
    assert text.count(refusal) == 1, text  # #5174's one refusal, worded per fact (R126)
    assert world.state() == before, text
    assert (world.home / "skills").is_symlink() and not outside.exists()
    assert os.readlink(world.home / "skills") == target
    assert not (world.manifest.parent / "apm.lock.yaml").exists()


@pytest.mark.parametrize(
    ("scope", "kind"),
    [("project", "outside"), ("project", "dangling"), ("project", "loop"), ("user", "loop")],
)
def test_a_symlinked_deploy_refusal_names_the_link_and_next_step(
    scope: str, kind: str, tmp_path: Path, apm_binary_path: Path
) -> None:
    """One refusal whatever the scope or link kind: the link, then the next step (#5174)."""
    if scope == "project":
        world, _outside = _project(tmp_path, apm_binary_path, kind)
        target = os.readlink(world.project / ".claude" / "skills")
        result, link = world.apm("install", expect=None), f".claude/skills -> {target}"
    else:
        world, _outside = _user(tmp_path, apm_binary_path, kind)
        target = os.readlink(world.home / "skills")
        result, link = world.install(), f"skills -> {target}"
    text = _squeezed(result)

    standard = f"Refusing deployment through a symlinked path component: {link}. {_remedy(kind)}"
    assert result.returncode == 1, text
    assert text.count(standard) == 1, f"nonstandard symlink refusal: {text}"


@pytest.mark.lifecycle_smoke
def test_install_g_writes_through_a_skills_link_the_user_owns(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R45: a -g skills link to a directory outside HOME is written through and kept."""
    world, outside = _user(tmp_path, apm_binary_path, "outside")
    link = world.home / "skills"
    target = os.readlink(link)

    result = world.install()
    text = _squeezed(result)

    assert result.returncode == 0, text
    assert link.is_symlink() and os.readlink(link) == target
    assert (outside / "demo" / "SKILL.md").is_file(), text
    assert "skills/demo/SKILL.md" in world.claims(), text


@pytest.mark.lifecycle_smoke
def test_install_g_refuses_a_nested_skills_link_another_user_owns(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R117 negative control for the nested-chain anchor (#5648): skills -> an owned
    directory whose inner link another user owns is refused, named, nothing written."""
    world, outside = _user(tmp_path, apm_binary_path, "outside")
    foreign = world.root / "foreign-demo"
    foreign.mkdir()
    inner = outside / "demo"
    inner.symlink_to(foreign, target_is_directory=True)
    spelled = world.home / "skills" / "demo"
    world.env["APM_TEST_FOREIGN_OWNED"] = os.pathsep.join(
        sorted({str(spelled), str(inner), str(foreign), str(foreign.resolve())})
    )
    pointer, before = os.readlink(inner), world.state()

    result = world.install()
    text = _squeezed(result)

    assert result.returncode == 1, text
    assert "Traceback" not in text and "This is a bug" not in text, text
    refusal = (
        f"Refusing deployment through a symlinked path component: skills/demo -> {pointer}. "
        f"{_REMEDY}"
    )
    assert text.count(refusal) == 1, text  # R81 / I9: the refused link, named once
    assert inner.is_symlink() and os.readlink(inner) == pointer
    assert not any(foreign.iterdir()), "wrote through a foreign link"
    assert world.state() == before, text


@pytest.mark.parametrize("kind", ["dangling", "outside"])
def test_a_linked_parent_of_the_skills_folder_is_named_with_its_target(
    kind: str, tmp_path: Path, apm_binary_path: Path
) -> None:
    """Codex deploys skills to .agents/skills; when .agents itself is the link, the
    refusal names that link and where it points (#5657), once, before any write."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    _skill_package(world.project / "vendor" / "e", "e")
    _manifest(world, ["./vendor/e"], [])
    outside = world.project.parent / "outside-agents"
    if kind == "outside":
        outside.mkdir()
    (world.project / ".agents").symlink_to(outside, target_is_directory=True)
    target = os.readlink(world.project / ".agents")
    before = tree_digest(world.project)

    result = world.apm("install", "--target", "codex", expect=None)

    text = _squeezed(result)
    assert result.returncode == 1, text
    refusal = f"Refusing deployment through a symlinked path component: .agents -> {target}. "
    assert text.count(refusal + _REMEDY) == 1, text
    assert tree_digest(world.project) == before, text
    assert not outside.exists() or not any(outside.iterdir()), "wrote through the link"
