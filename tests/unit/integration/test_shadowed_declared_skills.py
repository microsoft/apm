"""The kept-out declared skill diagnostic never fails an install (#5990 S6, I7)."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.integration.skill_package_routing import shadowed_declared_skills
from apm_cli.models.apm_package import PackageType

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I7")]


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs POSIX permissions")
def test_an_unreadable_declared_folder_names_nothing_and_does_not_raise(tmp_path: Path) -> None:
    (tmp_path / "apm.yml").write_text("name: s6pkg\nversion: 1.0.0\n", encoding="utf-8")
    (tmp_path / "skills" / "other").mkdir(parents=True)
    (tmp_path / "skills" / "other" / "SKILL.md").write_text(
        "---\nname: other\n---\n", encoding="utf-8"
    )
    declared = tmp_path / ".apm" / "skills"
    (declared / "declared").mkdir(parents=True)
    (declared / "declared" / "SKILL.md").write_text("---\nname: declared\n---\n", encoding="utf-8")
    package = SimpleNamespace(install_path=tmp_path, package_type=PackageType.SKILL_BUNDLE)
    assert shadowed_declared_skills(package) == ["declared"]

    declared.chmod(0)
    try:
        assert shadowed_declared_skills(package) == []
    finally:
        declared.chmod(0o755)
    assert (declared / "declared" / "SKILL.md").exists()
