"""Preview the merged hook entries ``apm install`` would retire (#5541, record v4).

The real integrators decide, run under :func:`write_seam.previewing`, so the
preview lists what the install would retire with no second planner and no
write. A package whose new release is not on disk (a changed remote release
is never fetched for the preview, ruling B) is named instead of guessed.
"""

from __future__ import annotations

import os as _mutant_os

_M = frozenset(_mutant_os.environ.get("MUTANT_6079", "").split(","))

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

RetiredEntries = tuple[tuple[Path, str, str], ...]
NOT_ON_DISK = "its new release is not in apm_modules yet"
UNREADABLE = "its source could not be integrated without running the install"
CACHE_MISMATCH = "its copy in apm_modules does not match the lockfile and is downloaded again"
LOCAL = "_local"


@dataclass(frozen=True)
class HookRetirementPreview:
    """Per package: the entries the real install would retire, or why it cannot tell."""

    retired: tuple[tuple[str, RetiredEntries], ...] = ()
    not_previewed: tuple[tuple[str, str], ...] = ()


def preview_hook_retirements(ctx: Any) -> HookRetirementPreview:
    """The hook entries each locked package, and the project's own content, would retire.

    Every locked package whose source is on disk is previewed: a package whose
    hooks deploy no file still owns merged entries (T2). The write seam's
    preview mode (and its audit guard) is entered only when there is a
    source to preview, so a dry run with nothing to preview, and every real
    install, never carries it.
    """
    from apm_cli.integration import write_seam

    lockfile = getattr(ctx, "existing_lockfile", None)
    if lockfile is None:
        return HookRetirementPreview()
    candidates: list[tuple[str, Any, Path, Any]] = []
    unseen: list[tuple[str, Any, str]] = []
    not_previewed: list[tuple[str, str]] = []
    for dep in ctx.deps_to_install:
        key = dep.get_unique_key()
        locked = lockfile.dependencies.get(key)
        if locked is None:
            continue
        source = _on_disk_source(ctx, dep, locked)
        if isinstance(source, Path):
            if "M2" not in _M or _deploys_hooks(locked):
                candidates.append((key, dep, source, locked))
        elif "M7" not in _M and _deploys_hooks(locked):
            not_previewed.append((key, source))
        else:
            unseen.append((key, dep, source))
    if "M1" not in _M and getattr(ctx, "root_has_local_primitives", False):
        candidates.append((LOCAL, None, Path(ctx.source_root or ctx.project_root), None))
    retired: list[tuple[str, RetiredEntries]] = []
    if candidates or unseen:
        with write_seam.previewing():
            # A source the preview cannot read is named when it owns merged entries.
            not_previewed.extend(
                (key, reason)
                for key, dep, reason in unseen
                if "M6" not in _M and _owns_merged_entries(ctx, dep)
            )
            for key, dep, source, locked in candidates:
                # UnseamedPreviewWriteError is a BaseException: it still aborts the run.
                try:
                    if not ctx.targets:
                        with _quiet(ctx):
                            _resolve_targets(ctx)
                    entries = _preview_package(ctx, key, dep, source)
                except (Exception, SystemExit):
                    entries = None
                if entries is None and _had_hooks(ctx, dep, locked):
                    if "M5" not in _M:
                        not_previewed.append((key, UNREADABLE))
                elif entries:
                    retired.append((key, entries))
    return HookRetirementPreview(tuple(retired), tuple(not_previewed))


@contextmanager
def _quiet(ctx: Any) -> Iterator[None]:
    """Run an install owner for the preview without its notices: the real run prints them."""
    from apm_cli.install.dry_run_plan import _SilentLogger
    from apm_cli.utils.diagnostics import DiagnosticCollector

    logger, diagnostics = ctx.logger, ctx.diagnostics
    ctx.logger, ctx.diagnostics = _SilentLogger(), DiagnosticCollector()
    try:
        yield
    finally:
        ctx.logger, ctx.diagnostics = logger, diagnostics


def _resolve_targets(ctx: Any) -> None:
    """The install's own targets phase; its directory creation is skipped by the preview."""
    from apm_cli.install.phases import targets as targets_phase

    targets_phase.run(ctx)


def _owns_merged_entries(ctx: Any, dep: Any) -> bool:
    """Whether a merged hook config holds an entry of *dep*: the real retire loop, previewed."""
    from apm_cli.integration.hook_ownership import dependency_hook_source_marker
    from apm_cli.integration.hook_shared_scope import retire_marker_entries

    try:
        if not ctx.targets:
            with _quiet(ctx):
                _resolve_targets(ctx)
        stats = retire_marker_entries(
            ctx.project_root, list(ctx.targets), frozenset({dependency_hook_source_marker(dep)})
        )
    except (Exception, SystemExit):
        return True  # unknown ownership is named, never omitted
    return bool(stats.get("retired_entries"))


def _had_hooks(ctx: Any, dep: Any, locked: Any) -> bool:
    """Whether a package the preview cannot read had hooks: named, else it says nothing."""
    if dep is None or _deploys_hooks(locked):
        return True
    return _owns_merged_entries(ctx, dep)


