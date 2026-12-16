"""Pin local skill folders in apm.lock.yaml through the lockfile write authority (#6550).

``apm init --discover --apply`` decides which consented skill folders to pin
(``adopt/lock_pin.py``); this module is where those rows reach the lockfile. It
is not a second writer: the rows go through ``LockFile.write``, which stages
under the command's ``LockfileWriter.INIT`` scope, and the early commit is the
authority's ``flush_lockfile_writes``. Each row uses the existing ``local_path``
field and the skill folder's content hash (init's fingerprint), and carries no
``package_type`` or ``deployed_files``: :func:`is_init_pin` reads exactly that.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.deps.lockfile_write_authority import flush_lockfile_writes
from apm_cli.models.dependency import DependencyReference


def is_pinnable_skill_folder(directory: Path) -> bool:
    """A folder holding SKILL.md and no package manifest: the only kind init pins (#6550).

    A lock row pointing anywhere else was written by an install, in this release
    or an earlier one, never by a pin.
    """
    from apm_cli.core.scope import manifest_file

    return (directory / "SKILL.md").is_file() and not manifest_file(directory).exists()


def is_init_pin(row: object) -> bool:
    """A row init pinned in place that no install has recorded yet (#6550).

    The pin carries init's fingerprint of the skill folder (``content_hash``, from
    install's own hasher); an install stamps its package type and deployed files
    beside its hash, and a bare declared row carries none of them.
    """
    return bool(
        getattr(row, "local_path", None)
        and getattr(row, "content_hash", None)
        and not getattr(row, "package_type", None)
        and not getattr(row, "deployed_files", None)
    )


def _fingerprint(directory: Path, lock: LockFile | None) -> str:
    """The pin-time content hash, in the stream an install would record for *lock*."""
    from apm_cli.utils.content_hash import compute_package_digests

    from .lockfile import records_framed_content_hashes

    framed = records_framed_content_hashes(lock)
    return compute_package_digests(directory, legacy=not framed).select(framed=framed)


class FrozenLockfileRefusal(RuntimeError):
    """CI selects frozen and apm.lock.yaml exists, so a pin would change it."""


def pin_local_skills(
    lock_path: Path,
    references: Iterable[DependencyReference],
    manifest: Any,
    *,
    source: Path | None = None,
) -> bool:
    """Commit one ``local_path`` row per new reference; return whether the lock changed.

    Under a truthy ``CI`` an existing lockfile is frozen (req-lk-018, decided in
    ``install/ci_frozen.py`` as for ``apm install``): a pin that would change it
    raises before anything is staged, so neither apm.lock.yaml nor the apm.yml
    written after it changes. *source* is the lock to start from when it is not
    *lock_path*: a legacy ``apm.lock`` keeps every row it recorded.
    """
    origin = source if source is not None else lock_path
    existing = LockFile.read(origin) if origin.exists() else None
    lock = existing or LockFile()
    rows: dict[str, LockedDependency] = {}
    for reference in references:
        key = reference.get_unique_key()
        if key not in rows and not lock.has_dependency(key):
            row = LockedDependency.from_dependency_ref(
                reference, resolved_commit=None, depth=1, resolved_by=None
            )
            row.content_hash = _fingerprint(lock_path.parent / reference.local_path, existing)
            rows[key] = row
    if not rows:
        return False
    from apm_cli.install.ci_frozen import ci_freezes_lockfile

    if ci_freezes_lockfile(lock_path.parent):
        raise FrozenLockfileRefusal(
            "CI is set and apm.lock.yaml exists, so discovery leaves it unchanged. "
            "Apply discovery outside CI, then commit apm.yml and apm.lock.yaml."
        )
    for row in rows.values():
        lock.add_dependency(row)
    if not lock.write(lock_path, pending_manifest=manifest):
        return False
    flush_lockfile_writes()
    return True
