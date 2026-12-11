"""Bind a locked package's skill set before deployment planning (#5990).

A lock row fixes which skills a package deploys: its ``skill_paths`` when
recorded, else the legacy lookup. Plain ``install`` and ``install --frozen``
never widen that set; only a new resolution (a moved commit, or a local
source outside ``--frozen``) discovers skills again.
"""

from __future__ import annotations

from typing import Any


def bind_locked_skill_set(ctx: Any, dep_key: str, dep_ref: Any, materialization: Any) -> None:
    """Set ``locked_skill_paths`` on *materialization*'s package when its lock row applies."""
    info = getattr(materialization, "package_info", None)
    if info is None or not dep_key:
        return
    locked = _applicable_row(ctx, dep_key, dep_ref, info)
    if locked is None:
        from apm_cli.integration.skill_discovery import unlock_package_root

        if getattr(info, "install_path", None) is not None:
            unlock_package_root(info.install_path)  # a new resolution finds its skills again
        info.locked_skill_paths = None
        return
    info.locked_skill_paths = dict(locked.skill_paths)


def _applicable_row(ctx: Any, dep_key: str, dep_ref: Any, info: Any) -> Any:
    """The lock row that fixes this package's skills, or ``None`` when it is re-resolved.

    Frozen install always replays the row. Otherwise the row applies at its
    locked commit unless the source is local, ``update`` or ``--refresh``
    asks for a new resolution, or the selection names a skill the recorded set lacks (a
    printed ``--skill <path>`` hint picks a copy the first install skipped).
    """
    lock = getattr(ctx, "existing_lockfile", None)
    locked = lock.get_dependency(dep_key) if lock is not None else None
    if locked is None:
        return None
    from apm_cli.install.service import InstallService

    if InstallService.frozen_disposition(ctx).replay:
        return locked
    if dep_ref.is_local or _re_resolves(ctx):
        return None  # a user-owned tree, or an explicit request to find skills again
    resolved = info.resolved_reference
    commit = resolved.resolved_commit if resolved is not None else None
    if not commit or commit != locked.resolved_commit:
        return None
    return locked if _selection_covered(ctx, dep_ref, locked, info.install_path) else None


def _re_resolves(ctx: Any) -> bool:
    """``apm update`` and ``apm install --refresh`` find every package's skills again."""
    return bool(getattr(ctx, "update_refs", False) or getattr(ctx, "refresh", False))


def _selection_covered(ctx: Any, dep_ref: Any, locked: Any, root: Any) -> bool:
    """Whether every skill the selection names is in the row's recorded (or legacy) set."""
    from apm_cli.integration.skill_discovery import legacy_subpaths
    from apm_cli.models.dependency.subsets import skill_subset_filter_tokens

    tokens = skill_subset_filter_tokens(_selection(ctx, dep_ref))
    if not tokens:
        return True
    recorded = locked.skill_paths or (legacy_subpaths(root) if root is not None else {})
    known = {*recorded, *recorded.values(), *(sub.rsplit("/", 1)[-1] for sub in recorded.values())}
    return set(tokens) <= known


def register_locked_roots(ctx: Any) -> None:
    """Let detection and validation read recorded skill folders instead of walking (#5990).

    Every lock row with ``skill_paths`` whose resolution lands on its locked
    commit is registered by its install path: all rows under frozen install;
    otherwise a direct dependency the manifest still declares at the locked
    ref, and a transitive one whose declaring parent is itself such a row;
    none under ``update``. A registered package refuses a recorded folder
    that is missing or a link; a row whose resolution moves anyway is
    unregistered by :func:`bind_locked_skill_set`.
    """
    from apm_cli.install.service import InstallService

    lock = getattr(ctx, "existing_lockfile", None)
    modules = getattr(ctx, "apm_modules_dir", None)
    rows = []
    if lock is not None and modules is not None:
        frozen = InstallService.frozen_disposition(ctx).replay
        # A CLI --skill overlay may name a copy the lock skipped: binding decides then.
        if frozen or not (_re_resolves(ctx) or getattr(ctx, "skill_subset", None)):
            applies = _rows_at_locked_commit(ctx, lock)
            rows = [
                row for row in lock.get_package_dependencies() if row.get_unique_key() in applies
            ]
    _register(rows, modules)