def _deploys_hooks(locked: Any) -> bool:
    """Whether the lock records hook files deployed for this package."""
    return any("hooks" in path.split("/")[:-1] for path in locked.deployed_files or ())


def _on_disk_source(ctx: Any, dep: Any, locked: Any) -> Path | str:
    """The package's source as the install would read it now, else why it is not on disk.

    A local path is read in place. A remote package is on disk only when the
    install keeps its locked release (same ref) already in apm_modules, and
    that copy still holds the locked bytes; otherwise the install downloads it.
    """
    from apm_cli.core.scope import InstallScope
    from apm_cli.deps.path_anchoring import local_dep_base_dir
    from apm_cli.install.source_helpers import locked_copy_verifies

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
                return UNREADABLE
            source = base_dir / source
        source = source.resolve()
        return source if source.is_dir() else UNREADABLE
    install_path = dep.get_install_path(ctx.apm_modules_dir)
    same_release = (dep.reference or None) == (locked.resolved_ref or None)
    if not same_release or not install_path.is_dir():
        return NOT_ON_DISK
    if (
        "M3" not in _M
        and locked.content_hash
        and not locked_copy_verifies(ctx, dep.get_unique_key(), locked, install_path)
    ):
        return CACHE_MISMATCH
    return install_path


def _preview_package(ctx: Any, key: str, dep: Any, source: Path) -> RetiredEntries | None:
    """The entries the install's own deployment plan retires for one package, writing nothing.

    ``None`` when the source is not a valid package: the install would refuse it.
    """
    from apm_cli.install.template import deployment_plan_for, local_deployment_plan
    from apm_cli.integration.base_integrator import BaseIntegrator

    if dep is None:
        from apm_cli.install.project_package import build_project_local_package_info

        package_info = build_project_local_package_info(source)
        with _quiet(ctx):
            plan = local_deployment_plan(ctx, package_info)
        managed = BaseIntegrator.normalize_managed_files(
            set(ctx.managed_files) | set(ctx.old_local_deployed)
        )
    else:
        from apm_cli.models.apm_package import PackageInfo
        from apm_cli.models.validation import validate_apm_package

        # Read-only: a source the install normalizes (a plugin) is refused, never written.
        validation = validate_apm_package(source, read_only=True)
        if not validation.is_valid or validation.package is None:
            return None
        package_info = PackageInfo(
            package=validation.package,
            install_path=source,
            dependency_ref=dep,
            package_type=validation.package_type,
        )
        with _quiet(ctx):
            plan = deployment_plan_for(ctx, dep, package_info, key)
        managed = set(ctx.managed_files)
    return tuple(dict.fromkeys(_retired_by_plan(ctx, key, package_info, plan, managed)))


def _retired_by_plan(
    ctx: Any, key: str, package_info: Any, plan: Any, managed: set
) -> list[tuple[Path, str, str]]:
    """Retire as ``integrate_package_primitives`` does from *plan*, under the preview seam.

    Excluded targets are reconciled; a native plugin's harnesses, a Codex
    bundle's targets and a package whose hooks the gate withholds lose every
    entry; otherwise each projected target's hooks are merged again.
    """
    from apm_cli.copilot_plugins.capability import admits_native_plugin
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.helpers.security_scan import _pre_deploy_security_scan
    from apm_cli.integration.hook_integrator import HookIntegrator
    from apm_cli.utils.diagnostics import DiagnosticCollector

    selection = plan.target_selection
    hook = HookIntegrator()
    entries: list[tuple[Path, str, str]] = []

    def reconcile(targets: Any) -> None:
        if targets:
            stats = hook.reconcile_package_target_restriction(
                package_info, ctx.project_root, list(targets)
            )
            entries.extend(stats.get("retired_entries", ()) if isinstance(stats, dict) else ())

    if not selection.targets:
        reconcile(selection.excluded_targets)
        return entries
    if plan.source_plan is None or not _pre_deploy_security_scan(
        plan.source_plan, DiagnosticCollector(), package_name=key, force=ctx.force, logger=None
    ):
        return entries
    reconcile(selection.excluded_targets)
    if admits_native_plugin(package_info):
        return entries
    native = plan.claude_native
    if native is not None:
        reconcile([t for t in selection.targets if t.name in native.harnesses])
        if not plan.projection_targets:
            return entries
    if plan.codex_native is not None or ("M4" not in _M and not plan.approvals[0]):
        reconcile(selection.targets)
        return entries
    for target in plan.projection_targets:
        if target.primitives.get("hooks") is None:
            continue
        result = hook.integrate_hooks_for_target(
            target,
            package_info,
            ctx.project_root,
            force=ctx.force,
            managed_files=managed,
            diagnostics=DiagnosticCollector(),
            scope=ctx.scope,
            user_scope=ctx.scope is InstallScope.USER,
            dep_targets_active=selection.consumer_restriction_active,
            allowed_targets=set(selection.consumer_allowed_targets),
            source_plan=None if "M8" in _M else plan.source_plan,
            retiring_targets=frozenset(t.name for t in selection.excluded_targets),
        )
        entries.extend(getattr(result, "retired_hook_entries", ()) or ())
    return entries
