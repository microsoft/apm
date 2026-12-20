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
from collections.abc import Iterable, Iterator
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


def _known_markers(
    project_root: Path, lockfile: Any, declared: Iterable[str], *, full: bool = False
) -> frozenset[str]:
    """Every marker a locked or declared dependency, or the project itself, accounts for.

    The cheap set needs no I/O: *lockfile*'s rows (read from the object itself)
    and *declared*. ``full`` adds any other lock this command read and the
    project's own root-local markers (it reads apm.yml); it is asked only for a
    marker the cheap set leaves unaccounted.
    """
    from apm_cli.integration.hook_ownership import lock_hook_markers

    names = {*declared, "_local"}
    names |= lock_hook_markers(lockfile, list(lockfile.dependencies))
    if full:
        from apm_cli.deps.lockfile import get_lockfile_path
        from apm_cli.integration.hook_live_owners import _root_local_markers, live_hook_owners

        names |= set(live_hook_owners() or ())
        names |= _root_local_markers(get_lockfile_path(project_root))
    names |= {_host_blind(name) for name in names}
    return frozenset(names | {_identity(name) for name in names})


def _merged_targets(
    targets: Iterable[Any], project_root: Path, missing: list | None = None
) -> list[tuple[Any, Any, Path]]:
    """``(target, config, json_path)`` of each merged hook target with an ``apm-hooks.json``.

    *missing*, when given, collects ``(target, config)`` of each one without it.

    cost: one ``os.stat`` per merged hook target in *targets*; no read, link or
    shared-config proof (:func:`_attention` pays those only where it must).
    """
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS

    found = []
    for target in targets:
        config = _MERGE_HOOK_TARGETS.get(getattr(target, "name", ""))
        if config is None:
            continue
        json_path = project_root / target.root_dir / config.config_filename
        try:
            os.stat(json_path.parent / "apm-hooks.json")
        except FileNotFoundError:
            if missing is not None:
                missing.append((target, config))
            continue  # no sidecar: APM never merged an entry here
        except OSError:
            pass  # unreadable: judged (and named) by the caller
        found.append((target, config, json_path))
    return found


def _checked(rows: list[tuple[Any, Any, Path]], project_root: Path) -> list:
    """*rows* APM may read and write here: never a HOME-shared, linked or escaping config."""
    from apm_cli.install.phases.cleanup import _unsafe_hook_config
    from apm_cli.integration.hook_shared_scope import shares_home_config

    if not rows or shares_home_config(project_root, user_scope=False):
        return []
    return [row for row in rows if not _unsafe_hook_config(row[0], project_root)]


def _attention(
    rows: list[tuple[Any, Any, Path]], project_root: Path, lockfile: Any, declared: Iterable[str]
) -> Iterator[tuple[Any, Any, Path, tuple[frozenset[str], frozenset[str]] | Exception]]:
    """Each row whose sidecar records an unaccounted marker, or cannot be read.

    Only such a row pays the full owner set and the HOME-shared and link proofs:
    a converged project reads nothing beyond its sidecars. A HOME-shared config
    holds the user scope's entries too, and a linked or escaping one is never
    read or written, so neither is yielded.
    """
    from apm_cli.install.phases.cleanup import _unsafe_hook_config
    from apm_cli.integration.hook_shared_scope import shares_home_config

    declared = tuple(declared)
    known: dict[bool, frozenset[str]] = {}

    def markers(full: bool) -> frozenset[str]:
        if full not in known:
            known[full] = _known_markers(project_root, lockfile, declared, full=full)
        return known[full]

    shared = None
    for target, config, json_path in rows:
        verdict: tuple[frozenset[str], frozenset[str]] | Exception
        try:
            verdict = _unaccounted(json_path, markers(False))
            if any(verdict):
                verdict = _unaccounted(json_path, markers(True))
        except (OSError, ValueError, TypeError) as exc:
            verdict = exc
        if isinstance(verdict, tuple) and not any(verdict):
            continue
        if shared is None:
            shared = bool(shares_home_config(project_root, user_scope=False))
        if shared:
            return
        if _unsafe_hook_config(target, project_root):
            continue
        yield target, config, json_path, verdict


