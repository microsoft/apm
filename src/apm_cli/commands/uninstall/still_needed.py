"""Still-needed and selected-profile package splitting for apm uninstall.

Moved verbatim from ``cli.py`` for file-length headroom; ``cli``
re-exports every name, so callers keep importing from there.
"""

import sys
from typing import Any, NamedTuple

from ...deps.lockfile import lockfile_parent_identity
from .engine import (
    _dependency_public_label,
    _removed_lock_key,
    _uninstall_orphan_decision,
    project_shrunk_selections,
)
from .local_reanchor import (
    _plan_reanchor_or_exit,
    _refuse_unverifiable_local_survivors,
)


class _StillNeededRepair(NamedTuple):
    """Orphan-owner repair: parent, depth and dev status for every affected row.

    ``roots`` are the still-needed rows whose own declaration goes.
    """

    parents: dict
    depths: dict
    dev: dict
    roots: frozenset = frozenset()
    reanchor: Any = None


_NO_STILL_NEEDED_REPAIR = _StillNeededRepair({}, {}, {})


def _split_still_needed_packages(
    lockfile,
    packages_to_remove: list,
    modules_dir,
    apm_yml_path,
    logger,
    *,
    user_scope=False,
    dry_run=False,
    quiet=False,
) -> tuple[list, list, _StillNeededRepair]:
    """Split removals into full removals and declarations a survivor still needs.

    A removed direct dependency that a surviving package still declares keeps
    its lock row, ``apm_modules`` copy and deployed files; only its manifest
    declaration goes, and the orphan owner's repair re-parents the row
    (#4749). Returns ``(removed, still_needed, repair)``.
    """
    if lockfile and packages_to_remove and not modules_dir.exists():
        kept = _refuse_unverifiable_local_survivors(
            lockfile, packages_to_remove, apm_yml_path, logger, dry_run=dry_run, quiet=quiet
        )
        packages_to_remove = [package for package in packages_to_remove if package not in kept]
    if not lockfile or not packages_to_remove or not modules_dir.exists():
        return packages_to_remove, [], _NO_STILL_NEEDED_REPAIR
    decision = _uninstall_orphan_decision(
        lockfile, packages_to_remove, modules_dir, apm_yml_path, logger, warn_on_incomplete=False
    )
    if not decision.rescued_roots:
        return packages_to_remove, [], _NO_STILL_NEEDED_REPAIR
    still_needed = [
        package
        for package in packages_to_remove
        if _removed_lock_key(package, lockfile) in decision.rescued_roots
    ]
    if user_scope:
        _refuse_still_needed_local(still_needed, decision.rescued_parents, lockfile, logger)
    removed = [package for package in packages_to_remove if package not in still_needed]
    reanchor = _plan_reanchor_or_exit(
        lockfile,
        decision,
        still_needed,
        apm_yml_path,
        logger,
        others=removed,
        shrinks=lambda: project_shrunk_selections(
            lockfile, packages_to_remove, modules_dir, apm_yml_path
        ),
    )
    repair = _StillNeededRepair(
        dict(decision.rescued_parents),
        dict(decision.rescued_depths),
        dict(decision.rescued_dev),
        frozenset(decision.rescued_roots),
        reanchor,
    )
    return removed, still_needed, repair


def _locked_parent_label(lockfile, parent_identity: str | None) -> str:
    """Name a lock parent the way the user declared it (``./vendor/d``)."""
    for dep in lockfile.get_package_dependencies():
        if lockfile_parent_identity(dep, lockfile.replacements) == parent_identity:
            if dep.source == "local" and dep.local_path:
                # Portable: an absolute or home path prints as _local/<name>.
                return _dependency_public_label(dep.local_path)
            return dep.repo_url
    return parent_identity or "another dependency"


def _refuse_still_needed_local(still_needed: list, parents, lockfile, logger) -> None:
    """Refuse before any write when a still-needed package is a local one (#4882).

    Keeping a local package under its new parent changes its lock identity
    (the anchored key), which uninstall cannot re-key yet, so it would leave
    a lockfile ``apm install --frozen`` rejects. Remote packages keep the
    declaration-only removal (#4749).
    """
    local = []
    for package in still_needed:
        key = _removed_lock_key(package, lockfile)
        row = lockfile.get_dependency(key)
        if row is not None and row.source == "local":
            parent = _locked_parent_label(lockfile, parents.get(key, (None,))[0])
            local.append((_dependency_public_label(package), parent))
    if not local:
        return
    for label, parent in local:
        logger.error(
            f"{label} stays: {parent} still needs it; apm.yml and apm.lock.yaml were not changed."
        )
    logger.progress(
        "Uninstall the package that still needs it first, or keep the local declaration in apm.yml."
    )
    sys.exit(1)


def _split_removals(
    packages_to_remove: list,
    lockfile,
    paths: tuple,
    logger,
    *,
    user_scope: bool,
    dry_run=False,
    quiet=False,
) -> tuple[list, list, list, _StillNeededRepair]:
    """Split the selection into full, selected-profile and declaration-only removals."""
    removed, retained = _split_selected_profile_packages(
        packages_to_remove, lockfile, user_scope=user_scope
    )
    modules_dir, apm_yml_path = paths
    removed, still_needed, repairs = _split_still_needed_packages(
        lockfile,
        removed,
        modules_dir,
        apm_yml_path,
        logger,
        user_scope=user_scope,
        dry_run=dry_run,
        quiet=quiet,
    )
    return removed, retained, still_needed, repairs


def _split_selected_profile_packages(
    packages_to_remove: list, lockfile, *, user_scope: bool
) -> tuple[list, list]:
    """Split requested packages into full removals and selected-profile removals.

    A package still deployed to another Claude/Hermes/Codex profile is removed
    only from the selected profile and stays declared (#3425).
    """
    if not user_scope or not lockfile:
        return packages_to_remove, []
    from .profile_scope import split_profile_retained

    return split_profile_retained(
        packages_to_remove,
        lockfile,
        lambda package: _removed_lock_key(package, lockfile),
    )
