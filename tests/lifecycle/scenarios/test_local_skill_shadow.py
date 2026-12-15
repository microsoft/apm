"""A project skill that shadows a dependency skill replays everywhere (#5962).

PROMISE: P-INV-I1 -- the lockfile matches the deployed files: the project's
shadowing skill is recorded under the project with the project's bytes, never
under the dependency (source: docs/src/content/docs/reference/cli/install.md,
"Local files win on collision").
PROMISE: P-INV-I3 -- `install --frozen` agrees with what a plain install
recorded: a clean checkout replays without a hash mismatch.
CELL: OP=install SRC=local-path PRIM=skill SCOPE=project GATE=policy-allow
DEPLOYED={none, committed} FROZEN={no, yes}; the dependency ships a skill
with the same name as one in the project's .apm/skills.
"""

from __future__ import annotations

import hashlib
import shutil

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import use_policy
from tests.lifecycle.world.contract import World
from tests.utils.lifecycle_state import LifecycleStateSnapshot

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I1", "P-INV-I2", "P-INV-I3", "P-INV-I7"),
]

_PROJECT = b"---\nname: review\ndescription: Project override.\n---\nPROJECT\n"
_UPSTREAM = b"---\nname: review\ndescription: Upstream review skill.\n---\nUPSTREAM\n"
_SKILL = ".claude/skills/review/SKILL.md"
_NOTES = ".claude/skills/review/references/notes.md"


def _world(world: World) -> None:
    dep = world.project.parent / "acme"
    (dep / ".apm" / "skills" / "review" / "references").mkdir(parents=True)
    (dep / "apm.yml").write_text("name: acme\nversion: 1.0.0\n", encoding="ascii")
    (dep / ".apm" / "skills" / "review" / "SKILL.md").write_bytes(_UPSTREAM)
    (dep / ".apm" / "skills" / "review" / "references" / "notes.md").write_bytes(b"notes\n")
    (world.project / ".apm" / "skills" / "review").mkdir(parents=True)
    (world.project / ".apm" / "skills" / "review" / "SKILL.md").write_bytes(_PROJECT)
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["targets"] = ["claude"]
    manifest.setdefault("dependencies", {})["apm"] = ["../acme"]
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    use_policy(world, "allow")


def _sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _snapshot(world: World) -> LifecycleStateSnapshot:
    return LifecycleStateSnapshot.capture(world.project, targets=("claude",))


