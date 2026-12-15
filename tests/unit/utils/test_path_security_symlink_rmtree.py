"""safe_rmtree never deletes through a symlink (guard for #6556).

A retire path that hands ``safe_rmtree`` a symlinked directory must remove
only the link, and a symlinked ancestor that leaves the base is refused, so
the files behind either link survive.
"""

import os
from pathlib import Path

import pytest

from apm_cli.utils.path_security import PathTraversalError, safe_rmtree

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-rmtree-link-safety"),
    pytest.mark.skipif(os.name == "nt", reason="creating a symlink needs a privilege on Windows"),
]


def test_a_symlinked_directory_under_the_base_loses_only_its_link(tmp_path: Path) -> None:
    base = tmp_path / "out"
    user_dir = base / "user-data"
    (user_dir / "nested").mkdir(parents=True)
    (user_dir / "keep.txt").write_text("mine", encoding="utf-8")
    (user_dir / "nested" / "deep.txt").write_text("mine too", encoding="utf-8")
    bundle_dir = base / "bundle"
    bundle_dir.symlink_to(user_dir, target_is_directory=True)

    safe_rmtree(bundle_dir, base)

    assert not os.path.lexists(bundle_dir)
    assert (user_dir / "keep.txt").read_text(encoding="utf-8") == "mine"
    assert (user_dir / "nested" / "deep.txt").read_text(encoding="utf-8") == "mine too"


def test_a_symlinked_ancestor_leaving_the_base_is_refused(tmp_path: Path) -> None:
    base = tmp_path / "out"
    base.mkdir()
    outside = tmp_path / "outside"
    (outside / "bundle").mkdir(parents=True)
    (outside / "bundle" / "keep.txt").write_text("mine", encoding="utf-8")
    (base / "link").symlink_to(outside, target_is_directory=True)

    with pytest.raises(PathTraversalError):
        safe_rmtree(base / "link" / "bundle", base)

    assert (outside / "bundle" / "keep.txt").read_text(encoding="utf-8") == "mine"
