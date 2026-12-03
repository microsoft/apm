"""The bytecode-cache owner never prunes through a linked skill folder (#5829)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.integration.skill_bytecode import prune_python_bytecode_caches

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I5")]


@pytest.mark.skipif(os.name == "nt", reason="needs POSIX symlinks")
def test_a_linked_skill_folder_is_not_pruned(tmp_path: Path) -> None:
    external = tmp_path / "external"
    cached = external / "__pycache__" / "x.cpython-312.pyc"
    cached.parent.mkdir(parents=True)
    cached.write_bytes(b"\x00cache")
    link = tmp_path / "skill"
    link.symlink_to(external, target_is_directory=True)

    assert prune_python_bytecode_caches(link) is True
    assert cached.is_file()


@pytest.mark.parametrize("missing", ["absent", "under-a-file"])
def test_a_missing_skill_folder_has_nothing_to_prune(tmp_path: Path, missing: str) -> None:
    if missing == "absent":
        root = tmp_path / "absent"
    else:
        (tmp_path / "file").write_text("x", encoding="utf-8")
        root = tmp_path / "file" / "skill"

    assert prune_python_bytecode_caches(root) is True
