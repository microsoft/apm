"""A personal harness whose deploy root is a symlink never fails the team install (#7633).

Docs (reference/cli/targets.md): "A personal harness never fails the team
install." A developer links ``.claude/skills -> ../.agents/skills`` so Claude
reads the team's agent skills, and has Claude installed in HOME, so APM detects
``claude`` as a personal harness. Deployment refuses to write through a link;
that refusal must withhold the personal harness alone, under one ``[!]`` line
naming the link and ``apm targets remove claude --local``, while the team
targets deploy and the lockfile is written. Both printed remedies are run.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.lifecycle.team_world import Dev, TeamWorld

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise(
        "P-LAW-outcome.unusable_personal_record_never_fails_team_install",
        "P-TEAM-T6",
        "P-INV-I2",
        "P-INV-I3",
        "P-INV-I5",
    ),
    pytest.mark.skipif(os.name == "nt", reason="a directory symlink needs privileges on Windows"),
]

_SKILL = "---\nname: review\ndescription: Review\n---\nReview the change.\n"
_TEAM_SKILL = ".agents/skills/review/SKILL.md"
_CLAUDE_SKILL = ".claude/skills/review/SKILL.md"
_LINK = ".claude/skills"
_REMEDY = "apm targets remove claude --local"
# Files a first team install may write beside the deployed skill; nothing else.
_INSTALL_WRITES = frozenset({"apm.lock.yaml", ".gitattributes", ".gitignore"})

FLAGS = {"declared": (), "target-flag": ("--target", "agent-skills")}


def _team(world: TeamWorld) -> None:
    ana = world.dev("ana")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [agent-skills]\n"
        "dependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    ana.commit_push("team declares agent-skills")


def _govern(
    world: TeamWorld, dev: Dev, allow: tuple[str, ...] = ("agent-skills", "claude")
) -> None:
    """Enforce an org policy (block) that allows the team's and the personal harness."""
    org = "policy-7633"
    tree = world.root / f"policy-src-{org}"
    tree.mkdir()
    document = {
        "name": org,
        "version": "1.0",
        "enforcement": "block",
        "compilation": {"target": {"allow": list(allow)}},
    }
    (tree / "apm-policy.yml").write_text(yaml.safe_dump(document), encoding="utf-8")
    world.base.services.publish(f"{org}/.github", tree, tag=None)
    url = f"https://github.com/{org}/consumer.git"
    subprocess.run(
        ("git", "-C", str(dev.project), "remote", "set-url", "origin", url),
        env=dev.env,
        check=True,
    )
    status = dev.apm("policy", "status", "--check", "--json")
    assert status.returncode == 0 and '"outcome": "found"' in status.stdout, _args(status)


def _developer(world: TeamWorld, *, linked: bool = True) -> Dev:
    """Bob has Claude in HOME; his clone links Claude's skills folder to the team's.
    His remote is governed by an enforced org policy (policy ON)."""
    bob = world.dev("bob", harness="claude")
    _govern(world, bob)
    (bob.project / ".agents" / "skills").mkdir(parents=True)
    (bob.project / ".claude").mkdir()
    if linked:
        (bob.project / _LINK).symlink_to("../.agents/skills", target_is_directory=True)
    return bob


def _args(result) -> tuple:
    return (result.command, result.returncode, result.stdout[-3000:], result.stderr[-3000:])


def _claude_warnings(result) -> list[str]:
    lines = (result.stdout + result.stderr).splitlines()
    return [line for line in lines if line.startswith("[!]") and "claude" in line]


def _team_state(bob: Dev) -> dict[str, str]:
    return {
        path: digest
        for path, digest in bob.snapshot().items()
        if not path.startswith(".apm-local/")
    }


