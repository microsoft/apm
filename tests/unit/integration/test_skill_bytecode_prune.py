"""#5829/#5838: the install prune removes only caches still inside the deployed skill."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.integration.skill_bytecode import prune_python_bytecode_caches
from apm_cli.integration.skill_support import tree_file_hashes

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I5")]


def _cache(directory: Path) -> Path:
    cache = directory / "__pycache__"
    cache.mkdir(parents=True)
    (cache / "run.cpython-312.pyc").write_bytes(b"\x00cache")
    return cache


def test_the_walk_records_caches_and_the_prune_removes_them(tmp_path: Path) -> None:
    skill = tmp_path / "skill"
    _cache(skill / "scripts")
    _cache(skill / "scripts" / "__pycache__" / "nested")
    caches: list[Path] = []

    tree_file_hashes(skill, str, caches)

    assert caches == [skill / "scripts" / "__pycache__"]  # outermost only
    assert prune_python_bytecode_caches(skill, caches) is True
    assert not (skill / "scripts" / "__pycache__").exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory links")
def test_a_folder_swapped_to_a_link_after_the_walk_keeps_the_outside_cache(
    tmp_path: Path,
) -> None:
    skill = tmp_path / "skill"
    _cache(skill / "scripts")
    caches: list[Path] = []
    tree_file_hashes(skill, str, caches)
    outside = tmp_path / "outside"
    outside_cache = _cache(outside)
    (skill / "scripts" / "__pycache__" / "run.cpython-312.pyc").unlink()
    (skill / "scripts" / "__pycache__").rmdir()
    (skill / "scripts").rmdir()
    (skill / "scripts").symlink_to(outside, target_is_directory=True)

    prune_python_bytecode_caches(skill, caches)

    assert (outside_cache / "run.cpython-312.pyc").is_file()
