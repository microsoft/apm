"""A walk kept for one locked operation never outlives a publish at the same path (#5990)."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.integration import skill_discovery
from apm_cli.integration.skill_discovery import discover_skills

pytestmark = [
    pytest.mark.component,
    pytest.mark.integration,
    pytest.mark.promise("P-OWN-authorized-deployable-source-paths"),
]


def _skill(root: Path, relative: str) -> Path:
    folder = root / relative
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {folder.name}\ndescription: does {folder.name}\n---\nBody\n", encoding="utf-8"
    )
    return folder


def test_publishing_a_new_tree_at_the_same_path_is_walked_again(tmp_path: Path) -> None:
    from apm_cli.install.resolution_staging import ResolutionStagingSession

    modules = tmp_path / "apm_modules"
    live = modules / "org" / "repo"
    _skill(live, ".claude/skills/old")
    with skill_discovery.discovery_run():
        assert list(discover_skills(live).subpaths()) == ["old"]
        session = ResolutionStagingSession(modules)
        replacement = session.prepare_replacement(live)
        _skill(replacement, ".claude/skills/new")
        session.publish_replacement(replacement)
        assert (live / ".claude/skills/new/SKILL.md").exists()
        assert not (live / ".claude/skills/old").exists()
        assert list(discover_skills(live).subpaths()) == ["new"]
