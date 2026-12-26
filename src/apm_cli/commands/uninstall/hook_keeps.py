"""Uninstall's notes on hook files and entries kept for the user (R143a, R189c, #4962)."""

from __future__ import annotations

import json
import os
from pathlib import Path

from ...core.remediation import kept_note

_KEPT_HOOK_PATHS = "uninstall-kept-hook-paths"
_ENTRY = object()  # marks a kept line about an entry in a shared config, not a file


def note_kept_hook_path(path) -> None:
    """Record a hook file the cleanup named as kept, so this command names it once."""
    from ...core.invocation_memo import invocation_memo

    if (named := invocation_memo(_KEPT_HOOK_PATHS)) is not None:
        named[os.path.abspath(path)] = True


def _named_by_cleanup(subject) -> bool:
    from ...core.invocation_memo import invocation_memo

    named = invocation_memo(_KEPT_HOOK_PATHS)
    return bool(named) and subject is not None and os.path.abspath(subject) in named


def _hook_keeps_before_cleanup(project_root, lockfile, targets, buckets, logger, *, user_scope):
    """Name a user twin's kept script (R189c), then the shared kept lines (R143a)."""
    from ...integration._hook_dropped_targets import shared_edited_entry_lines
    from ...integration.hook_merge_keeps import name_former_twins

    if buckets and buckets.get("hooks"):
        buckets["hooks"] -= name_former_twins(
            project_root, targets, buckets["hooks"], logger.warning
        )
    return shared_edited_entry_lines(project_root, lockfile, targets, user_scope=user_scope)


