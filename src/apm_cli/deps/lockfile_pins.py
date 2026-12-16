"""Pin local skill folders in apm.lock.yaml through the lockfile write authority (#6550).

``apm init --discover --apply`` decides which consented skill folders to pin
(``adopt/lock_pin.py``); this module is where those rows reach the lockfile. It
is not a second writer: the rows go through ``LockFile.write``, which stages
under the command's ``LockfileWriter.INIT`` scope, and the early commit is the
authority's ``flush_lockfile_writes``. Each row uses the existing ``local_path``
field and carries no ``deployed_files``.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.deps.lockfile_write_authority import flush_lockfile_writes
from apm_cli.models.dependency import DependencyReference


class FrozenLockfileRefusal(RuntimeError):
    """CI selects frozen and apm.lock.yaml exists, so a pin would change it."""


def pin_local_skills(
    lock_path: Path, references: Iterable[DependencyReference], manifest: Any
) -> bool:
    """Commit one ``local_path`` row per new reference; return whether the lock changed.

    Under a truthy ``CI`` an existing lockfile is frozen (req-lk-018, as for
    ``apm install``): a pin that would change it raises before anything is
    staged, so neither apm.lock.yaml nor the apm.yml written after it changes.
    """
    lock = LockFile.read(lock_path) if lock_path.exists() else None
    frozen = lock is not None
    lock = lock or LockFile()
    rows: dict[str, LockedDependency] = {}
    for reference in references:
        key = reference.get_unique_key()
        if key not in rows and not lock.has_dependency(key):
            rows[key] = LockedDependency.from_dependency_ref(
                reference, resolved_commit=None, depth=1, resolved_by=None
            )
    if not rows:
        return False
    from apm_cli.install.service import ci_selects_frozen

    if frozen and ci_selects_frozen():
        raise FrozenLockfileRefusal(
            "CI is set and apm.lock.yaml exists: 'apm init --discover --apply' "
            "would change it. Run it outside CI, then commit apm.yml and apm.lock.yaml."
        )
    for row in rows.values():
        lock.add_dependency(row)
    if not lock.write(lock_path, pending_manifest=manifest):
        return False
    flush_lockfile_writes()
    return True
