"""Merged hook entries whose owner no lockfile or manifest names any more (#6260).

A pull whose ``apm.lock.yaml`` dropped a package leaves no lock row for the
orphan pass, yet the package's entries stay recorded in the merged config's
sidecar (``apm-hooks.json``) and keep running. On a full, non-frozen install
at project scope this owner retires them through the one retire loop
(``retire_marker_entries``): only an entry matching its record exactly goes.

Kept, and never warned about: entries a locked or declared dependency, the
project's own root-local hooks, a local bundle or the other scope accounts
for. Kept and named with a manual remedy: an edited entry (it keeps its
claim) and a legacy or ambiguous marker APM cannot attribute. A linked
config is never read; an unreadable sidecar refuses, named, with nothing
changed. Cost: one sidecar read per merged hook target; nothing on replay.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from apm_cli.install.context import InstallContext


def _host_blind(marker: str) -> str:
    """*marker* without a leading host segment (``github.com/o/r`` -> ``o/r``)."""
    head, _, rest = marker.partition("/")
    return rest if rest and "." in head and not head.startswith("_") else marker


def _identity(marker: str) -> str:
    """*marker* as package identity compares it: folded where its host folds case.

    A marker cannot tell a virtual subpath from the repository path, so the whole
    path folds on such a host: a wider match only keeps more entries (KEEP).
    """
    from apm_cli.models.dependency.identity import is_case_insensitive_package_identity

    head, _, rest = marker.partition("/")
    if not rest or head.startswith("_"):
        return marker  # a local package keeps its exact name
    host = head if "." in head else None
    return marker.casefold() if is_case_insensitive_package_identity(host=host) else marker


def _accounted(marker: str, known: frozenset[str]) -> bool:
    """Whether a locked, declared or local owner accounts for *marker* (#6260).

    *known* holds identity forms too (:func:`_known_markers`): a pre-#3698
    ``Owner/Repo`` record still matches its live ``owner/repo`` row.
    """
    return (
        any(form in known for form in {marker, _host_blind(marker), _identity(marker)})
        or _identity(_host_blind(marker)) in known
    )


def _known_markers(project_root: Path, lockfile: Any, declared: Iterable[str]) -> frozenset[str]:
    """Every marker a locked or declared dependency, or the project itself, accounts for.

    The lock rows are read from *lockfile* itself (an empty lock leaves the
    command's live-owner map unset), plus any other lock this command read.
    """
    from apm_cli.deps.lockfile import get_lockfile_path
    from apm_cli.integration.hook_live_owners import _root_local_markers, live_hook_owners
    from apm_cli.integration.hook_ownership import lock_hook_markers

    names = {*declared, *(live_hook_owners() or ())}
    names |= lock_hook_markers(lockfile, list(lockfile.dependencies))
    names |= _root_local_markers(get_lockfile_path(project_root))
    names |= {_host_blind(name) for name in names}
    return frozenset(names | {_identity(name) for name in names})


def _merged_targets(targets: Iterable[Any], project_root: Path) -> list[tuple[Any, Any, Path]]:
    """``(target, config, json_path)`` of each merged hook target APM may read here.

    cost: one ``os.stat`` per merged hook target in *targets*; only a target whose
    ``apm-hooks.json`` sidecar exists pays the link and shared-config checks.
    """
    from apm_cli.install.phases.cleanup import _unsafe_hook_config
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
    from apm_cli.integration.hook_shared_scope import shares_home_config

    recorded = []
    for target in targets:
        config = _MERGE_HOOK_TARGETS.get(getattr(target, "name", ""))
        if config is None:
            continue
        json_path = project_root / target.root_dir / config.config_filename
        try:
            os.stat(json_path.parent / "apm-hooks.json")
        except OSError:
            continue  # no sidecar: APM never merged an entry here
        recorded.append((target, config, json_path))
    if not recorded or shares_home_config(project_root, user_scope=False):
        return []  # a HOME-shared config holds the user scope's entries too: never judged here
    # A linked or escaping config is never read or written.
    return [row for row in recorded if not _unsafe_hook_config(row[0], project_root)]


def _unaccounted(json_path: Path, known: frozenset[str]) -> tuple[frozenset[str], frozenset[str]]:
    """(retirable, unattributable) sidecar markers no known owner accounts for.

    Raises ``OSError``/``ValueError``/``TypeError`` when the sidecar cannot be read.
    """
    from apm_cli.integration.hook_ownership import _sidecar_owners, is_local_bundle_hook_source

    sidecar = json_path.parent / "apm-hooks.json"
    if not sidecar.exists():
        return frozenset(), frozenset()
    owners = _sidecar_owners(sidecar)[1]
    stray = {
        marker
        for marker in owners
        if not _accounted(marker, known) and not is_local_bundle_hook_source(marker)
    }
    # A canonical marker names its package; a bare legacy leaf may be anyone's.
    retirable = frozenset(marker for marker in stray if "/" in marker)
    return retirable, frozenset(stray - retirable)


def _probe_targets(target_names: Iterable[str] | None) -> list[Any]:
    """The merged hook targets worth a sidecar probe: the active ones, else all of them."""
    from apm_cli.install.local_bundle_hook_trust import bundle_hook_cleanup_targets
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS

    names = set(_MERGE_HOOK_TARGETS if target_names is None else target_names)
    return [
        target
        for target in bundle_hook_cleanup_targets((), user_scope=False)
        if target.name in _MERGE_HOOK_TARGETS and target.name in names
    ]


def pending(project_root: Path, lockfile: Any, target_names: Iterable[str] | None = None) -> bool:
    """Whether a full install here would retire or name an unaccounted hook entry.

    The no-work gate and the install fast path ask it, once per command (memoized).
    *target_names* are the run's active targets when it has resolved them.
    An unreadable sidecar answers ``True``: the full install names it and changes
    nothing. cost: :func:`_merged_targets`' one ``os.stat`` per active merged hook
    target (claude, cursor; both when the run has not resolved its targets yet),
    so zero for a project deploying to neither; the lock, sidecar and config are
    read only where that stat finds a sidecar.
    """
    from apm_cli.core.invocation_memo import invocation_memo

    if lockfile is None:
        return False
    names = None if target_names is None else tuple(sorted(set(target_names)))
    memo = invocation_memo("unlocked-hook-pending")
    key = (str(project_root), names, tuple(sorted(getattr(lockfile, "dependencies", None) or ())))
    if memo is not None and key in memo:
        return memo[key]
    answer = _pending(project_root, lockfile, names)
    if memo is not None:
        memo[key] = answer
    return answer


def _pending(project_root: Path, lockfile: Any, target_names: Iterable[str] | None) -> bool:
    try:
        found = _merged_targets(_probe_targets(target_names), project_root)
    except (OSError, ValueError, TypeError):
        return False
    if not found:
        return False
    known = _known_markers(project_root, lockfile, ())
    for _target, _config, json_path in found:
        try:
            if _unaccounted(json_path, known)[0]:
                return True
        except (OSError, ValueError, TypeError):
            return True  # unreadable evidence: the full install names it, changing nothing
    return False


def refuse_fast_path(project_root: Path, lockfile: Any, targets: Iterable[Any]) -> None:
    """Decline the install fast path while an unaccounted hook entry waits (#6260)."""
    from apm_cli.install.diff_apply import Decline

    if pending(project_root, lockfile, [target.name for target in targets]):
        raise Decline("unaccounted hook entry")


def _legacy_notices(project_root: Path, target: Any, markers: Iterable[str]) -> list[str]:
    from apm_cli.core.remediation import kept_note
    from apm_cli.integration.hook_ownership import _commands_suffix, _target_view

    view = _target_view(project_root, target)
    if view is None:
        return []
    _sidecar_path, _sidecar, hooks, shown = view
    lines = []
    for marker in sorted(markers):
        entries = [
            (event, entry)
            for event, items in hooks.items()
            for entry in (items if isinstance(items, list) else ())
            if isinstance(entry, dict) and entry.get("_apm_source") == marker
        ]
        for event, entry in entries:
            lines.append(
                kept_note(
                    f"a hook entry in {shown} for {event}{_commands_suffix([(event, entry)])}",
                    "no locked or declared dependency accounts for it, and APM cannot prove "
                    "which package wrote it",
                    f"Remove it from {shown} by hand if it is no longer wanted.",
                )
            )
    return lines


def _surviving_commands(json_path: Path) -> list[str] | None:
    """Every command the merged config still runs; ``None`` when it cannot be read."""
    import json

    from apm_cli.integration.hook_shared_scope import _entry_commands

    if not json_path.is_file():
        return []
    try:
        data = json.loads(json_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    return list(_entry_commands(data))


def _runs_from(commands: Iterable[str], folder: str) -> bool:
    """Whether a command runs a file under *folder*, judged by whole path segments.

    ``.claude/hooks/p`` is never matched by ``.claude/hooks/p2/...`` (Gate E F1).
    """
    import re

    pattern = re.compile(r"(?:^|[\s\"'/=:<>;|&(])" + re.escape(folder.rstrip("/")) + r"/")
    return any(pattern.search(command.replace("\\", "/")) for command in commands)


def _already_named(diagnostics: Any, shown: str) -> bool:
    return any(
        shown in item.message for items in diagnostics.by_category().values() for item in items
    )


def remove(ctx: InstallContext) -> None:
    """Retire the merged hook entries no locked or declared dependency accounts for."""
    from apm_cli.core.remediation import kept_note
    from apm_cli.core.scope import is_user_scope
    from apm_cli.install.phases.cleanup import _declared_hook_markers, _orphan_hook_targets
    from apm_cli.install.target_filter import retired_hook_lines
    from apm_cli.integration.hook_command_paths import hook_scripts_parent
    from apm_cli.integration.hook_ownership import (
        edited_entry_notice,
        kept_entry_claims,
        restore_records,
    )
    from apm_cli.integration.hook_shared_scope import retire_marker_entries

    diagnostics = ctx.diagnostics
    lockfile = getattr(ctx, "existing_lockfile", None)
    if (
        lockfile is None  # no baseline: an install that adopts never retires
        or diagnostics is None
        or diagnostics.error_count
        or is_user_scope(getattr(ctx, "scope", None))
    ):
        return
    root = ctx.project_root
    try:
        found = _merged_targets(_orphan_hook_targets(ctx), root)
    except (OSError, ValueError, TypeError):
        return  # an unreadable deploy tree: the orphan pass names what it could not judge
    if not found:
        return
    declared = {*_declared_hook_markers(ctx), *(ctx.package_deployed_files or ())}
    known = _known_markers(root, lockfile, declared)
    for target, config, json_path in found:
        shown = f"{target.root_dir}/{config.config_filename}"
        try:
            retirable, unattributable = _unaccounted(json_path, known)
        except (OSError, ValueError, TypeError) as exc:
            if _already_named(diagnostics, f"{target.root_dir}/apm-hooks.json"):
                continue  # the owner that read it first named it (one decision, 1b)
            diagnostics.warn(
                kept_note(
                    f"the hook entries in {shown}",
                    f"its apm-hooks.json could not be read ({exc}), so nothing was changed",
                    "Repair or remove that file; the next install retries.",
                )
            )
            continue
        named = _legacy_notices(root, target, unattributable)
        for notice in named:
            diagnostics.warn(notice)
        if unattributable and not named:
            # Records only: no entry of theirs runs, so dropping them changes nothing that runs.
            retire_marker_entries(root, [target], unattributable)
        for marker in sorted(retirable):
            for notice in edited_entry_notice(root, target, {marker}, marker):
                diagnostics.warn(notice, package=marker)
            claim = kept_entry_claims(root, target, {marker})
            stats = retire_marker_entries(root, [target], frozenset({marker}))
            if claim and target.name not in stats.get("failed_targets", ()):
                restore_records(*claim)  # an edited entry stays claimed (R134)
            if ctx.logger is not None and stats.get("retired_entries"):
                retired = retired_hook_lines(stats["retired_entries"], root, ctx.scope)
                ctx.logger.hook_entries_retired(marker, retired)
        if not retirable:
            continue
        commands = _surviving_commands(json_path)
        if commands is None:
            continue  # an unreadable config may still run them: name nothing
        parent = hook_scripts_parent(config.target_key, target.root_dir)
        for marker in sorted(retirable):
            folder = f"{parent}{marker.rsplit('/', 1)[-1]}"
            if (root / folder).is_dir() and not _runs_from(commands, folder):
                ctx.kept_hook_folders.append((folder, marker))  # named after #3188's sweep


def name_kept_folders(ctx: InstallContext) -> None:
    """Name each retired entry's script folder still on disk once #3188's sweep has run.

    The sweep removes receipt-proven scripts, so a folder it removed is never named.
    """
    from apm_cli.core.remediation import kept_note

    folders, ctx.kept_hook_folders = list(getattr(ctx, "kept_hook_folders", ())), []
    if not folders or ctx.diagnostics is None:
        return
    for folder, marker in folders:
        if (ctx.project_root / folder).is_dir():
            ctx.diagnostics.warn(
                kept_note(
                    f"{folder}/",
                    "no package in apm.lock.yaml runs its hook scripts any more",
                    "Delete it if you no longer need it.",
                ),
                package=marker,
            )


def manual_remedies(deploy_root: Path, path: str) -> list[str]:
    """``apm audit --ci``'s remedy for hook entries in *path* that install keeps (#6260).

    An edited or unattributable entry no locked or declared dependency accounts
    for is never retired, so ``apm install`` alone would not change it: the
    remedy names it (file, event, masked command) for removal by hand, after
    which the next install retires its record. Empty when install converges.
    """
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path
    from apm_cli.install.local_bundle_hook_trust import bundle_hook_cleanup_targets
    from apm_cli.integration.hook_ownership import (
        _commands_suffix,
        _target_view,
        kept_unproven_entries,
    )
    from apm_cli.utils.credential_rendering import redact_secrets

    try:
        lockfile = LockFile.read(get_lockfile_path(deploy_root))
    except Exception:
        return []
    if lockfile is None:
        return []
    known = _known_markers(deploy_root, lockfile, ())
    targets = bundle_hook_cleanup_targets((), user_scope=False)
    for target, _config, json_path in _merged_targets(targets, deploy_root):
        shown = f"{target.root_dir}/{json_path.name}"
        if path not in (shown, f"{target.root_dir}/apm-hooks.json"):
            continue
        view = _target_view(deploy_root, target)
        try:
            retirable, unattributable = _unaccounted(json_path, known)
        except (OSError, ValueError, TypeError):
            return []
        if view is None:
            return []
        _sidecar_path, sidecar, hooks, shown = view
        kept = kept_unproven_entries(hooks, sidecar, set(retirable)) + [
            (event, entry)
            for event, items in hooks.items()
            for entry in (items if isinstance(items, list) else ())
            if isinstance(entry, dict) and entry.get("_apm_source") in unattributable
        ]
        from apm_cli.core.remediation import KEPT_HOOK_ENTRY_REMOVE

        remedy = KEPT_HOOK_ENTRY_REMOVE.bind(config=shown).sentence()
        return [
            line
            for event, entry in kept
            for line in (
                redact_secrets(
                    f"{shown}: the {event} hook entry{_commands_suffix([(event, entry)])} "
                    "is kept, as no locked or declared dependency accounts for it."
                ),
                remedy,
            )
        ]
    return []


def audit_findings(deploy_root: Path, reported: Iterable[Any], user_scope: bool) -> list[Any]:
    """Drift findings for kept hook entries no locked dependency accounts for (#6260).

    Without one, ``apm audit --ci`` passes while the entry keeps running, and the
    install fast path never names it. Each config is reported once, with
    :func:`manual_remedies` as its remedy.
    """
    from apm_cli.install.drift import DriftFinding
    from apm_cli.install.local_bundle_hook_trust import bundle_hook_cleanup_targets

    if user_scope:
        return []
    seen = {finding.path for finding in reported}
    found = []
    try:
        targets = _merged_targets(bundle_hook_cleanup_targets((), user_scope=False), deploy_root)
    except (OSError, ValueError, TypeError):
        return []
    for target, config, _json_path in targets:
        shown = f"{target.root_dir}/{config.config_filename}"
        if shown in seen or f"{target.root_dir}/apm-hooks.json" in seen:
            continue
        if manual_remedies(deploy_root, shown):
            found.append(
                DriftFinding(
                    path=shown,
                    kind="modified",
                    package="",
                    owned_entries_only=True,
                    kept_unaccounted=True,
                )
            )
    return found
