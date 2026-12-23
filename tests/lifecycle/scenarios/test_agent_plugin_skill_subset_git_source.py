"""A git-hosted Agent Plugin's skills selection: install, frozen and audit agree (#7511).

PROMISE: P-INV-I3 -- for a git-hosted Agent Plugin dependency with
``skills: [two]``, ``apm install``, ``apm install --frozen`` (with the package
cached and freshly fetched) and ``apm audit --ci`` exit 0 and agree, whether
``targets:`` skips the plugin (claude, codex) or deploys it (copilot, claude and
copilot); audit never reports a recorded skill as missing when the package holds
it. The local-path twin of these cells lives in
tests/integration/test_agent_plugin_skill_subset_audit_lifecycle.py.

PROMISE: P-INV-I2 -- a repeated install is a byte-for-byte no-op.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from apm_cli.agent_plugins.constants import PLUGIN_SCHEMA_ID
from apm_cli.utils.yaml_io import load_yaml
from tests.lifecycle import driver
from tests.lifecycle.world.scopes import use_policy

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-INV-I3", "P-INV-I2"),
]

_MISSING = "recorded skill subset path(s) not found in package tree"
_SLUG = "acme/ap-kit"
# shape -> (targets, whether a plain skill keeps the install non-empty while the plugin is skipped)
_SHAPES = {
    "skipped-claude": (("claude",), True),
    "skipped-codex": (("codex",), True),
    "copilot": (("copilot",), False),
    "claude-and-copilot": (("claude", "copilot"), False),
}


def _skill(name: str) -> str:
    return f"---\nname: {name}\ndescription: Skill {name}.\n---\n# {name}\n"


def _publish_plugin(world) -> None:
    tree = world.root / "src-ap-kit"
    (tree / "plugin.json").parent.mkdir(parents=True, exist_ok=True)
    (tree / "plugin.json").write_text(
        f'{{"$schema": "{PLUGIN_SCHEMA_ID}", "name": "ap-kit", "version": "1.0.0"}}\n',
        encoding="ascii",
    )
    for name in ("one", "two"):
        skill = tree / "skills" / name / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(_skill(name), encoding="ascii")
    world.services.publish(_SLUG, tree, tag="v1.0.0")


def _consumer(project: Path, targets: tuple[str, ...], plain: bool) -> None:
    if plain:
        solo = project / "vendor" / "solo" / "SKILL.md"
        solo.parent.mkdir(parents=True)
        solo.write_text(_skill("solo"), encoding="ascii")
    (project / "apm.yml").write_text(
        f"name: consumer\nversion: 1.0.0\ntargets: [{', '.join(targets)}]\n"
        "dependencies:\n  apm:\n"
        f"    - git: https://github.com/{_SLUG}.git\n      ref: v1.0.0\n      skills: [two]\n"
        + ("    - ./vendor/solo\n" if plain else ""),
        encoding="ascii",
    )


def _state(project: Path) -> dict[str, bytes]:
    """Every project file but git state and the package cache (apm_modules)."""
    return {
        path.relative_to(project).as_posix(): path.read_bytes()
        for path in sorted(project.rglob("*"))
        if path.is_file()
        and not path.is_symlink()
        and path.relative_to(project).parts[0] not in (".git", "apm_modules")
    }


def _evidence(result) -> str:
    return f"exit={result.returncode}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"


@pytest.mark.parametrize("shape", list(_SHAPES))
def test_a_git_hosted_skills_selected_plugin_installs_freezes_and_audits_alike(
    lifecycle_world, shape: str
) -> None:
    world = lifecycle_world
    use_policy(world, "allow")  # block-mode org policy, denying nothing installed here
    _publish_plugin(world)
    targets, plain = _SHAPES[shape]
    project = world.project
    _consumer(project, targets, plain)

    installed = driver.run(world, "install")
    assert installed.returncode == 0, _evidence(installed)
    lock = load_yaml(project / "apm.lock.yaml")
    row = next(dep for dep in lock["dependencies"] if "ap-kit" in str(dep.get("repo_url", "")))
    assert row["skill_subset"] == ["two"], row
    before = _state(project)

    audit = driver.run(world, "audit --ci")
    assert audit.returncode == 0, _evidence(audit)
    assert _MISSING not in audit.stdout + audit.stderr, _evidence(audit)
    noop = driver.run(world, "install --frozen")
    assert noop.returncode == 0, _evidence(noop)
    assert _state(project) == before, _evidence(noop)
    shutil.rmtree(project / "apm_modules")
    full = driver.run(world, "install --frozen")
    assert full.returncode == 0, ("frozen install from a fresh fetch", _evidence(full))
    assert _state(project) == before, _evidence(full)
    again = driver.run(world, "audit --ci")
    assert again.returncode == 0, _evidence(again)
    repeat = driver.run(world, "install")
    assert repeat.returncode == 0, _evidence(repeat)
    assert _state(project) == before, ("I2 a converged install changed bytes", _evidence(repeat))
