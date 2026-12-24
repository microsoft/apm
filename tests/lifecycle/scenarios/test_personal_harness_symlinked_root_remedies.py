"""Legacy skill paths: a linked .agents/skills never fails the team install (#7700).

Reported by @Shizoqua (fix in #7723). Team targets claude, a personal cursor in
HOME, and .agents/skills linked to ../shared, all under --legacy-skill-paths.
Neither harness deploys under .agents/skills in the legacy layout, yet the
install refused on that link; the personal cursor must be withheld alone, as it
is without the flag. Both printed remedies are run.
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

_REVIEW_SKILL_TEXT = "---\nname: review\ndescription: Review\n---\nReview the change.\n"
_LEGACY_FLAG = "--legacy-skill-paths"
_LINKED_AGENTS_ROOT = ".agents/skills"
_PRINTED_CURSOR_REMEDY = "apm targets remove cursor --local"
_PERSONAL_CURSOR_SKILL = ".cursor/skills/review/SKILL.md"
_TEAM_CLAUDE_SKILL = ".claude/skills/review/SKILL.md"


def _claude_only_team(world: TeamWorld) -> None:
    ana = world.dev("ana")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _REVIEW_SKILL_TEXT)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude]\n"
        "dependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    ana.commit_push("team declares claude")


def _linked_cursor_developer(world: TeamWorld) -> Dev:
    """Bob has Cursor in HOME (a personal harness) and links .agents/skills to
    ../shared. His remote is governed by an org policy allowing claude and cursor."""
    bob = world.dev("bob", harness="cursor")
    org = "policy-7700"
    tree = world.root / f"policy-src-{org}"
    tree.mkdir()
    document = {
        "name": org,
        "version": "1.0",
        "enforcement": "block",
        "compilation": {"target": {"allow": ["claude", "cursor"]}},
    }
    (tree / "apm-policy.yml").write_text(yaml.safe_dump(document), encoding="utf-8")
    world.base.services.publish(f"{org}/.github", tree, tag=None)
    url = f"https://github.com/{org}/consumer.git"
    subprocess.run(
        ("git", "-C", str(bob.project), "remote", "set-url", "origin", url),
        env=bob.env,
        check=True,
    )
    (bob.project / "shared").mkdir()
    (bob.project / ".agents").mkdir()
    (bob.project / _LINKED_AGENTS_ROOT).symlink_to("../shared", target_is_directory=True)
    return bob


def _remedy_cell_evidence(result) -> tuple:
    return (result.command, result.returncode, result.stdout[-3000:], result.stderr[-3000:])


def _personal_cursor_warnings(result) -> list[str]:
    lines = (result.stdout + result.stderr).splitlines()
    return [line for line in lines if line.startswith("[!]") and "cursor" in line]


def _remedy_cell_team_files(bob: Dev) -> dict[str, str]:
    return {
        path: digest
        for path, digest in bob.snapshot().items()
        if not path.startswith(".apm-local/")
    }


@pytest.mark.lifecycle_smoke  # record cells run in PR CI (#7700)
def test_legacy_paths_printed_targets_remove_remedy_silences_the_cursor_warning(
    tmp_path: Path, lifecycle_world
) -> None:
    world = TeamWorld(tmp_path, base=lifecycle_world)
    _claude_only_team(world)
    bob = _linked_cursor_developer(world)
    first = bob.apm("install", _LEGACY_FLAG)
    assert first.returncode == 0, (
        "TEAM-INSTALL-FAILED by a personal harness",
        _remedy_cell_evidence(first),
    )
    team_state = _remedy_cell_team_files(bob)
    (warning,) = _personal_cursor_warnings(first)
    assert _LINKED_AGENTS_ROOT in warning, (warning, _remedy_cell_evidence(first))
    printed = re.search(r"`(apm [^`]+)`", warning)
    assert printed is not None and printed.group(1) == _PRINTED_CURSOR_REMEDY, (
        warning,
        _remedy_cell_evidence(first),
    )

    removed = bob.apm(*shlex.split(printed.group(1))[1:])
    assert removed.returncode == 0, _remedy_cell_evidence(removed)
    again = bob.apm("install", _LEGACY_FLAG)

    args = _remedy_cell_evidence(again)
    assert again.returncode == 0, args
    assert _personal_cursor_warnings(again) == [], ("the remedy did not stop the warning", args)
    assert _remedy_cell_team_files(bob) == team_state, ("I5 the remedy changed team files", args)
    assert (bob.project / _TEAM_CLAUDE_SKILL).read_text(encoding="utf-8") == _REVIEW_SKILL_TEXT


@pytest.mark.lifecycle_smoke  # record cells run in PR CI (#7700)
def test_legacy_paths_regular_agents_directory_deploys_the_personal_cursor(
    tmp_path: Path, lifecycle_world
) -> None:
    world = TeamWorld(tmp_path, base=lifecycle_world)
    _claude_only_team(world)
    bob = _linked_cursor_developer(world)
    first = bob.apm("install", _LEGACY_FLAG)
    assert first.returncode == 0, (
        "TEAM-INSTALL-FAILED by a personal harness",
        _remedy_cell_evidence(first),
    )

    (bob.project / _LINKED_AGENTS_ROOT).unlink()
    (bob.project / _LINKED_AGENTS_ROOT).mkdir()
    again = bob.apm("install", _LEGACY_FLAG)

    args = _remedy_cell_evidence(again)
    assert again.returncode == 0, args
    assert _personal_cursor_warnings(again) == [], args
    assert (bob.project / _PERSONAL_CURSOR_SKILL).read_text(
        encoding="utf-8"
    ) == _REVIEW_SKILL_TEXT, args
    assert (bob.project / _TEAM_CLAUDE_SKILL).read_text(encoding="utf-8") == _REVIEW_SKILL_TEXT
