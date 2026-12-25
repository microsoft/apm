"""Audit and install share one exclusion resolver (#3203, PR #7045)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.install.skill_exclusion import SkillExclusionError, kept_skills

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I1")]


def _package(tmp_path: Path, *names: str) -> SimpleNamespace:
    for name in names:
        folder = tmp_path / ".apm" / "skills" / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: d\n---\nx\n", "ascii")
    (tmp_path / "apm.yml").write_text("name: p\nversion: 1.0.0\n", encoding="ascii")
    from apm_cli.models.validation import PackageType

    return SimpleNamespace(install_path=tmp_path, package_type=PackageType.APM_PACKAGE)


def test_the_complement_is_computed_once_for_every_caller(tmp_path: Path) -> None:
    info = _package(tmp_path, "build", "lint", "review")
    assert kept_skills("acme/p", ["lint"], info) == ["build", "review"]
    assert kept_skills("acme/p", [], info) == ["build", "lint", "review"]
    assert kept_skills("acme/p", ["build", "lint", "review"], info) == []


def test_an_unknown_name_is_refused_by_the_shared_resolver(tmp_path: Path) -> None:
    info = _package(tmp_path, "build", "lint")
    with pytest.raises(SkillExclusionError, match="typo"):
        kept_skills("acme/p", ["typo"], info)


def test_an_exclusion_stays_unverified_while_a_declaring_manifest_is_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unread parent could declare a positive list or another exclusion (PR #7045)."""
    from apm_cli.deps import reachability
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.models.dependency.reference import DependencyReference
    from apm_cli.models.dependency.subsets import EdgeSelection, merge_edge_selections
    from apm_cli.policy.ci_checks import _check_skill_subset_consistency

    _package(tmp_path / "apm_modules" / "acme" / "p", "build", "lint")
    ref = DependencyReference(repo_url="acme/p", skill_exclude=["lint"])
    row = LockedDependency(
        repo_url="acme/p", skill_exclude=["lint"], skill_subset=["build"], resolved_ref="v1"
    )
    lock = LockFile(dependencies={row.get_unique_key(): row})
    node = merge_edge_selections([EdgeSelection.from_dependency(ref)])
    declared = reachability.DeclaredSelections(
        selections={row.get_unique_key(): node},
        complete=False,
        unverifiable=(("acme/other", "unreadable"),),
    )
    monkeypatch.setattr(reachability, "declared_node_selections", lambda *a, **k: declared)
    manifest = APMPackage(name="root", version="1.0.0")
    result = _check_skill_subset_consistency(manifest, lock, tmp_path)
    assert result.passed is False
    assert any("unverified" in line for line in (result.details or [result.message]))


def test_a_walked_bundle_resolves_an_exclusion_against_the_set_it_installs(
    tmp_path: Path,
) -> None:
    """The default set keeps an internal skills/<name>/ folder, so exclusion sees it too (PR #7045)."""
    from apm_cli.models.validation import PackageType

    for name, internal in (("fmt", False), ("lint", True)):
        folder = tmp_path / "skills" / name
        folder.mkdir(parents=True)
        meta = "metadata:\n  internal: true\n" if internal else ""
        (folder / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: d\n{meta}---\nx\n", "ascii"
        )
    info = SimpleNamespace(install_path=tmp_path, package_type=PackageType.SKILL_BUNDLE)
    assert kept_skills("acme/p", [], info) == ["fmt", "lint"]
    assert kept_skills("acme/p", ["lint"], info) == ["fmt"]
