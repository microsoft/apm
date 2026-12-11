"""Red-first cells: package detection and skill routing use the discovery owner (#5990).

These fail on main, where detection only knows a root SKILL.md and
``skills/<name>/SKILL.md``; they pass once format detection, skill routing
and the deployable source plan consume ``discover_skills``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.integration.skill_integrator import SkillIntegrator
from apm_cli.models.validation import PackageType, detect_package_type

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-authorized-deployable-source-paths"),
]


def _skill(root: Path, relative: str) -> None:
    folder = root / relative
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {folder.name}\ndescription: does {folder.name}\n---\n", encoding="utf-8"
    )


@pytest.mark.parametrize(
    "relative",
    [
        ".claude/skills/review",
        ".agents/skills/review",
        "skills/.curated/review",
        "skills/productivity/review",
        "ark/type/skills/review",
    ],
)
def test_npx_layouts_are_skill_bundles(tmp_path: Path, relative: str) -> None:
    _skill(tmp_path, relative)
    package_type, _ = detect_package_type(tmp_path)
    assert package_type is PackageType.SKILL_BUNDLE
    routes = SkillIntegrator.skill_source_paths(tmp_path, package_type)
    assert routes == {"review": tmp_path / relative}


def test_legacy_bundle_routes_are_unchanged(tmp_path: Path) -> None:
    _skill(tmp_path, "skills/review")
    package_type, _ = detect_package_type(tmp_path)
    assert package_type is PackageType.SKILL_BUNDLE
    assert SkillIntegrator.skill_source_paths(tmp_path, package_type) == {
        "review": tmp_path / "skills/review"
    }
