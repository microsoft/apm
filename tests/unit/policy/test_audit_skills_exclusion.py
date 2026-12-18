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
