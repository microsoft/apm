"""Files at a withheld package's hook path that the lockfile does not record.

When the executables gate withholds a package's hooks (a deny, or no
approval), a file at one of that package's own Copilot or Kiro hook destinations
that ``apm.lock.yaml`` does not record cannot be proven APM's, so it is never
deleted. ``apm install`` keeps and names it
(:func:`announce_withheld_hook_files`) and ``apm audit --ci`` fails on it
(:func:`locked_withheld_hook_files`, the ``hook-approval-pins`` check). Both
judge the package with the install gate's own verdict
(:func:`~apm_cli.install.exec_gate.current_exec_decision`). Read-only.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any


class HookPathsUnknown(Exception):
    """A withheld package's hook paths cannot be computed, so none can be cleared."""


# Targets that deploy one hook file per source document or action.
_FILE_HOOK_TARGETS = frozenset({"copilot", "kiro"})
# Install and uninstall name Kiro files; the audit gate keeps its Copilot-only scope.
_AUDITED_FILE_HOOK_TARGETS = frozenset({"copilot"})


def withheld_hook_files(
    package_info: Any,
    project_root: Path,
    targets: Iterable[Any],
    *,
    recorded: Any,
    user_scope: bool = False,
) -> list[str]:
    """Unrecorded files at the Copilot or Kiro hook paths *package_info*'s sources deploy to.

    Sources come from the read-only shared selector, so a package whose
    hook routing install would refuse is still inspected. Raises
    :class:`HookPathsUnknown` when the paths cannot be computed: callers
    fail closed rather than report nothing.
    """
    from apm_cli.integration.copilot_hook_paths import copilot_hook_destinations
    from apm_cli.integration.hook_integrator import HookIntegrator
    from apm_cli.integration.kiro_hook_integrator import kiro_hook_destinations

    integrator = HookIntegrator()
    found: set[str] = set()
    for target in targets or ():
        name = getattr(target, "name", None)
        if name not in _FILE_HOOK_TARGETS:
            continue
        try:
            _require_readable_hook_dirs(Path(package_info.install_path))
            if name == "kiro":
                destinations = kiro_hook_destinations(
                    integrator, package_info, project_root, target, user_scope=user_scope
                )
            else:
                destinations = copilot_hook_destinations(
                    integrator, package_info, project_root, target
                )
        except (OSError, ValueError) as exc:
            raise HookPathsUnknown(str(exc)) from exc
        for path in destinations:
            # Lexical, never resolved: a symlink is named as the link itself.
            rel = path.relative_to(project_root).as_posix()
            if rel in recorded or not present_hook_path(path, rel):
                continue
            _require_parent_inside(path, project_root, rel)
            found.add(rel)
    return sorted(found)


def present_hook_path(path: Path, rel: str) -> bool:
    """Whether a file or link sits at *path*; an unreadable location is unchecked.

    ``lstat`` never follows the leaf; any failure other than a missing path
    raises :class:`HookPathsUnknown` instead of reading as absent.
    """
    import stat

    try:
        mode = path.lstat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        raise HookPathsUnknown(f"{rel} cannot be inspected: {exc}") from exc
    return stat.S_ISREG(mode) or stat.S_ISLNK(mode)


def _require_readable_hook_dirs(package_root: Path) -> None:
    """Raise ``OSError`` for a hook source directory that exists but cannot be listed.

    A glob over an unreadable directory finds nothing, which would read as
    "no hooks" and skip the package.
    """
    import os

    for hooks_dir in (package_root / ".apm" / "hooks", package_root / "hooks"):
        if hooks_dir.is_dir():
            with os.scandir(hooks_dir) as entries:
                next(entries, None)


