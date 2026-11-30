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
    # The other scope's lockfile when it cannot be read: its entries cannot be
    # told apart, so the shared config is refused, never cleaned.
    unreadable: Path | None = None


NO_SHARED_OWNER = SharedScopeOwner()


def _same_file(left: Path, right: Path) -> bool:
    try:
        return os.path.realpath(left) == os.path.realpath(right)
    except (OSError, ValueError):
        return False


def _other_scope_config(target, json_path: Path, *, user_scope: bool) -> Path | None:
    from apm_cli.integration.targets import KNOWN_TARGETS, scoped_profile_or_none
    from apm_cli.utils.path_security import PathTraversalError

    base = KNOWN_TARGETS.get(getattr(target, "name", ""))
    try:
        other = scoped_profile_or_none(base, user_scope=not user_scope) if base else None
    except PathTraversalError:
        return None  # an unresolvable other-scope root shares nothing with this one
    if other is None:
        return None
    return Path.home() / other.root_dir / json_path.name


def _lockfile_owner(lock_root: Path) -> SharedScopeOwner:
    """Hook markers of every dependency the lockfile at *lock_root* records."""
    from apm_cli.deps.lockfile import LockFile, resolve_lockfile_path_for_read
    from apm_cli.deps.lockfile_write_authority import lockfile_exists

    # Read-only: the other scope's legacy ``apm.lock`` still counts, unmigrated.
    lockfile_path = resolve_lockfile_path_for_read(lock_root, read_only=True)
    if not lockfile_exists(lockfile_path):
        return NO_SHARED_OWNER
    try:
        lockfile = LockFile.read(lockfile_path)
        if lockfile is None:
            raise ValueError("unreadable lockfile")
        return _markers(lockfile, lock_root)
    except Exception:
        return SharedScopeOwner(claims_file=True, unreadable=lockfile_path)


def _markers(lockfile, lock_root: Path) -> SharedScopeOwner:
    from apm_cli.integration.hook_ownership import dependency_hook_source_marker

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
    different file. An unreadable lockfile of the other scope makes the file
    refused: ``unreadable`` names that lockfile.
    """
    from apm_cli.core.scope import get_apm_home

    other_config = _other_scope_config(target, json_path, user_scope=user_scope)
    if other_config is None or not _same_file(json_path, other_config):
        return NO_SHARED_OWNER
    return _lockfile_owner(Path.home() if user_scope else get_apm_home())


def unreadable_shared_lockfiles(project_root: Path, *, user_scope: bool) -> list[tuple[Path, Path]]:
    """Each shared merged hook config whose other scope's lockfile is unreadable, and that lock.

    A command that would clean such a config refuses before any change: the
    other scope's entries cannot be told from its own (#5595).
    """
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
    from apm_cli.integration.targets import KNOWN_TARGETS, scoped_profile_or_none

    named = []
    for name, config in _MERGE_HOOK_TARGETS.items():
        profile = KNOWN_TARGETS.get(name)
        # A target whose user root cannot resolve (a relative CODEX_HOME) is
        # skipped, so it never blocks another target's cleanup.
        target = (
            scoped_profile_or_none(profile, user_scope=user_scope) if profile is not None else None
        )
        if target is None:
            continue
        json_path = project_root / target.root_dir / config.config_filename
        if not json_path.exists():
            continue
        owner = other_scope_owner(target, json_path, user_scope=user_scope)
        if owner.unreadable is not None:
            named.append((json_path, owner.unreadable))
    return named


def refuse_unreadable_shared_lockfile(project_root: Path, logger, *, user_scope: bool) -> bool:
    """Name every shared config :func:`unreadable_shared_lockfiles` finds; return whether any."""
    named = unreadable_shared_lockfiles(project_root, user_scope=user_scope)
    for config, lockfile in named:
        logger.warning(
            f"Refusing to clean a hook config another scope shares: {config} "
            f"(shared with the lockfile {lockfile})"
        )
    if named:
        from apm_cli.core.remediation import SHARED_SCOPE_LOCKFILE_UNREADABLE

        # The other scope repairs its own lockfile: -g for user scope, plain for HOME.
        remedy = SHARED_SCOPE_LOCKFILE_UNREADABLE.bind(lockfile=named[0][1])
        if not user_scope:
            remedy = remedy.with_command("apm install -g")
        logger.error(
            "Stopped: another install scope's lockfile is unreadable, so its hook entries "
            f"cannot be told apart; nothing was changed. {remedy.sentence()}"
        )
    return bool(named)
