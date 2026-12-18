"""Count-budget samples restore the project without recreating its root (#6263).

Preserving ``(st_dev, st_ino)`` avoids the extra file checks a new inode can
trigger before cleanup. The sweep can succeed either way, so check the root
identity directly (R-6263-DROPPED-BIMODAL).
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from tests.fixtures.perf.restore import restore_in_place, root_identity

pytestmark = [pytest.mark.component, pytest.mark.promise("P-PERF-count-budgets")]


def _tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _world(tmp_path: Path) -> tuple[Path, Path]:
    project, snapshot = tmp_path / "project", tmp_path / "snapshot"
    (snapshot / ".claude" / "skills" / "s00").mkdir(parents=True)
    (snapshot / ".claude" / "skills" / "s00" / "SKILL.md").write_text("s00\n", encoding="utf-8")
    (snapshot / "apm.yml").write_text("name: p\n", encoding="utf-8")
    project.mkdir()
    (project / "apm.yml").write_text("name: changed\n", encoding="utf-8")
    (project / "stray.txt").write_text("left by the previous sample\n", encoding="utf-8")
    return snapshot, project


def test_an_in_place_restore_keeps_the_root_and_holds_exactly_the_snapshot(tmp_path):
    snapshot, project = _world(tmp_path)
    before = root_identity(project)

    restore_in_place(snapshot, project)

    assert root_identity(project) == before
    assert _tree(project) == _tree(snapshot)


@pytest.mark.skipif(os.name == "nt", reason="an open directory cannot be removed on Windows")
def test_a_delete_and_copy_restore_can_recreate_the_root(tmp_path):
    """Negative control: the old restore. Held open, the old inode cannot be reused."""
    snapshot, project = _world(tmp_path)
    before = root_identity(project)
    held = os.open(project, os.O_RDONLY)
    try:
        shutil.rmtree(project)
        shutil.copytree(snapshot, project, symlinks=True)
        assert not os.path.samestat(os.fstat(held), project.stat())
        assert root_identity(project) != before
    finally:
        os.close(held)