@pytest.mark.parametrize("flags", list(FLAGS.values()), ids=list(FLAGS))
def test_a_symlinked_personal_root_is_withheld_and_the_team_installs(
    tmp_path: Path, lifecycle_world, flags: tuple[str, ...]
) -> None:
    world = TeamWorld(tmp_path, base=lifecycle_world)
    _team(world)
    bob = _developer(world)
    before = bob.snapshot()

    result = bob.apm("install", *flags)

    args = _args(result)
    assert result.returncode == 0, ("TEAM-INSTALL-FAILED by a personal harness", args)
    after = bob.snapshot()
    assert (bob.project / _TEAM_SKILL).read_text(encoding="utf-8") == _SKILL, args
    assert (bob.project / "apm.lock.yaml").is_file(), ("no lockfile written", args)
    assert ".claude/" not in (bob.project / "apm.lock.yaml").read_text(encoding="utf-8"), args
    assert after[_LINK] == before[_LINK] == "symlink:../.agents/skills", args
    changed = {p for p in set(before) | set(after) if before.get(p) != after.get(p)}
    stray = sorted(
        p
        for p in changed
        if p not in _INSTALL_WRITES
        and not p.startswith(".agents/skills/review/")
        and not p.startswith(".apm-local/")
    )
    assert not stray, ("I5 the install wrote outside the team set", stray, args)
    warnings = _claude_warnings(result)
    assert len(warnings) == 1, ("exactly one [!] line must name the withheld harness", args)
    assert _LINK in warnings[0] and _REMEDY in warnings[0], (warnings, args)
    assert "[x]" not in result.stdout + result.stderr, args

    repeat = bob.apm("install", *flags)
    assert repeat.returncode == 0, _args(repeat)
    assert bob.snapshot() == after, ("I2 a converged install changed bytes", _args(repeat))
    frozen = bob.apm("install", "--frozen", *flags)
    assert frozen.returncode == 0, _args(frozen)
    assert bob.snapshot() == after, ("I2 a frozen install changed bytes", _args(frozen))
    audit = bob.apm("audit", "--ci")
    assert audit.returncode == 0, ("I3 audit --ci disagrees with install", _args(audit))


def test_the_printed_targets_remove_remedy_silences_the_warning(
    tmp_path: Path, lifecycle_world
) -> None:
    world = TeamWorld(tmp_path, base=lifecycle_world)
    _team(world)
    bob = _developer(world)
    first = bob.apm("install")
    assert first.returncode == 0, _args(first)
    team_state = _team_state(bob)
    (warning,) = _claude_warnings(first)
    printed = re.search(r"`(apm [^`]+)`", warning)
    assert printed is not None and printed.group(1) == _REMEDY, (warning, _args(first))

    removed = bob.apm(*shlex.split(printed.group(1))[1:])
    assert removed.returncode == 0, _args(removed)
    again = bob.apm("install")

    args = _args(again)
    assert again.returncode == 0, args
    assert _claude_warnings(again) == [], ("the remedy did not stop the warning", args)
    assert _team_state(bob) == team_state, ("I5 the remedy changed team files", args)


def test_the_printed_regular_directory_remedy_deploys_the_personal_harness(
    tmp_path: Path, lifecycle_world
) -> None:
    world = TeamWorld(tmp_path, base=lifecycle_world)
    _team(world)
    bob = _developer(world)
    first = bob.apm("install")
    assert first.returncode == 0, _args(first)

    (bob.project / _LINK).unlink()
    (bob.project / _LINK).mkdir()
    again = bob.apm("install")

    args = _args(again)
    assert again.returncode == 0, args
    assert _claude_warnings(again) == [], args
    assert (bob.project / _CLAUDE_SKILL).read_text(encoding="utf-8") == _SKILL, args
    assert (bob.project / _TEAM_SKILL).read_text(encoding="utf-8") == _SKILL, args


def test_control_a_regular_claude_folder_deploys_the_personal_harness(
    tmp_path: Path, lifecycle_world
) -> None:
    """Negative control, green on main: with no link the personal harness deploys silently."""
    world = TeamWorld(tmp_path, base=lifecycle_world)
    _team(world)
    bob = _developer(world, linked=False)

    result = bob.apm("install")

    args = _args(result)
    assert result.returncode == 0, args
    assert _claude_warnings(result) == [], args
    assert (bob.project / _CLAUDE_SKILL).read_text(encoding="utf-8") == _SKILL, args
    assert (bob.project / _TEAM_SKILL).read_text(encoding="utf-8") == _SKILL, args