def _require_parent_inside(path: Path, project_root: Path, rel: str) -> None:
    """Raise :class:`HookPathsUnknown` when *path*'s directory leaves the project.

    Only the parent chain is resolved, never the leaf, so a symlinked hook
    file is still named as itself; a symlinked hooks directory pointing
    elsewhere is never named for deletion.
    """
    try:
        inside = path.parent.resolve().is_relative_to(project_root.resolve())
    except (OSError, RuntimeError):
        inside = False
    if not inside:
        raise HookPathsUnknown(
            f"the directory of {rel} resolves outside the project; inspect it manually"
        )


def locked_withheld_hook_files(
    lockfile: Any,
    modules_dir: Path,
    trust_ctx: Callable[[], Any],
    project_root: Path,
    targets: Iterable[Any],
    *,
    user_scope: bool = False,
) -> list[tuple[str, str, str]]:
    """``(path, lock key, reason)`` per unrecorded file at a withheld package's hook path.

    A package whose hook paths cannot be computed yields one row with an
    empty path and the reason, so the audit fails closed.

    Each package is checked only on the targets install would deploy it to
    (:func:`~apm_cli.install.target_filter.resolve_effective_package_targets`
    with its persisted dependency selection). A package not materialized
    under *modules_dir* is left to the checks that report it.
    """
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.install.drift import _build_package_info
    from apm_cli.install.exec_gate import ExecPolicyUnavailable
    from apm_cli.install.package_resolution import effective_dependency_selection
    from apm_cli.install.plan_admission import locked_exec_decision
    from apm_cli.install.target_filter import resolve_effective_package_targets
    from apm_cli.install.withheld_merged_hooks import ENTRY_REASON, withheld_merged_hook_entries
    from apm_cli.security.executables import (
        EXEC_TYPE_HOOKS,
        TRUST_ABSENT,
        TRUST_DENIED,
        TRUST_DEPLOYED,
    )

    if lockfile is None:
        return []
    active = list(targets or ())
    recorded = set(DeploymentLedgerCodec.legacy_deployed_file_claims(lockfile))
    found: list[tuple[str, str, str]] = []
    for key, dep in sorted((getattr(lockfile, "dependencies", None) or {}).items()):
        if key == "." or dep.exec_status == TRUST_ABSENT:
            continue
        dep_ref = dep.to_dependency_ref()
        try:
            # A refused path (a looping apm_modules, #6472) cannot be read either.
            install_path = dep_ref.get_install_path(modules_dir)
            if not install_path.is_dir():
                continue
            _require_readable_hook_dirs(install_path)
            package_info = _build_package_info(dep, install_path)
            status, allowed = locked_exec_decision(trust_ctx, package_info, dep, active)
        except (ExecPolicyUnavailable, OSError, ValueError) as exc:
            subset = effective_dependency_selection(dep_ref).target_subset
            if any(
                target.name in _scanned_target_names() and (not subset or target.name in subset)
                for target in active
            ):
                found.append(("", key, f"its executables decision cannot be read: {exc}"))
            continue
        if status in {None, TRUST_DEPLOYED} or EXEC_TYPE_HOOKS in allowed:
            continue
        package_targets = [
            target
            for target in resolve_effective_package_targets(
                active,
                effective_dependency_selection(dep_ref).target_subset,
                package_info,
                None,
                dep_ref.get_identity(),
            ).targets
            if target.name in _scanned_target_names()
        ]
        reason = "denied" if status == TRUST_DENIED else "not approved"
        try:
            paths = withheld_hook_files(
                package_info,
                project_root,
                package_targets,
                recorded=recorded,
                user_scope=user_scope,
            )
            entries = withheld_merged_hook_entries(
                package_info,
                project_root,
                package_targets,
                user_scope=user_scope,
                # The lock records the hooks as deployed, as locked_hooks_retired reads it.
                receipted=dep.exec_status in {None, TRUST_DEPLOYED}
                or EXEC_TYPE_HOOKS in tuple(dep.exec_allowed_types or ()),
            )
        except HookPathsUnknown as exc:
            found.append(("", key, f"hooks {reason}; its hook paths cannot be checked: {exc}"))
            continue
        found.extend((path, key, f"hooks {reason}") for path in paths)
        found.extend((entry, key, f"hooks {reason}; {ENTRY_REASON}") for entry in entries)
    return found


