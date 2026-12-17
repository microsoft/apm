"""Pin the user-owned links a lockfile recorded, before an install's first write (R-5720).

Moved verbatim from ``install/pipeline.py`` (#6846) to keep that module within its
line budget; the pipeline calls it once, before any change.
"""

from __future__ import annotations


def pin_recorded_user_links(project_root, lockfile) -> None:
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
