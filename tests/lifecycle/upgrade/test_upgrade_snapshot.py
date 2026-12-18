"""The upgrade lane's snapshot drops caches by exact location only (#5515 O17)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.lifecycle.upgrade import oracles
from tests.lifecycle.upgrade.lane import snapshot

pytestmark = [
    pytest.mark.component,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-upgrade.previous_release_state_accepted"),
]


def test_a_deployed_folder_named_like_a_cache_is_still_snapshotted(tmp_path: Path) -> None:
    project, home = tmp_path / "project", tmp_path / "home"
    deployed = (
        ".claude/skills/cache/SKILL.md",
        ".claude/skills/logs/SKILL.md",
        ".agents/skills/apm_modules/SKILL.md",
        ".github/instructions/__pycache__.instructions.md",
    )
    for rel in deployed:
        (project / rel).parent.mkdir(parents=True, exist_ok=True)
        (project / rel).write_text("x\n", encoding="ascii")
    for rel in ("apm_modules/fixture-org/pkg/apm.yml", ".git/HEAD"):
        (project / rel).parent.mkdir(parents=True, exist_ok=True)
        (project / rel).write_text("x\n", encoding="ascii")
    (home / ".apm" / "cache").mkdir(parents=True)
    (home / ".apm" / "cache" / "blob").write_text("x\n", encoding="ascii")
    state = snapshot({"project": project, "home": home})
    assert sorted(state) == sorted(f"project/{rel}" for rel in deployed)


def _world(root: Path, links: dict[str, str]) -> dict[str, bytes]:
    project = root / "project"
    (project / ".claude" / "rules").mkdir(parents=True)
    (project / ".claude" / "rules" / "a.md").write_text("a\n", encoding="ascii")
    (project / ".claude" / "rules" / "c.md").write_text("c\n", encoding="ascii")
    for name, target in links.items():
        (project / ".claude" / "rules" / name).symlink_to(target)
    return snapshot({"project": project})


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
@pytest.mark.parametrize(
    ("control", "upgraded", "finding"),
    [
        ({}, {"b.md": "missing.md"}, "U2 added: project/.claude/rules/b.md@symlink"),
        (
            {"b.md": "a.md"},
            {"b.md": "c.md"},
            "U2 bytes changed: project/.claude/rules/b.md@symlink",
        ),
        ({"b.md": "a.md"}, {"b.md": "a.md"}, None),
    ],
    ids=["added", "repointed", "unchanged"],
)
def test_u2_sees_a_symbolic_link_by_kind_and_target(
    tmp_path: Path, control: dict[str, str], upgraded: dict[str, str], finding: str | None
) -> None:
    fresh = _world(tmp_path / "control", control)
    after = _world(tmp_path / "upgraded", upgraded)
    link = tmp_path / "upgraded" / "project" / ".claude" / "rules" / "b.md"
    assert link.is_symlink() == bool(upgraded)
    found = oracles.u2_control_equality(after, fresh, roots=(str(tmp_path), str(tmp_path)))
    assert found == ([finding] if finding else [])