def _warn_emptied_hook_files_kept(logger, kept_paths) -> None:
    """Name each emptied hook file kept without deletion evidence and still hook-free (#4962)."""
    for kept_path in sorted(kept_paths):
        try:
            data = json.loads(Path(kept_path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and not data.get("hooks"):
            logger.warning(
                kept_note(
                    kept_path,
                    "it holds no hooks, but APM cannot show it created this file",
                    "Delete it manually if it is no longer needed.",
                )
            )


def defer_unrecorded_hook_keeps(exit_stack, lockfile, removed_keys, orphans, scope, logger):
    """Name, at exit, each unrecorded file left at a removed package's hook path.

    Runs before the package folders are deleted: the paths come from the
    package's own hook sources, which a retry could no longer read. A line
    prints when the command exits, whatever the exit code, once removal has
    deleted anything from that package's folder and the file is still there.
    A refusal or a full rollback prints nothing. Nothing is deleted.
    """
    from ...core.scope import InstallScope, get_deploy_root, get_manifest_path, get_modules_dir

    user_scope = scope is InstallScope.USER
    paths = (get_deploy_root(scope), get_modules_dir(scope), get_manifest_path(scope))
    keys = {*removed_keys, *orphans}
    try:
        keeps = _unrecorded_hook_keeps(lockfile, keys, paths, user_scope)
    except Exception as exc:  # a failed read never changes the removal or its exit code
        keeps = _unchecked_keeps(lockfile, keys, paths[1], exc)
    if keeps:
        folders = {folder: _folder_entries(folder) for folder, *_ in keeps}
        exit_stack.callback(_print_unrecorded_hook_keeps, keeps, folders, logger)


def _unchecked_keeps(lockfile, keys, modules_dir, exc):
    """One unchecked line per removed package folder when the shared reads fail."""
    keeps = []
    deps = getattr(lockfile, "dependencies", None) or {}
    for key in sorted(keys):
        try:
            install_path = deps[key].to_dependency_ref().get_install_path(modules_dir)
            present = key != "." and install_path.is_dir()
        except Exception:
            present = False
        if present:
            keeps.append((install_path, None, _unchecked_line(key, exc), _subject(exc)))
    return keeps


def _subject(exc):
    """The file a parse refusal names, if any: the cleanup may name it already."""
    return getattr(exc, "shown", None)


def _unrecorded_hook_keeps(lockfile, keys, paths, user_scope):
    """``(package folder, file, line, subject)`` per unrecorded file at a removed package's
    hook path; *subject* is the file an unchecked line's parse refusal names, else None,
    or ``_ENTRY`` for an entry kept in a shared config."""
    from ...core.deployment_ledger import DeploymentLedgerCodec
    from ...install.drift import _build_package_info
    from ...install.package_resolution import effective_dependency_selection
    from ...install.target_filter import resolve_effective_package_targets
    from ...install.withheld_hooks import (
        HookPathsUnknown,
        unrecorded_hook_file_kept,
        withheld_hook_files,
    )
    from ...integration._hook_dropped_targets import unrecorded_twin_lines
    from ...integration.skill_layout import recorded_deployed_paths, resolve_reintegration_targets
    from ...models.apm_package import APMPackage

    deploy_root, modules_dir, manifest_path = paths
    deps = getattr(lockfile, "dependencies", None) or {}
    removed = [(key, deps[key]) for key in sorted(keys) if key != "." and key in deps]
    if not removed:
        return []
    active = resolve_reintegration_targets(
        deploy_root,
        user_scope=user_scope,
        explicit_target=list(APMPackage.from_apm_yml(manifest_path).canonical_targets) or None,
        recorded_paths=recorded_deployed_paths(lockfile),
        create_config=False,
    )
    recorded = set(DeploymentLedgerCodec.legacy_deployed_file_claims(lockfile))
    keeps = []
    for key, dep in removed:
        dep_ref = dep.to_dependency_ref()
        try:
            install_path = dep_ref.get_install_path(modules_dir)
        except ValueError:
            continue
        if not install_path.is_dir():
            continue
        try:
            package_info = _build_package_info(dep, install_path)
            targets = resolve_effective_package_targets(
                active,
                effective_dependency_selection(dep_ref).target_subset,
                package_info,
                None,
                dep_ref.get_identity(),
            ).targets
            found = withheld_hook_files(
                package_info, deploy_root, targets, recorded=recorded, user_scope=user_scope
            )
        except (HookPathsUnknown, OSError, ValueError) as exc:
            keeps.append((install_path, None, _unchecked_line(key, exc), _subject(exc)))
            continue
        keeps.extend(
            (install_path, deploy_root / rel, unrecorded_hook_file_kept(rel), None) for rel in found
        )
        try:  # a merged config the cleanup cannot read never hides the files found above
            twins = unrecorded_twin_lines(package_info, deploy_root, targets, user_scope=user_scope)
        except (OSError, ValueError) as exc:
            keeps.append((install_path, None, _unchecked_line(key, exc), _subject(exc)))
            continue
        keeps.extend((install_path, path, line, _ENTRY) for path, line in twins)
    return keeps


def _unchecked_line(key, exc) -> str:
    return (
        f"{key}: cannot check its hook paths for files apm.lock.yaml does not record "
        f"({exc}). A hook left there can still run. Check your tools' hook files yourself "
        "and remove any hook you do not want to run."
    )


def _folder_entries(folder) -> frozenset[str]:
    """Every path under *folder*, so a partial delete is visible at exit."""
    entries = set()
    for parent, dirs, files in os.walk(folder):
        entries.update(os.path.join(parent, name) for name in (*dirs, *files))
    return frozenset(entries)


def _removal_started(folder, entries) -> bool:
    return not os.path.lexists(folder) or any(not os.path.lexists(p) for p in entries)


def _print_unrecorded_hook_keeps(keeps, folders, logger) -> None:
    """Print each line once removal changed its package folder, while the file is still there."""
    started = {folder: _removal_started(folder, entries) for folder, entries in folders.items()}
    for package_folder, path, line, subject in keeps:
        entry = subject is _ENTRY
        if not started[package_folder] or (not entry and _named_by_cleanup(subject)):
            continue  # one line per file per command: the cleanup's kept note stands
        try:
            there = path is None or path.exists()
        except (OSError, ValueError) as exc:
            there, line, entry = True, _unchecked_line(path, exc), False
        if there:  # an entry that may be the user's own is no warning (#7843)
            (logger.info if entry else logger.warning)(line)
