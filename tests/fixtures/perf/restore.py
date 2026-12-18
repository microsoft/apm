"""Restore a measured project between count-budget samples without recreating its root.

Deleting and recreating the root can change its inode. APM can then verify the
recorded files and rebind the receipt before the same cleanup (#5611). That
extra work could explain the two Linux count modes (R-6263-DROPPED-BIMODAL).
Restoring in place keeps the original receipt binding, as a pull would.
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
