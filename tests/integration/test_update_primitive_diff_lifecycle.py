"""Installed-CLI lifecycle: the update plan names the primitives a bump changes (#6331).

For each dependency ``apm update`` moves, the plan lists the skills, agents,
instructions, prompts, hooks and MCP servers the new version adds, removes
and changes, read from the lockfile and the packages resolve already fetched.
A bump that changes no primitive says so.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepository, LocalGitRepositoryFactory
from tests.utils.local_package import LocalPackage, LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
    pytest.mark.requires_e2e_mode,
    pytest.mark.promise("P-LAW-outcome.status_matches_state"),
]

_OWNER = "apm-fixture-org"
_BY_NAME = "local copy differs from apm.lock.yaml; listing by name"
_TARGET = ("--target", "claude", "--parallel-downloads", "0")


@dataclass(frozen=True)
class _World:
    binary: Path
    environment: dict[str, str]
    consumer: LocalPackage
    repositories: LocalGitRepositoryFactory
    repository: LocalGitRepository


def _skill(name: str, body: str = "Use it.") -> str:
    return f"---\nname: {name}\ndescription: Skill {name}\n---\n# {name}\n{body}\n"


def _agent(name: str) -> str:
    return f"---\nname: {name}\ndescription: Agent {name}\n---\nHelp.\n"


def _instruction(marker: str) -> str:
    return f"---\napplyTo: '**'\ndescription: rules\n---\n# {marker}\n"


def _world(root: Path, binary: Path, skills: tuple[str, ...] = ()) -> _World:
    """One branch-tracking dependency at v1: skill keep, agent old-agent, instruction rules."""
    isolated = IsolatedApmEnvironment.create(root, base_env=dict(os.environ))
    environment = isolated.subprocess_env()
    packages = LocalPackageFactory(isolated.package_root)
    repositories = LocalGitRepositoryFactory(isolated.repository_root, env=environment)
    source = packages.create("toolkit", targets=("claude",))
    packages.add_skill(source, "keep", _skill("keep"))
    packages.add_agent(source, "old-agent", _agent("old-agent"))
    packages.add_instruction(source, "rules", _instruction("v1"))
    repository = repositories.create("toolkit", source_tree=source.root)
    repositories.commit(repository, message="v1")
    url = f"https://github.com/{_OWNER}/toolkit"
    environment = repositories.url_rewrite_subprocess_env_many(((repository, url),))
    consumer = LocalPackageFactory(isolated.work_root).create(
        "primitive-diff-consumer",
        dependencies=(
            {
                "git": url,
                "ref": "main",
                "alias": "toolkit",
                **({"skills": list(skills)} if skills else {}),
            },
        ),
        targets=("claude",),
    )
    return _World(binary, environment, consumer, repositories, repository)


def _apm(world: _World, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        (str(world.binary), *args),
        cwd=world.consumer.root,
        env=world.environment,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )


def _publish_v2(world: _World) -> None:
    """Add skill new-skill, remove agent old-agent, change instruction rules."""
    tree = world.repository.worktree
    (tree / "skills" / "new-skill").mkdir(parents=True)
    (tree / "skills" / "new-skill" / "SKILL.md").write_text(_skill("new-skill"), encoding="utf-8")
    (tree / ".apm" / "agents" / "old-agent.agent.md").unlink()
    (tree / ".apm" / "instructions" / "rules.instructions.md").write_text(
        _instruction("v2"), encoding="utf-8"
    )
    world.repositories.commit(world.repository, message="v2")


def _tree_bytes(root: Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }


def _plan_lines(stdout: str) -> list[str]:
    return [line.strip() for line in stdout.splitlines()]


def _installed(tmp_path: Path, binary: Path, skills: tuple[str, ...] = ()) -> _World:
    built = _world(tmp_path / "lifecycle", binary, skills)
    installed = _apm(built, "install", *_TARGET)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    return built


def test_update_dry_run_lists_added_removed_and_changed_primitives(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _installed(tmp_path, apm_binary_path)
    _publish_v2(world)
    root = world.consumer.root
    modules_before = _tree_bytes(root / "apm_modules")
    lock_before = (root / "apm.lock.yaml").read_bytes()

    preview = _apm(world, "update", "--dry-run", *_TARGET)

    assert preview.returncode == 0, preview.stdout + preview.stderr
    lines = _plan_lines(preview.stdout)
    assert "skills: +new-skill" in lines, preview.stdout
    assert "agents: -old-agent" in lines, preview.stdout
    assert "instructions: ~rules" in lines, preview.stdout
    assert not any(line.startswith("files:") for line in lines), preview.stdout
    # The preview publish is rolled back: nothing it fetched stays behind.
    assert _tree_bytes(root / "apm_modules") == modules_before
    assert (root / "apm.lock.yaml").read_bytes() == lock_before


def test_update_apply_lists_the_same_primitive_changes(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _installed(tmp_path, apm_binary_path)
    _publish_v2(world)

    applied = _apm(world, "update", "--yes", *_TARGET)

    assert applied.returncode == 0, applied.stdout + applied.stderr
    lines = _plan_lines(applied.stdout)
    for line in ("skills: +new-skill", "agents: -old-agent", "instructions: ~rules"):
        assert lines.count(line) == 1, applied.stdout
    claude = world.consumer.root / ".claude"
    assert (claude / "skills" / "new-skill" / "SKILL.md").is_file()
    assert not (claude / "agents" / "old-agent.md").exists()


def test_update_with_no_primitive_change_says_so(tmp_path: Path, apm_binary_path: Path) -> None:
    world = _installed(tmp_path, apm_binary_path)
    (world.repository.worktree / "README.md").write_text("Docs only.\n", encoding="utf-8")
    world.repositories.commit(world.repository, message="docs")

    preview = _apm(world, "update", "--dry-run", *_TARGET)

    assert preview.returncode == 0, preview.stdout + preview.stderr
    lines = _plan_lines(preview.stdout)
    assert lines.count("no primitive changes") == 1, preview.stdout
    assert not any(line.startswith(("skills:", "agents:", "instructions:")) for line in lines)


def test_update_without_a_local_old_copy_lists_names_and_never_claims_no_change(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _installed(tmp_path, apm_binary_path)
    _publish_v2(world)
    import shutil

    shutil.rmtree(world.consumer.root / "apm_modules")

    preview = _apm(world, "update", "--dry-run", *_TARGET)

    assert preview.returncode == 0, preview.stdout + preview.stderr
    lines = _plan_lines(preview.stdout)
    assert "skills: +new-skill" in lines, preview.stdout
    assert "agents: -old-agent" in lines, preview.stdout
    assert lines.count(_BY_NAME) == 1, preview.stdout
    assert "no primitive changes" not in lines, preview.stdout


def test_update_plan_primitive_changes_add_no_git_traffic(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _installed(tmp_path, apm_binary_path)
    """The indexes read what resolve already fetched: git traffic equals main's.

    main 6710c8e8 runs 12 upload-pack calls for this cold ``update --dry-run``.
    """
    _publish_v2(world)
    trace = tmp_path / "git-trace.txt"
    world.environment["GIT_TRACE"] = str(trace)
    try:
        preview = _apm(world, "update", "--dry-run", *_TARGET)
    finally:
        world.environment.pop("GIT_TRACE")

    assert preview.returncode == 0, preview.stdout + preview.stderr
    assert "skills: +new-skill" in _plan_lines(preview.stdout), preview.stdout
    assert trace.read_text(encoding="utf-8").count("upload-pack") == 12


def test_update_with_an_edited_local_copy_lists_by_name_without_phantom_changes(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The old copy counts only when it matches the lock; an edit is not a change."""
    world = _installed(tmp_path, apm_binary_path)
    (world.repository.worktree / "README.md").write_text("Docs only.\n", encoding="utf-8")
    world.repositories.commit(world.repository, message="docs")
    copies = list((world.consumer.root / "apm_modules").rglob("rules.instructions.md"))
    assert copies, "the installed copy holds the instruction"
    copies[0].write_text("edited by hand\n", encoding="utf-8")

    preview = _apm(world, "update", "--dry-run", *_TARGET)

    assert preview.returncode == 0, preview.stdout + preview.stderr
    lines = _plan_lines(preview.stdout)
    assert lines.count(_BY_NAME) == 1, preview.stdout
    assert not any(line.startswith(("skills:", "agents:", "instructions:")) for line in lines)
    assert "no primitive changes" not in lines, preview.stdout


def test_update_previews_the_new_copy_under_the_manifest_skills_selection(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The old copy is read under the lock's selection, the new one under the manifest's."""
    from apm_cli.utils.yaml_io import dump_yaml, load_yaml

    world = _installed(tmp_path, apm_binary_path, skills=("keep",))
    manifest = load_yaml(world.consumer.manifest_path)
    for dependency in manifest["dependencies"]["apm"]:
        dependency["skills"] = ["*"]
    dump_yaml(manifest, world.consumer.manifest_path)
    _publish_v2(world)

    preview = _apm(world, "update", "--dry-run", *_TARGET)

    assert preview.returncode == 0, preview.stdout + preview.stderr
    lines = _plan_lines(preview.stdout)
    assert "skills: +new-skill" in lines, preview.stdout
    assert "no primitive changes" not in lines, preview.stdout