def test_a_harness_named_by_target_flag_keeps_the_refusal(tmp_path: Path, lifecycle_world) -> None:
    """--target claude makes claude the run's own target, judged with the team: the
    symlink refusal stands, as on main, and the refused install writes nothing."""
    world = TeamWorld(tmp_path, base=lifecycle_world)
    _team(world)
    bob = _developer(world)
    before = bob.snapshot()

    result = bob.apm("install", "--target", "claude")

    args = _args(result)
    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, args
    assert "Refusing deployment through a symlinked path component: .claude/skills" in text, args
    assert bob.snapshot() == before, ("I7 a refused install changed the clone", args)
    assert not (bob.project / "apm.lock.yaml").exists(), args
    assert _claude_warnings(result) == [], args


# #7700: with --legacy-skill-paths, target roots are still validated in the default
# skill layout, where a personal Cursor deploys skills to .agents/skills. A team
# Claude install with .agents/skills linked must withhold that personal Cursor, as
# it does without the flag, instead of refusing the whole install.
_CLAUDE_TEAM_SKILL = ".claude/skills/review/SKILL.md"
_AGENTS_LINK = ".agents/skills"
_CURSOR_REMEDY = "apm targets remove cursor --local"
LEGACY = {"legacy-skill-paths": ("--legacy-skill-paths",), "default-layout": ()}


def _claude_team(world: TeamWorld) -> None:
    ana = world.dev("ana")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude]\n"
        "dependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    ana.commit_push("team declares claude")


def _cursor_developer(world: TeamWorld, *, linked: bool = True) -> Dev:
    """Carol has Cursor in HOME; her clone links .agents/skills to a shared folder."""
    carol = world.dev("carol", harness="cursor")
    _govern(world, carol, allow=("claude", "cursor"))
    (carol.project / "shared").mkdir()
    (carol.project / ".agents").mkdir()
    if linked:
        (carol.project / _AGENTS_LINK).symlink_to("../shared", target_is_directory=True)
    return carol


def _cursor_warnings(result) -> list[str]:
    lines = (result.stdout + result.stderr).splitlines()
    return [line for line in lines if line.startswith("[!]") and "cursor" in line]


@pytest.mark.parametrize("flags", list(LEGACY.values()), ids=list(LEGACY))
def test_a_personal_harness_behind_a_linked_agents_folder_is_withheld_in_either_layout(
    tmp_path: Path, lifecycle_world, flags: tuple[str, ...]
) -> None:
    world = TeamWorld(tmp_path, base=lifecycle_world)
    _claude_team(world)
    carol = _cursor_developer(world)
    before = carol.snapshot()

    result = carol.apm("install", *flags)

    args = _args(result)
    assert result.returncode == 0, ("TEAM-INSTALL-FAILED by a personal harness", args)
    after = carol.snapshot()
    assert (carol.project / _CLAUDE_TEAM_SKILL).read_text(encoding="utf-8") == _SKILL, args
    assert (carol.project / "apm.lock.yaml").is_file(), ("no lockfile written", args)
    assert after[_AGENTS_LINK] == before[_AGENTS_LINK] == "symlink:../shared", args
    assert not (carol.project / ".cursor" / "skills").exists(), args
    assert not any((carol.project / "shared").iterdir()), ("wrote through the link", args)
    warnings = _cursor_warnings(result)
    assert len(warnings) == 1, ("exactly one [!] line must name the withheld harness", args)
    assert _AGENTS_LINK in warnings[0] and _CURSOR_REMEDY in warnings[0], (warnings, args)
    assert "[x]" not in result.stdout + result.stderr, args

    repeat = carol.apm("install", *flags)
    assert repeat.returncode == 0, _args(repeat)
    assert carol.snapshot() == after, ("I2 a converged install changed bytes", _args(repeat))


def test_control_a_regular_agents_folder_deploys_the_personal_cursor_in_its_legacy_folder(
    tmp_path: Path, lifecycle_world
) -> None:
    """Negative control, green on main: with no link, --legacy-skill-paths deploys the
    personal Cursor to .cursor/skills beside the team's Claude skill."""
    world = TeamWorld(tmp_path, base=lifecycle_world)
    _claude_team(world)
    carol = _cursor_developer(world, linked=False)

    result = carol.apm("install", "--legacy-skill-paths")

    args = _args(result)
    assert result.returncode == 0, args
    assert _cursor_warnings(result) == [], args
    assert (carol.project / _CLAUDE_TEAM_SKILL).read_text(encoding="utf-8") == _SKILL, args
    assert (carol.project / ".cursor/skills/review/SKILL.md").read_text(
        encoding="utf-8"
    ) == _SKILL, args