def _unaccounted(json_path: Path, known: frozenset[str]) -> tuple[frozenset[str], frozenset[str]]:
    """(retirable, unattributable) sidecar markers no known owner accounts for.

    Raises ``OSError``/``ValueError``/``TypeError`` when the sidecar cannot be read.
    """
    from apm_cli.integration.hook_ownership import _sidecar_owners, is_local_bundle_hook_source

    try:
        owners = _sidecar_owners(json_path.parent / "apm-hooks.json")[1]
    except FileNotFoundError:
        return frozenset(), frozenset()
    stray = {
        marker
        for marker in owners
        if not _accounted(marker, known) and not is_local_bundle_hook_source(marker)
    }
    # A canonical marker names its package; a bare legacy leaf may be anyone's.
    retirable = frozenset(marker for marker in stray if "/" in marker)
    return retirable, frozenset(stray - retirable)


def _probe_targets(target_names: Iterable[str] | None, lockfile: Any) -> list[Any]:
    """The merged hook targets worth a sidecar probe: the active ones, else those the
    lock records as declared, else all of them."""
    from apm_cli.install.local_bundle_hook_trust import bundle_hook_cleanup_targets
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS

    if target_names is None:
        target_names = getattr(lockfile, "manifest_targets", None)
    names = set(_MERGE_HOOK_TARGETS if target_names is None else target_names)
    return [
        target
        for target in bundle_hook_cleanup_targets((), user_scope=False)
        if target.name in _MERGE_HOOK_TARGETS and target.name in names
    ]


_PENDING_MEMO = "unlocked-hook-pending"


def _pending_key(project_root: Path, lockfile: Any, names: tuple[str, ...] | None) -> tuple:
    return (str(project_root), names, tuple(sorted(getattr(lockfile, "dependencies", None) or ())))


def _judged_clean(ctx: InstallContext, lockfile: Any) -> bool:
    """Whether this command's gate already found nothing to retire for these targets.

    The install only merges entries of the dependencies it deploys (accounted for)
    and drops entries, so it cannot add an unaccounted one after that verdict.
    """
    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS

    memo = invocation_memo(_PENDING_MEMO)
    names = tuple(sorted({t.name for t in ctx.targets or () if t.name in _MERGE_HOOK_TARGETS}))
    return memo is not None and memo.get(_pending_key(ctx.project_root, lockfile, names)) is False


def pending(project_root: Path, lockfile: Any, target_names: Iterable[str] | None = None) -> bool:
    """Whether a full install here would retire or name an unaccounted hook entry.

    The no-work gate and the install fast path ask it, once per command (memoized).
    *target_names* are the run's active targets when it has resolved them.
    An unreadable sidecar answers ``True``: the full install names it and changes
    nothing. cost: one ``os.stat`` per active merged hook target (else per target
    the lock records); where a sidecar exists, one parse of it. No lock re-read:
    the owner, link and HOME proofs run only for a sidecar marker the in-memory
    lock does not account for (:func:`_attention`).
    """
    from apm_cli.core.invocation_memo import invocation_memo

    if lockfile is None:
        return False
    probe = _probe_targets(target_names, lockfile)
    memo = invocation_memo(_PENDING_MEMO)
    key = _pending_key(project_root, lockfile, tuple(sorted({t.name for t in probe})))
    if memo is not None and key in memo:
        return memo[key]
    answer = _pending(project_root, lockfile, probe)
    if memo is not None:
        memo[key] = answer
    return answer


