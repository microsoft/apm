"""The update plan's package index: confined, deterministic, offline (#6331)."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from apm_cli.install.plan import diff_primitives
from apm_cli.install.primitive_index import package_primitive_index

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-outcome.status_matches_state")]


def _package(root: Path) -> Path:
    (root / ".apm" / "instructions").mkdir(parents=True)
    (root / ".apm" / "instructions" / "rules.instructions.md").write_text(
        "---\napplyTo: '**'\n---\n# rules\n", encoding="utf-8"
    )
    (root / ".apm" / "skills" / "keep").mkdir(parents=True)
    (root / ".apm" / "skills" / "keep" / "SKILL.md").write_text(
        "---\nname: keep\ndescription: k\n---\n# keep\n", encoding="utf-8"
    )
    (root / "apm.yml").write_text(
        "name: p\nversion: 1.0.0\ndependencies:\n  mcp:\n    - name: srv\n      url: https://x\n",
        encoding="utf-8",
    )
    return root


def test_the_same_tree_indexes_identically_wherever_it_lies(tmp_path: Path) -> None:
    first = _package(tmp_path / "a" / "pkg")
    second = tmp_path / "b" / "pkg"
    shutil.copytree(first, second)

    index = package_primitive_index(first, "pkg")

    assert set(index) == {("instruction", "rules"), ("skill", "keep"), ("mcp", "srv")}
    assert package_primitive_index(second, "pkg") == index
    assert diff_primitives(index, package_primitive_index(second, "pkg")).changed == ()


@pytest.mark.skipif(os.name == "nt", reason="creating links needs privileges on Windows")
def test_a_link_out_of_the_package_is_indexed_without_reading_its_target(tmp_path: Path) -> None:
    outside = tmp_path / "secret.instructions.md"
    outside.write_text("first", encoding="utf-8")
    package = _package(tmp_path / "pkg")
    (package / ".apm" / "skills" / "keep" / "linked.md").symlink_to(outside)

    before = package_primitive_index(package, "pkg")
    outside.write_text("second", encoding="utf-8")

    assert package_primitive_index(package, "pkg") == before


def test_without_an_old_copy_only_recorded_kinds_are_compared_by_name() -> None:
    new = {("skill", "keep"): "1", ("skill", "new"): "2", ("mcp", "srv"): "3"}

    changes = diff_primitives(None, new, {("skill", "keep"), ("agent", "gone")})

    assert changes.added == (("skill", "new"),)
    assert changes.removed == (("agent", "gone"),)
    assert changes.changed == ()
    assert changes.compared is False
