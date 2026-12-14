"""Restore a measured project between count-budget samples without recreating its root.

Deployment receipts bind to the project root's identity (``st_dev``, ``st_ino``,
and the birth time of a reused inode; ``core/receipt_root.py``). A root that is
deleted and recreated may or may not get its inode back, so the receipts would
bind or not at random, and #3188's sweep of the receipted files would run or
not: two count modes for one journey (R-6263-DROPPED-BIMODAL).
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path


def root_identity(root: Path) -> tuple[int, int]:
    """``(st_dev, st_ino)`` of *root*, the identity a deployment receipt binds to."""
    info = os.stat(root)
    return info.st_dev, info.st_ino


def restore_in_place(snapshot: Path, project: Path) -> None:
    """Make *project* hold exactly *snapshot*'s tree, in the SAME root directory."""
    before = root_identity(project)
    for child in project.iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()
    shutil.copytree(snapshot, project, symlinks=True, dirs_exist_ok=True)
    after = root_identity(project)
    assert after == before, f"the project root was recreated: {before} -> {after}"