def _register(rows: Any, modules: Any) -> None:
    """Register each walked row's recorded set ({} for the legacy lookup's) by install path."""
    from apm_cli.integration.skill_discovery import lock_package_roots

    entries: dict = {}
    dependencies: dict = {}
    for row in rows:
        if not row.skill_paths and row.package_type != "skill_bundle":
            continue  # only a skill bundle's skills come from the discovery owner
        try:
            dep = row.to_dependency_ref()
            root = dep.get_install_path(modules)
        except (OSError, ValueError):
            continue  # no install path: the package is found and checked as usual
        entries[root] = row.skill_paths
        dependencies[root] = dep.get_canonical_dependency_string()
    lock_package_roots(entries, strict=True, dependencies=dependencies)


def register_audited_roots(lockfile_path: Any, modules_root: Any) -> None:
    """Let ``apm audit --ci`` replay every locked skill set, strictly, as ``--frozen`` does."""
    from apm_cli.deps.lockfile import LockFile

    try:
        lock = LockFile.read(lockfile_path)
    except Exception:
        return  # an unreadable lockfile is reported by the audit's own checks
    _register(lock.get_package_dependencies() if lock is not None else (), modules_root)


def _rows_at_locked_commit(ctx: Any, lock: Any) -> set[str]:
    """Keys of the lock rows this install resolves to their locked commit."""
    from apm_cli.install.service import InstallService

    rows = {row.get_unique_key(): row for row in lock.get_package_dependencies()}
    if InstallService.frozen_disposition(ctx).replay:
        return set(rows)
    declared = {dep.get_unique_key(): dep for dep in getattr(ctx, "all_apm_deps", ()) or ()}
    applies: set[str] = set()
    for key, row in rows.items():
        chain: list[str] = []
        while key in rows and key not in applies and key not in chain:
            row = rows[key]
            if row.source == "local":
                break  # an unpinned, user-owned tree is discovered on every install
            chain.append(key)
            if key in declared:
                # A semver range is recorded as ``constraint``; its tag as ``resolved_ref``.
                if declared[key].reference in (row.resolved_ref, row.constraint) and (
                    _selection_covered(ctx, declared[key], row, None)
                ):
                    applies.update(chain)
                break
            key = row.resolved_by
        else:
            if key in applies:
                applies.update(chain)
    return applies


def collect_skill_paths(ctx: Any, materialized: Any) -> None:
    """Record each package's fixed skill folders for the lockfile (#5990).

    A locked package keeps its recorded set; a walked one records what this
    run's discovery deploys. An empty map is the legacy set, which the lock
    does not record. A skill a locked package
    gains from a container the legacy lookup never searched is named, so an
    ``update`` that widens the set says so.
    """
    from apm_cli.utils.diagnostics import printable_ascii_text

    lock = getattr(ctx, "existing_lockfile", None)
    for _, materialization in materialized:
        info = getattr(materialization, "package_info", None)
        recorded = _skill_paths_to_record(ctx, info) if info is not None else None
        if not recorded:
            continue
        ctx.package_skill_paths[materialization.dep_key] = dict(recorded)
        row = lock.get_dependency(materialization.dep_key) if lock is not None else None
        if row is None or ctx.logger is None:
            continue
        for name, subpath in recorded.items():
            if name not in row.skill_paths and not _is_legacy_child(subpath):
                ctx.logger.success(
                    printable_ascii_text(f"new skill {name} from {subpath}"), symbol="check"
                )


def _skill_paths_to_record(ctx: Any, info: Any) -> dict[str, str] | None:
    """The lock's fixed set, else what this run's discovery deploys for the selection."""
    locked = getattr(info, "locked_skill_paths", None)
    if isinstance(locked, dict):
        return locked
    from pathlib import Path

    from apm_cli.integration.skill_discovery import (
        package_skills,
        skill_paths_to_record,
        walks_bundle,
    )
    from apm_cli.models.dependency.subsets import skill_subset_filter_tokens

    if not walks_bundle(info):
        return None
    root = Path(info.install_path)
    tokens = skill_subset_filter_tokens(_selection(ctx, info.dependency_ref))
    return skill_paths_to_record(root, package_skills(root, info), tokens)


def _selection(ctx: Any, dep_ref: Any) -> Any:
    from apm_cli.install.package_resolution import effective_dependency_selection

    try:
        return effective_dependency_selection(dep_ref, ctx).skill_subset
    except Exception:
        return getattr(dep_ref, "skill_subset", None)


def _is_legacy_child(subpath: str) -> bool:
    parts = subpath.split("/")
    return len(parts) == 2 and parts[0] == "skills"
