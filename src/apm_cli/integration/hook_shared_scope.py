"""Hook entries in a merged config that two install scopes share (#5595).

A project rooted at the home directory and user scope (``-g``) both merge
their hooks into the same file, ``~/.claude/settings.json``. Each scope owns
only the entries its own lockfile records: cleanup in one scope keeps every
entry the other scope's lockfile records, and never deletes the shared file
while the other scope still records a dependency. The other scope is the one
the caller did not declare (``TargetProfile.user_scope``, #5587); sharing is
decided by both scopes' config paths naming the same file, never by the
project root being HOME alone.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class SharedScopeOwner:
    """What the other scope sharing a merged hook config still owns in it."""

    markers: frozenset[str] = frozenset()
    claims_file: bool = False


NO_SHARED_OWNER = SharedScopeOwner()


def _same_file(left: Path, right: Path) -> bool:
    try:
        return os.path.realpath(left) == os.path.realpath(right)
    except (OSError, ValueError):
        return False


def _other_scope_config(target, json_path: Path, *, user_scope: bool) -> Path | None:
    from apm_cli.integration.targets import KNOWN_TARGETS

    base = KNOWN_TARGETS.get(getattr(target, "name", ""))
    other = base.for_scope(user_scope=not user_scope) if base is not None else None
    if other is None:
        return None
    return Path.home() / other.root_dir / json_path.name


def _lockfile_owner(lock_root: Path) -> SharedScopeOwner:
    """Hook markers of every dependency the lockfile at *lock_root* records."""
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path
    from apm_cli.deps.lockfile_write_authority import lockfile_exists
    from apm_cli.integration.hook_ownership import dependency_hook_source_marker

    lockfile_path = get_lockfile_path(lock_root)
    if not lockfile_exists(lockfile_path):
        return NO_SHARED_OWNER
    lockfile = LockFile.read(lockfile_path)
    if lockfile is None:
        return NO_SHARED_OWNER
    apm_modules = lock_root / "apm_modules"
    markers: set[str] = set()
    dependencies = lockfile.get_all_dependencies()
    for locked in dependencies:
        dependency = locked.to_dependency_ref()
        markers.add(dependency_hook_source_marker(dependency))
        # Entries written before collision-resistant markers carry the leaf name.
        markers.add(dependency.get_install_path(apm_modules).name)
    return SharedScopeOwner(frozenset(markers), bool(dependencies))


def other_scope_owner(target, json_path: Path, *, user_scope: bool) -> SharedScopeOwner:
    """What the other install scope owns in *json_path* when both scopes share it.

    ``NO_SHARED_OWNER`` when the other scope's config for *target* is a
    different file. An unreadable lockfile of the other scope claims the file
    with no known markers: its entries cannot be told apart, so the file is
    kept rather than deleted.
    """
    from apm_cli.core.scope import get_apm_home

    other_config = _other_scope_config(target, json_path, user_scope=user_scope)
    if other_config is None or not _same_file(json_path, other_config):
        return NO_SHARED_OWNER
    lock_root = Path.home() if user_scope else get_apm_home()
    try:
        return _lockfile_owner(lock_root)
    except (AttributeError, OSError, TypeError, ValueError, KeyError):
        return SharedScopeOwner(frozenset(), True)