def _scanned_target_names() -> frozenset[str]:
    """Targets whose hook destinations the audit inspects: hook files and merged configs."""
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS

    return frozenset({*_AUDITED_FILE_HOOK_TARGETS, *_MERGE_HOOK_TARGETS})


def unrecorded_hook_file_kept(rel: str, package_label: str | None = None) -> str:
    """The kept line for a file at a package's hook path that the lock does not record.

    Only the path is known: the file may be the user's own, so the line never
    claims who wrote it. With *package_label* (install), it adds that a later
    install writes the file again once the package's hooks are allowed.
    """
    from apm_cli.core.remediation import kept_note
    from apm_cli.utils.diagnostics import printable_ascii_text

    step = f"If you do not want it to run, delete {printable_ascii_text(rel)}."
    if package_label:
        label = printable_ascii_text(package_label)
        step += f" A later install writes it again if {label}'s hooks are allowed."
    return kept_note(
        rel,
        "APM has no record of who wrote this file (it may be yours), and any hook in it still runs",
        step,
    )


def skip_withheld_hooks(
    package_name: str,
    package_info: Any,
    project_root: Path,
    targets: Iterable[Any],
    logger: Any | None,
    ctx: Any = None,
) -> None:
    """Name the withheld hooks, then any entry of them the user moved to another event.

    Runs before the retire drops the package's records, so the moved entry is
    named in the run that drops its record. Reads only.
    """
    from apm_cli.install.exec_gate import log_hooks_skip
    from apm_cli.integration.hook_moved_entry import moved_lines_before_retire

    log_hooks_skip(package_name, package_info, logger, ctx)
    if logger is None:
        return
    for line in moved_lines_before_retire(package_info, project_root, targets):
        logger.warning(line, symbol="warning")


def announce_withheld_hook_files(
    package_name: str,
    package_info: Any,
    project_root: Path,
    targets: Iterable[Any],
    managed_files: Any,
    logger: Any | None,
    *,
    user_scope: bool = False,
) -> None:
    """Warn, naming the path, for each unrecorded file at a withheld package's hook path.

    *targets* are the package's effective install targets. Nothing is deleted.
    """
    from apm_cli.integration.hook_unrecorded_retire import note_withheld_markers

    note_withheld_markers(package_info, project_root)
    if logger is None:
        return
    from apm_cli.core.remediation import (
        WITHHELD_HOOK_ENTRY_UNRECORDED,
        WITHHELD_HOOK_PATHS_UNCHECKED,
        kept_file_message,
    )
    from apm_cli.install.withheld_merged_hooks import withheld_merged_hook_entries

    package = getattr(package_info, "package", None)
    label = getattr(package, "name", None) or package_name or "unknown"
    try:
        paths = withheld_hook_files(
            package_info,
            project_root,
            targets,
            recorded=set(managed_files or ()),
            user_scope=user_scope,
        )
        entries = withheld_merged_hook_entries(
            package_info, project_root, targets, user_scope=user_scope
        )
    except HookPathsUnknown as exc:
        logger.warning(
            f"{label}: cannot check its hook paths for files apm.lock.yaml does not record "
            f"({exc}). {WITHHELD_HOOK_PATHS_UNCHECKED.sentence()}",
            symbol="warning",
        )
        return
    for rel in paths:
        logger.warning(unrecorded_hook_file_kept(rel, label), symbol="warning")
    for entry in entries:
        logger.warning(
            kept_file_message(
                f"hook entry {entry}",
                f"it matches {label}'s hook, the executables gate withholds {label}'s "
                "hooks, and no ownership record attributes it to another source",
                WITHHELD_HOOK_ENTRY_UNRECORDED,
            ),
            symbol="warning",
        )
