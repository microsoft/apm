"""Recorded user-link pins of the install pipeline (R-5720), moved verbatim from pipeline.py."""

from __future__ import annotations


def _pin_recorded_user_links(project_root, lockfile) -> None:
    """Pin the user-owned links on the paths the lockfile recorded, before the first write.

    R-5720: install/update -g stale cleanup removes through the links install -g wrote
    through, and only those: they are judged and pinned here, before any change, so a
    delete never follows a link that appeared later. A foreign link is not pinned; its
    deletes are refused by name where they happen.
    """
    if lockfile is None:
        return
    from pathlib import Path

    from apm_cli.utils.path_security import pin_user_links_before_changes

    pin_user_links_before_changes(
        project_root / path
        for dep in lockfile.dependencies.values()
        for path in dep.deployed_files
        if "://" not in path and not Path(path).is_absolute()
    )