def _pending(project_root: Path, lockfile: Any, probe: list[Any]) -> bool:
    try:
        missing: list = []
        rows = _merged_targets(probe, project_root, missing)
        if _unrecorded_claims(missing, lockfile, project_root):
            return True
        # An unreadable sidecar is work: the full install names it, changing nothing.
        return any(
            isinstance(verdict, Exception) or any(verdict)  # legacy ones are named too (F4)
            for *_row, verdict in _attention(rows, project_root, lockfile, ())
        )
    except (OSError, ValueError, TypeError):
        return False


def _unrecorded_claims(missing: list, lockfile: Any, project_root: Path) -> bool:
    """Whether a merged hook config without ``apm-hooks.json`` (*missing*) still has hook
    scripts the lock claims on disk beside it (#7320): a kept entry may run them, and
    only the full merge can prove the config's entries and write the record, so the
    fast path never answers "up to date" for it. A record and scripts a retire removed
    (a revoked or denied grant) leave nothing claimed on disk: no work, as before.

    cost: no file access unless a record is missing; then one ``os.path.lexists``
    per lock-claimed path under that target's hook scripts folder.
    """
    if not missing:
        return False
    from apm_cli.integration.hook_command_paths import hook_scripts_parent

    deployed = [
        str(path)
        for dep in (getattr(lockfile, "dependencies", None) or {}).values()
        for path in (getattr(dep, "deployed_files", None) or ())
    ]
    return any(
        path.startswith(hook_scripts_parent(config.target_key, target.root_dir))
        and os.path.lexists(project_root / path)
        for target, config in missing
        for path in deployed
    )


def refuse_fast_path(project_root: Path, lockfile: Any) -> None:
    """Decline the install fast path while an unaccounted hook entry waits (#6260)."""
    from apm_cli.install.diff_apply import Decline

    if pending(project_root, lockfile):  # the targets the lock records as declared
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
    from apm_cli.install.phases.cleanup import _declared_hook_markers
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
    if _judged_clean(ctx, lockfile):
        return  # the fast-path gate judged these sidecars this command: nothing to retire
    try:
        found = _merged_targets(ctx.targets or (), root)  # the runtimes this install deploys
    except (OSError, ValueError, TypeError):
        return  # an unreadable deploy tree: the orphan pass names what it could not judge
    if not found:
        return
    declared = {*_declared_hook_markers(ctx), *(ctx.package_deployed_files or ())}
    for target, config, json_path, verdict in _attention(found, root, lockfile, declared):
        shown = f"{target.root_dir}/{config.config_filename}"
        if isinstance(verdict, Exception):
            exc = verdict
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
        retirable, unattributable = verdict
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
    known = _known_markers(deploy_root, lockfile, (), full=True)
    targets = bundle_hook_cleanup_targets((), user_scope=False)
    for target, _config, json_path in _checked(_merged_targets(targets, deploy_root), deploy_root):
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
        from apm_cli.core.remediation import KEPT_HOOK_ENTRIES_REMOVE, KEPT_HOOK_ENTRY_REMOVE

        # Counted by entry identity: masked commands can render alike (#6263 F5).
        shown_as: dict[tuple[str, str], set[int]] = {}
        for event, entry in kept:
            shown_as.setdefault((event, _commands_suffix([(event, entry)])), set()).add(id(entry))
        lines = []
        for (event, commands), entries in shown_as.items():
            count = len(entries)
            lines.append(
                redact_secrets(
                    f"{shown}: the {event} hook entry{commands} is kept, as no locked "
                    "or declared dependency accounts for it."
                    if count == 1
                    else f"{shown}: {count} {event} hook entries{commands} are kept, as no "
                    "locked or declared dependency accounts for them."
                )
            )
            remedy = (
                KEPT_HOOK_ENTRY_REMOVE.bind(config=shown)
                if count == 1
                else KEPT_HOOK_ENTRIES_REMOVE.bind(config=shown, count=str(count))
            )
            lines.append(remedy.sentence())
        return lines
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
        targets = _checked(
            _merged_targets(bundle_hook_cleanup_targets((), user_scope=False), deploy_root),
            deploy_root,
        )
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