def test_a_shadowing_project_skill_is_recorded_as_the_projects_and_replays(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    _world(world)

    first = driver.run(world, ("install",))
    assert first.returncode == 0, (first.stdout, first.stderr)
    assert (world.project / _SKILL).read_bytes() == _PROJECT
    # (c) the dependency's copy is shadowed, so none of its files mix in.
    assert not (world.project / _NOTES).exists()
    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    # (d) the dependency never claims the project's path or its hash.
    (dep,) = lock["dependencies"]
    assert _SKILL not in (dep.get("deployed_files") or [])
    assert _SKILL not in (dep.get("deployed_file_hashes") or {})
    # I1: the project's entry records the project's bytes.
    assert lock["local_deployed_file_hashes"][_SKILL] == _sha(_PROJECT)
    installed = _snapshot(world)

    # (a) a clean checkout replays with --frozen.
    shutil.rmtree(world.project / ".claude")
    shutil.rmtree(world.project / "apm_modules")
    frozen = driver.run(world, ("install", "--frozen"))
    assert frozen.returncode == 0, (frozen.stdout, frozen.stderr)
    assert "do not match the hashes" not in frozen.stdout + frozen.stderr
    assert _snapshot(world) == installed

    # (b) another machine: a fresh APM home, the deployed files committed.
    shutil.rmtree(world.apm_home, ignore_errors=True)
    shutil.rmtree(world.project / "apm_modules")
    cold = driver.run(world, ("install",))
    assert cold.returncode == 0, (cold.stdout, cold.stderr)
    assert "no trustworthy local deployment baseline" not in cold.stdout + cold.stderr
    assert (world.project / _SKILL).read_bytes() == _PROJECT
    assert not (world.project / _NOTES).exists()
    # I2: a converged repeat changes nothing.
    assert _snapshot(world) == installed


def test_a_project_installed_before_the_fix_keeps_its_skill_and_heals_the_lock(
    lifecycle_world: World,
) -> None:
    """An older lock claimed the project's skill for the dependency; the next install heals it."""
    world = lifecycle_world
    _world(world)
    first = driver.run(world, ("install",))
    assert first.returncode == 0, (first.stdout, first.stderr)
    # The shape an older build left: the dependency claims the shadowed skill,
    # with the project's hash, and its reference file sits beside it.
    notes = world.project / _NOTES
    notes.parent.mkdir(parents=True)
    notes.write_bytes(b"notes\n")
    lock_path = world.project / "apm.lock.yaml"
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    (dep,) = lock["dependencies"]
    claimed = [".claude/skills/review", _SKILL, _NOTES]
    dep["deployed_files"] = sorted({*(dep.get("deployed_files") or []), *claimed})
    dep["deployed_file_hashes"] = {
        **(dep.get("deployed_file_hashes") or {}),
        _SKILL: _sha(_PROJECT),
        _NOTES: _sha(b"notes\n"),
    }
    lock_path.write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")

    healed = driver.run(world, ("install",))
    assert healed.returncode == 0, (healed.stdout, healed.stderr)
    assert (world.project / _SKILL).read_bytes() == _PROJECT
    # No receipt names the leaked file and the dependency's locked render runs
    # without it, so the evidence disproves the claim: the file is left in
    # place and named once, and its claim leaves the lock (#5865).
    assert notes.exists()
    dropped = f"Dropped lock claim for {_NOTES}: APM did not write it; the file is kept."
    assert healed.stdout.count(dropped) == 1, healed.stdout
    assert f"Kept {_NOTES}" not in healed.stdout, healed.stdout
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    (dep,) = lock["dependencies"]
    # The project's path is the project's; the leaked file is no one's.
    assert _SKILL not in (dep.get("deployed_files") or [])
    assert _SKILL not in (dep.get("deployed_file_hashes") or {})
    assert _NOTES not in (dep.get("deployed_files") or [])
    assert _NOTES not in (dep.get("deployed_file_hashes") or {})
    assert lock["local_deployed_file_hashes"][_SKILL] == _sha(_PROJECT)
    healed_state = _snapshot(world)
    again = driver.run(world, ("install",))
    assert again.returncode == 0, (again.stdout, again.stderr)
    # No claim is left to judge: the next install is silent about the file.
    assert _NOTES not in again.stdout, again.stdout
    assert _snapshot(world) == healed_state
    # The printed hint: delete it if you no longer need it.
    notes.unlink()
    resolved = driver.run(world, ("install",))
    assert resolved.returncode == 0, (resolved.stdout, resolved.stderr)
    audit = driver.run(world, ("audit", "--ci"))
    assert audit.returncode == 0, (audit.stdout, audit.stderr)


def _skill_dir(root, name: str, body: bytes) -> None:
    (root / name).mkdir(parents=True)
    (root / name / "SKILL.md").write_bytes(body)


def _skill(name: str, text: str) -> bytes:
    return f"---\nname: {name}\ndescription: {text}.\n---\n{text}\n".encode("ascii")


def test_an_unrelated_root_skills_dir_in_the_project_shadows_nothing(
    lifecycle_world: World,
) -> None:
    """Only skills the project deploys from .apm/skills shadow; a root skills/ dir does not."""
    world = lifecycle_world
    _world(world)
    dep_skills = world.project.parent / "acme" / ".apm" / "skills"
    _skill_dir(dep_skills, "example", _skill("example", "UPSTREAM-EXAMPLE"))
    _skill_dir(world.project / "skills", "example", _skill("example", "PROJECT-ROOT-EXAMPLE"))

    result = driver.run(world, ("install",))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert (world.project / _SKILL).read_bytes() == _PROJECT
    assert not (world.project / _NOTES).exists()
    example = world.project / ".claude/skills/example/SKILL.md"
    assert example.read_bytes() == _skill("example", "UPSTREAM-EXAMPLE")
    audit = driver.run(world, ("audit", "--ci"))
    assert audit.returncode == 0, (audit.stdout, audit.stderr)


def test_a_root_skill_dependency_named_like_the_project_skill_is_shadowed(
    lifecycle_world: World,
) -> None:
    """A dependency that is itself one skill (root SKILL.md) is shadowed by its deployed name."""
    world = lifecycle_world
    dep = world.project.parent / "review"
    (dep / "references").mkdir(parents=True)
    (dep / "SKILL.md").write_bytes(_UPSTREAM)
    (dep / "references" / "notes.md").write_bytes(b"notes\n")
    (world.project / ".apm" / "skills" / "review").mkdir(parents=True)
    (world.project / ".apm" / "skills" / "review" / "SKILL.md").write_bytes(_PROJECT)
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["targets"] = ["claude"]
    manifest.setdefault("dependencies", {})["apm"] = ["../review"]
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    use_policy(world, "allow")

    result = driver.run(world, ("install",))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert (world.project / _SKILL).read_bytes() == _PROJECT
    assert not (world.project / _NOTES).exists()
    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    (locked,) = lock["dependencies"]
    assert not any(
        p.startswith(".claude/skills/review") for p in locked.get("deployed_files") or []
    )
    installed = _snapshot(world)
    shutil.rmtree(world.project / ".claude")
    shutil.rmtree(world.project / "apm_modules")
    frozen = driver.run(world, ("install", "--frozen"))
    assert frozen.returncode == 0, (frozen.stdout, frozen.stderr)
    assert _snapshot(world) == installed


def test_audit_agrees_with_install_and_still_checks_every_unshadowed_file(
    lifecycle_world: World,
) -> None:
    """Audit replays the same shadow decision as install, and nothing else is skipped."""
    world = lifecycle_world
    _world(world)
    dep_skills = world.project.parent / "acme" / ".apm" / "skills"
    # A prefix of the shadowed name: an exact-match rule must still deploy it.
    _skill_dir(dep_skills, "review-lint", _skill("review-lint", "LINT"))

    result = driver.run(world, ("install",))
    assert result.returncode == 0, (result.stdout, result.stderr)
    lint = world.project / ".claude/skills/review-lint/SKILL.md"
    assert lint.read_bytes() == _skill("review-lint", "LINT")
    # (a) bare audit and audit --ci agree with the install: nothing drifted.
    bare = driver.run(world, ("audit",))
    assert bare.returncode == 0, (bare.stdout, bare.stderr)
    assert "unintegrated" not in bare.stdout + bare.stderr
    ci = driver.run(world, ("audit", "--ci"))
    assert ci.returncode == 0, (ci.stdout, ci.stderr)

    # (b) the dependency's other skill is still checked.
    lint.write_bytes(lint.read_bytes() + b"edited\n")
    edited = driver.run(world, ("audit", "--ci"))
    assert edited.returncode == 1, (edited.stdout, edited.stderr)
    assert "review-lint" in edited.stdout + edited.stderr
    lint.write_bytes(_skill("review-lint", "LINT"))

    # The project's own skill is still checked against the lock.
    skill = world.project / _SKILL
    skill.write_bytes(_PROJECT + b"planted\n")
    planted = driver.run(world, ("audit", "--ci"))
    assert planted.returncode == 1, (planted.stdout, planted.stderr)
    assert "review" in planted.stdout + planted.stderr


def test_a_project_skill_dir_without_skill_md_shadows_nothing(lifecycle_world: World) -> None:
    """A declared but undeployable project skill leaves the dependency's skill in place."""
    world = lifecycle_world
    _world(world)
    project_skill = world.project / ".apm" / "skills" / "review"
    (project_skill / "SKILL.md").unlink()
    (project_skill / "draft.txt").write_bytes(b"draft\n")

    result = driver.run(world, ("install",))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert (world.project / _SKILL).read_bytes() == _UPSTREAM
    assert (world.project / _NOTES).exists()
    ci = driver.run(world, ("audit", "--ci"))
    assert ci.returncode == 0, (ci.stdout, ci.stderr)


def test_a_refused_project_skill_shadows_nothing_and_the_dependency_skill_is_audited(
    lifecycle_world: World,
) -> None:
    """A project SKILL.md the plan refuses (a link out of the project) deploys nothing."""
    world = lifecycle_world
    _world(world)
    outside = world.project.parent / "outside-SKILL.md"
    outside.write_bytes(_PROJECT)
    project_skill = world.project / ".apm" / "skills" / "review" / "SKILL.md"
    project_skill.unlink()
    project_skill.symlink_to(outside)

    result = driver.run(world, ("install",))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert (world.project / _SKILL).read_bytes() == _UPSTREAM
    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    (dep,) = lock["dependencies"]
    assert _SKILL in (dep.get("deployed_files") or [])
    skill = world.project / _SKILL
    skill.write_bytes(_UPSTREAM + b"edited\n")
    edited = driver.run(world, ("audit", "--ci"))
    assert edited.returncode == 1, (edited.stdout, edited.stderr)
    assert _SKILL in edited.stdout + edited.stderr


@pytest.mark.parametrize(
    ("project_dir", "dep_dir"),
    [("review_lint", "review-lint"), ("review-lint", "review_lint")],
    ids=["project-raw", "dependency-raw"],
)
def test_a_project_skill_shadows_a_dependency_skill_with_the_same_deployed_name(
    lifecycle_world: World, project_dir: str, dep_dir: str
) -> None:
    """Names compare as deployed: review_lint and review-lint both deploy as review-lint."""
    world = lifecycle_world
    _world(world)
    dep_skill = world.project.parent / "acme" / ".apm" / "skills" / dep_dir
    _skill_dir(dep_skill.parent, dep_dir, _skill(dep_dir, "UPSTREAM-LINT"))
    (dep_skill / "references").mkdir()
    (dep_skill / "references" / "lint.md").write_bytes(b"lint notes\n")
    project_skill = _skill(project_dir, "PROJECT-LINT")
    _skill_dir(world.project / ".apm" / "skills", project_dir, project_skill)

    result = driver.run(world, ("install",))
    assert result.returncode == 0, (result.stdout, result.stderr)
    deployed = world.project / ".claude/skills/review-lint"
    assert (deployed / "SKILL.md").read_bytes() == project_skill
    assert not (deployed / "references").exists()
    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    (dep,) = lock["dependencies"]
    claimed = dep.get("deployed_files") or []
    assert not any(path.startswith(".claude/skills/review-lint") for path in claimed)
    ci = driver.run(world, ("audit", "--ci"))
    assert ci.returncode == 0, (ci.stdout, ci.stderr)


def test_a_native_plugin_dependency_first_does_not_disable_shadowing(
    lifecycle_world: World,
) -> None:
    """The project's skills shadow every loose dependency, whatever the dependency order."""
    world = lifecycle_world
    _world(world)
    plugin = world.project.parent / "aaa-plugin"
    (plugin / ".claude-plugin").mkdir(parents=True)
    (plugin / ".claude-plugin" / "plugin.json").write_text(
        '{"name": "aaa-plugin", "version": "1.0.0", "description": "Native plugin."}\n',
        encoding="ascii",
    )
    _skill_dir(plugin / "skills", "aaa-plugin", _skill("aaa-plugin", "PLUGIN"))
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["dependencies"]["apm"] = ["../aaa-plugin", "../acme"]
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")

    result = driver.run(world, ("install",))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert (world.project / _SKILL).read_bytes() == _PROJECT
    assert not (world.project / _NOTES).exists()
    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    acme = next(d for d in lock["dependencies"] if "acme" in str(d.get("repo_url")))
    assert _SKILL not in (acme.get("deployed_files") or [])
    ci = driver.run(world, ("audit", "--ci"))
    assert ci.returncode == 0, (ci.stdout, ci.stderr)
