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
    if info is None:
        return
    locked = _applicable_row(ctx, dep_key, dep_ref, info)
    if locked is None:
        from apm_cli.integration.skill_discovery import unlock_package_root

        unlock_package_root(info.install_path)  # a new resolution finds its skills again
        info.locked_skill_paths = None
        return
    info.locked_skill_paths = dict(locked.skill_paths)


def _applicable_row(ctx: Any, dep_key: str, dep_ref: Any, info: Any) -> Any:
    """The lock row that fixes this package's skills, or ``None`` when it was re-resolved."""
    lock = ctx.existing_lockfile
    locked = lock.get_dependency(dep_key) if lock is not None else None
    if locked is None:
        return None
    from apm_cli.install.service import InstallService

    if InstallService.frozen_disposition(ctx).replay:
        return locked
    if dep_ref.is_local:
        return None  # an unpinned, user-owned tree: discovered on every install
    resolved = info.resolved_reference
    commit = resolved.resolved_commit if resolved is not None else None
    return locked if commit and commit == locked.resolved_commit else None


def register_locked_roots(ctx: Any) -> None:
    """Let detection and validation read recorded skill folders instead of walking (#5990).

    Every lock row with ``skill_paths`` is registered by its install path;
    frozen install refuses a recorded folder that is missing, any other
    install finds the skills again. A row whose resolution moves is
    unregistered by :func:`bind_locked_skill_set`.
    """
    from apm_cli.install.service import InstallService
    from apm_cli.integration.skill_discovery import lock_package_roots

    lock, modules = ctx.existing_lockfile, ctx.apm_modules_dir
    frozen = InstallService.frozen_disposition(ctx).replay
    entries = {}
    if lock is not None and modules is not None and not ctx.update_refs:
        for row in lock.get_package_dependencies():
            if not row.skill_paths or (row.source == "local" and not frozen):
                continue
            try:
                entries[row.to_dependency_ref().get_install_path(modules)] = row.skill_paths
            except (OSError, ValueError):
                continue  # no install path: the package is found and checked as usual
    lock_package_roots(entries, strict=frozen)


def collect_skill_paths(ctx: Any, materialized: Any) -> None:
    """Record each package's fixed skill folders for the lockfile (#5990).

    Skill routing fixes ``locked_skill_paths`` on first use; an empty map is
    the legacy set, which the lock does not record. A skill a locked package
    gains from a container the legacy lookup never searched is named, so an
    ``update`` that widens the set says so.
    """
    from apm_cli.utils.diagnostics import printable_ascii_text

    lock = ctx.existing_lockfile
    for _, materialization in materialized:
        info = materialization.package_info
        recorded = info.locked_skill_paths if info is not None else None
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


def _is_legacy_child(subpath: str) -> bool:
    parts = subpath.split("/")
    return len(parts) == 2 and parts[0] == "skills"
