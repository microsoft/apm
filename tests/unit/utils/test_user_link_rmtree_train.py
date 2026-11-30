"""A followed user link is never a deletion root, even after an -g follow (S113).

PROMISE: P-LAW-links.scope_policy -- inside the user-scope link allowance
(#5598 ``following_user_links``) a tree removal never deletes or re-modes
through a user link: the link's target keeps its bytes and modes.
PROMISE: P-OWN-rmtree-link-safety -- the read-only retry callback (#5601
``_reached_through_link``) refuses a path that reaches its root through a link.

Train-only cells: they cross #5598's -g link following with #5601's rmtree
guard, which exist together only on the 0.39.3 train (LC2 R109, moved from
#5598 67d15668a97 tests/unit/utils/test_user_link_policy.py). No skip: on the
train both seams must be present.
"""

from __future__ import annotations

import errno
import os
import sys
from pathlib import Path

import pytest

from apm_cli.utils import file_ops
from apm_cli.utils.path_security import following_user_links

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-links.scope_policy", "P-OWN-rmtree-link-safety"),
    pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink"),
]


def _state(outside: Path) -> dict[str, tuple[bytes, int]]:
    return {
        str(p): (p.read_bytes() if p.is_file() else b"", p.stat().st_mode)
        for p in (outside / "d", outside / "d" / "file")
    }


@pytest.fixture
def linked_tree(tmp_path: Path):
    """root/sub is a user-owned link to an outside dir holding a read-only d/file."""
    root, outside = tmp_path / "root", tmp_path / "outside"
    (outside / "d").mkdir(parents=True)
    (outside / "d" / "file").write_bytes(b"keep")
    os.chmod(outside / "d" / "file", 0o400)
    os.chmod(outside / "d", 0o500)
    root.mkdir()
    (root / "sub").symlink_to(outside, target_is_directory=True)
    yield root, outside, _state(outside)
    os.chmod(outside / "d", 0o700)


def test_tree_removal_leaves_a_user_links_target_untouched(linked_tree) -> None:
    root, outside, before = linked_tree
    with following_user_links([root]):
        file_ops.robust_rmtree(root, ignore_errors=True)
    assert _state(outside) == before


def test_the_rmtree_callback_refuses_a_path_through_a_user_link(linked_tree) -> None:
    root, _outside, _before = linked_tree
    with following_user_links([root]), pytest.raises(OSError) as raised:
        file_ops._on_readonly_retry(
            os.unlink, str(root / "sub" / "d" / "file"), None, root=str(root)
        )
    assert raised.value.errno == errno.ELOOP
