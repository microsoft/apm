"""Target roots APM creates (#6403, G-EMPTY-TARGET-DIRS): a refused install creates
none, so a refused run changes no user bytes (Law C) and an APM-created empty root
never reads as a harness the user has. A root the user already has stays, empty or not."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from apm_cli.integration.targets import KNOWN_TARGETS
from tests.lifecycle.harness_contract import USER
from tests.lifecycle.scenarios.test_harness_conformance import (
    _agent_plugin,
    _claude_plugin,
    _scene,
)
from tests.lifecycle.world import World

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
]


def _user_root(world: World, target: str) -> Path:
    return world.home / KNOWN_TARGETS[target].for_scope(user_scope=True).root_dir


def _refused_user_install(world: World, target: str):
    scene = _scene(world, target, USER)
    scene.package = Path(_agent_plugin(scene))
    scene.drop_dependencies()
    manifest = scene.manifest_root / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["apm"] = [str(scene.package)]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    return scene


@pytest.mark.lifecycle_smoke
def test_a_refused_user_install_creates_no_target_root(lifecycle_world: World) -> None:
    """The Agent Plugins dependency is skipped (exit 1): ~/.pi must not appear."""
    scene = _refused_user_install(lifecycle_world, "pi")
    root = _user_root(lifecycle_world, "pi")
    created = [p for p in (root, *root.parents) if p.is_relative_to(lifecycle_world.home)]
    assert not root.exists()

    result = scene.apm("install", expect=1)

    left = [p.relative_to(lifecycle_world.home).as_posix() for p in created if p.exists()]
    left = [p for p in left if p != "."]
    assert not left, f"refused install left {left}: {result.stdout}\n{result.stderr}"


def test_a_refused_user_install_keeps_a_root_the_user_already_has(
    lifecycle_world: World,
) -> None:
    """Negative control: an empty ~/.pi/agent the user made stays after the refusal."""
    scene = _refused_user_install(lifecycle_world, "pi")
    root = _user_root(lifecycle_world, "pi")
    root.mkdir(parents=True, exist_ok=True)

    scene.apm("install", expect=1)

    assert root.is_dir() and not any(root.iterdir())


def test_an_allowed_user_install_still_creates_its_target_root(lifecycle_world: World) -> None:
    """Negative control: a user install that deploys creates ~/.pi/agent with its files."""
    scene = _scene(lifecycle_world, "pi", USER)
    spec = _claude_plugin(scene)
    root = _user_root(lifecycle_world, "pi")

    scene.apm("install", spec)

    assert root.is_dir() and any(p.is_file() for p in root.rglob("*"))


_SKILL = "---\nname: alpha\ndescription: Team skill\n---\nAlpha.\n"
_RULE = '---\napplyTo: "**"\ndescription: Team rule\n---\nWrite the test first.\n'


def _claude_team(world, *, rule: bool):
    from tests.lifecycle.team_world import TeamWorld

    team = TeamWorld(world)
    ana = team.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write(".apm/skills/alpha/SKILL.md", _SKILL)
    if rule:
        ana.write(".apm/instructions/team.instructions.md", _RULE)
    ana.write("apm.yml", "name: team\nversion: 1.0.0\ntargets: [claude]\n")
    setup = ana.apm("install")
    assert setup.returncode == 0, setup.stdout + setup.stderr
    ana.commit_push("team setup")
    return team.dev("bob", harness="copilot")


def _personal_copilot_install(bob):
    added = bob.apm("targets", "add", "copilot", "--local")
    assert added.returncode == 0, added.stdout + added.stderr
    installed = bob.apm("install")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    return installed


def test_a_personal_install_that_deploys_nothing_to_github_creates_no_github(
    tmp_path: Path,
) -> None:
    """A claude-only team, a personal copilot: its skill lands in the shared
    .agents/skills, so nothing goes into .github, which must not appear (#6403)."""
    bob = _claude_team(tmp_path, rule=False)
    assert not (bob.project / ".github").exists()

    result = _personal_copilot_install(bob)

    assert not (bob.project / ".github").exists(), result.stdout + result.stderr


def test_a_personal_install_that_deploys_into_github_creates_it_with_its_files(
    tmp_path: Path,
) -> None:
    """Negative control: a team rule deploys for copilot under .github, so it exists."""
    bob = _claude_team(tmp_path, rule=True)

    result = _personal_copilot_install(bob)

    github = bob.project / ".github"
    files = [p for p in github.rglob("*") if p.is_file()] if github.is_dir() else []
    assert files, result.stdout + result.stderr


_SCOPED_RULE = '---\napplyTo: "**/*.py"\ndescription: Python rule\n---\nType every function.\n'
_HOOK = (
    '{"hooks": {"PreToolUse": [{"matcher": "Bash", '
    '"hooks": [{"type": "command", "command": "echo guard"}]}]}}\n'
)
_MCP = (
    "dependencies:\n  mcp:\n    - name: team-db\n      registry: false\n"
    "      transport: stdio\n      command: team-db-server\n"
)


@pytest.mark.parametrize(
    ("family", "target", "written"),
    [
        ("instructions", "claude", ".claude/rules/python.md"),
        ("hooks", "claude", ".claude/settings.json"),
        ("mcp", "cursor", ".cursor/mcp.json"),
    ],
)
def test_a_first_install_that_writes_creates_its_root_per_family(
    tmp_path: Path, family: str, target: str, written: str
) -> None:
    """Positive control for lazy roots (#7022, QL condition 3): a missing root is
    created by the first write of each family, instructions, hooks and MCP."""
    from tests.lifecycle.team_world import TeamWorld

    dev = TeamWorld(tmp_path).dev("ana", harness=target)
    manifest = f"name: team\nversion: 1.0.0\ntargets: [{target}]\n"
    if family == "instructions":
        dev.write(".apm/instructions/python.instructions.md", _SCOPED_RULE)
    elif family == "hooks":
        dev.write(".apm/hooks/guard.json", _HOOK)
    else:
        manifest += _MCP
    dev.write("apm.yml", manifest)
    root = dev.project / written.split("/", 1)[0]
    assert not root.exists()

    result = dev.apm("install")

    assert result.returncode == 0, result.stdout + result.stderr
    assert (dev.project / written).is_file(), result.stdout + result.stderr
