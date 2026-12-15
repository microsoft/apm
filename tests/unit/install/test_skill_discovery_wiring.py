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
    pytest.mark.unit,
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


def test_zero_valid_skills_is_not_a_package(tmp_path: Path) -> None:
    folder = tmp_path / ".claude/skills/broken"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text("---\nname: broken\n---\n", encoding="utf-8")
    package_type, _ = detect_package_type(tmp_path)
    assert package_type is PackageType.INVALID


def test_legacy_only_lenient_bundle_still_validates(tmp_path: Path) -> None:
    from apm_cli.models.validation import validate_apm_package

    (tmp_path / "skills/plain").mkdir(parents=True)
    (tmp_path / "skills/plain/SKILL.md").write_text("Plain body, no frontmatter\n", "utf-8")
    result = validate_apm_package(tmp_path)
    assert result.is_valid, result.errors
    assert result.package_type is PackageType.SKILL_BUNDLE


def test_nested_skill_inside_a_fallback_skill_ships_as_its_content(tmp_path: Path) -> None:
    _skill(tmp_path, "pkg/outer")
    _skill(tmp_path, "pkg/outer/examples/inner")
    package_type, _ = detect_package_type(tmp_path)
    routes = SkillIntegrator.skill_source_paths(tmp_path, package_type)
    assert routes == {"outer": tmp_path / "pkg/outer"}


def test_validation_reads_a_discovered_skill_through_the_bounded_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import tracemalloc

    from apm_cli.models.validation import validate_apm_package

    folder = tmp_path / ".claude/skills/big"
    folder.mkdir(parents=True)
    with (folder / "SKILL.md").open("wb") as handle:
        handle.write(b"---\nname: big\ndescription: big skill\n---\n")
        handle.truncate(50 * 1024 * 1024)
    read_bytes: list[int] = []
    real_read = os.read

    def counting_read(descriptor: int, size: int) -> bytes:
        data = real_read(descriptor, size)
        read_bytes.append(len(data))
        return data

    monkeypatch.setattr(os, "read", counting_read)
    tracemalloc.start()
    try:
        result = validate_apm_package(tmp_path)
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert result.is_valid, result.errors
    assert max(read_bytes) <= 64 * 1024 + 1
    assert peak < 8 * 1024 * 1024


def test_an_apm_package_without_its_manifest_is_not_a_skill_repository(tmp_path: Path) -> None:
    """#4889 survivor: `.apm/skills/` without apm.yml stays an invalid APM package."""
    _skill(tmp_path, ".apm/skills/d-skill")
    package_type, _ = detect_package_type(tmp_path)
    assert package_type is PackageType.INVALID


def test_a_linked_apm_folder_keeps_apm_layout_and_is_not_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AL1: a symlinked `.apm` is APM layout (fail-closed): no walk, its target never read."""
    import os

    outside = tmp_path / "outside"
    _skill(outside, "skills/leak")
    package = tmp_path / "pkg"
    _skill(package, ".claude/skills/review")
    os.symlink(outside, package / ".apm")
    opened: list[str] = []
    real_scandir = os.scandir

    def recording_scandir(path):
        opened.append(os.path.realpath(path))
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", recording_scandir)
    package_type, _ = detect_package_type(package)
    assert package_type is PackageType.INVALID
    assert not [path for path in opened if path.startswith(os.path.realpath(outside))]


def test_a_root_skill_and_an_npx_layout_are_unaffected_by_the_apm_rule(tmp_path: Path) -> None:
    """AL3: no apm.yml and no `.apm/` discovers as before; a root SKILL.md stays a skill."""
    _skill(tmp_path / "npx", ".claude/skills/review")
    assert detect_package_type(tmp_path / "npx")[0] is PackageType.SKILL_BUNDLE
    (tmp_path / "native").mkdir()
    (tmp_path / "native" / "SKILL.md").write_text(
        "---\nname: native\ndescription: d\n---\n", encoding="utf-8"
    )
    assert detect_package_type(tmp_path / "native")[0] is PackageType.CLAUDE_SKILL
