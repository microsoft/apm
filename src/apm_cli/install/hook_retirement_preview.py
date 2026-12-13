"""Preview the merged hook entries ``apm install`` would retire (#5541, record v4).

The real integrators decide, run under :func:`write_seam.previewing`, so the
preview lists what the install would retire with no second planner and no
write. A package whose new release is not on disk (a changed remote release
is never fetched for the preview, ruling B) is named instead of guessed.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

RetiredEntries = tuple[tuple[Path, str, str], ...]
NOT_ON_DISK = "its new release is not in apm_modules yet"
UNREADABLE = "its source could not be integrated without running the install"


@dataclass(frozen=True)
class HookRetirementPreview:
    """Per package: the entries the real install would retire, or why it cannot tell."""

    retired: tuple[tuple[str, RetiredEntries], ...] = ()
    not_previewed: tuple[tuple[str, str], ...] = ()


def preview_hook_retirements(ctx: Any) -> HookRetirementPreview:
    """The hook entries each declared package the lock records hooks for would retire.

    The write seam's preview mode (and its audit guard) is entered only when a
    package with deployed hooks has its source on disk, so a dry run that has
    nothing to preview, and every real install, never carries it.
    """
    from apm_cli.integration import write_seam

    lockfile = getattr(ctx, "existing_lockfile", None)
    if lockfile is None:
        return HookRetirementPreview()
    candidates: list[tuple[str, Any, Path]] = []
    not_previewed: list[tuple[str, str]] = []
    for dep in ctx.deps_to_install:
        key = dep.get_unique_key()
        locked = lockfile.dependencies.get(key)
        if locked is None or not _deploys_hooks(locked):
            continue
        source = _on_disk_source(ctx, dep, locked)
        if source is None:
            not_previewed.append((key, NOT_ON_DISK))
        else:
            candidates.append((key, dep, source))
    retired: list[tuple[str, RetiredEntries]] = []
    if candidates:
        with write_seam.previewing():
            for key, dep, source in candidates:
                # UnseamedPreviewWriteError is a BaseException: it still aborts the run.
                try:
                    if not ctx.targets:
                        _resolve_targets_quietly(ctx)
                    entries = _preview_package(ctx, dep, source)
                except (Exception, SystemExit):
                    entries = None
                if entries is None:
                    not_previewed.append((key, UNREADABLE))
                elif entries:
                    retired.append((key, entries))
    return HookRetirementPreview(tuple(retired), tuple(not_previewed))


def _resolve_targets_quietly(ctx: Any) -> None:
    """The install's own targets phase; its directory creation is skipped by the preview."""
    from apm_cli.install.dry_run_plan import _SilentLogger
    from apm_cli.install.phases import targets as targets_phase

    logger, ctx.logger = ctx.logger, _SilentLogger()
    try:
        targets_phase.run(ctx)
    finally:
        ctx.logger = logger


def _deploys_hooks(locked: Any) -> bool:
    """Whether the lock records hook files deployed for this package."""
    return any("hooks" in path.split("/")[:-1] for path in locked.deployed_files or ())


def _on_disk_source(ctx: Any, dep: Any, locked: Any) -> Path | None:
    """The package's source as the install would read it now, when it is on disk.

    A local path is read in place. A remote package is on disk only when the
    install keeps its locked release (same ref) already in apm_modules.
    """
    from apm_cli.core.scope import InstallScope
    from apm_cli.deps.path_anchoring import local_dep_base_dir

    if dep.is_local and dep.local_path:
        base_dir = local_dep_base_dir(
            dep.local_path,
            declaring_dir=getattr(ctx, "dep_base_dirs", {}).get(dep.get_unique_key()),
            source_root=ctx.source_root,
            user_scope=ctx.scope is InstallScope.USER,
        )
        source = Path(dep.local_path).expanduser()
        if not source.is_absolute():
            if base_dir is None:
                return None
            source = base_dir / source
        source = source.resolve()
        return source if source.is_dir() else None
    install_path = dep.get_install_path(ctx.apm_modules_dir)
    same_release = (dep.reference or None) == (locked.resolved_ref or None)
    return install_path if same_release and install_path.is_dir() else None


def _preview_package(ctx: Any, dep: Any, source: Path) -> RetiredEntries | None:
    """Run the real hook integration for *dep* from *source*, writing nothing.

    ``None`` when the source is not a valid package: the install would refuse it.
    """
    from apm_cli.core.scope import InstallScope
    from apm_cli.integration.hook_integrator import HookIntegrator
    from apm_cli.models.apm_package import PackageInfo
    from apm_cli.models.validation import validate_apm_package
    from apm_cli.utils.diagnostics import DiagnosticCollector

    validation = validate_apm_package(source)
    if not validation.is_valid or validation.package is None:
        return None
    package_info = PackageInfo(
        package=validation.package,
        install_path=source,
        dependency_ref=dep,
        package_type=validation.package_type,
    )
    integrator = HookIntegrator()
    user_scope = ctx.scope is InstallScope.USER
    entries: list[tuple[Path, str, str]] = []
    for target in ctx.targets:
        result = integrator.integrate_hooks_for_target(
            target,
            package_info,
            ctx.project_root,
            managed_files=set(ctx.managed_files),
            diagnostics=DiagnosticCollector(),
            scope=ctx.scope,
            user_scope=user_scope,
        )
        entries.extend(getattr(result, "retired_hook_entries", ()) or ())
    return tuple(dict.fromkeys(entries))
