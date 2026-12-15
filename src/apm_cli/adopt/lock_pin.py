"""Pin consented skills in place in apm.lock.yaml, deploying nothing (#6550).

``apm init --discover --apply`` declares each offered skill folder as a local
path dependency. This records the same entry in the lockfile through the
existing ``local_path`` field, so the skill is managed where it already lives.
The row carries no ``deployed_files``: nothing was written for it, and the next
``apm install`` deploys its copies as usual. No new lockfile field is used.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from apm_cli.core.scope import manifest_file
from apm_cli.deps.lockfile import LockedDependency, LockFile, get_lockfile_path
from apm_cli.deps.lockfile_write_authority import flush_lockfile_writes
from apm_cli.models.dependency import DependencyReference

from .manifest_edit import local_directory
from .safety import checked_file, checked_path


def _skill_folder(directory: Path) -> bool:
    """A folder holding SKILL.md and no package manifest: the only kind slice 1 pins."""
    return (directory / "SKILL.md").is_file() and not manifest_file(directory).exists()


def pin_in_place(
    consumer: Path, root: Path, additions: list[dict[str, Any]], manifest: Any
) -> bool:
    """Commit one lock row per added skill folder; return whether the lockfile changed.

    The caller pins before it writes apm.yml, and the commit is flushed here: a kill
    between the two leaves an orphan pin that a rerun re-offers and converges, and
    that a plain install drops with nothing to delete. The lock records the targets
    *manifest* (the apm.yml written next) declares, so the pair agrees.
    """
    path = get_lockfile_path(consumer)
    checked_path(path, root)
    lock = None
    if path.exists():
        checked_file(path, root)
        lock = LockFile.read(path)
    lock = lock or LockFile()
    changed = False
    for entry in additions:
        reference = DependencyReference.parse_from_dict(entry)
        if not reference.is_local or not _skill_folder(local_directory(reference, consumer)):
            continue
        if lock.has_dependency(reference.get_unique_key()):
            continue
        lock.add_dependency(
            LockedDependency.from_dependency_ref(
                reference, resolved_commit=None, depth=1, resolved_by=None
            )
        )
        changed = True
    if not changed or not lock.write(path, pending_manifest=manifest):
        return False
    flush_lockfile_writes()
    return True
