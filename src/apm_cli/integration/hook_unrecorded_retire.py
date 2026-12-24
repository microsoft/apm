"""A dropped user-scope hook config this APM_HOME holds no write receipt for.

An earlier release wrote the config without a receipt, so two APM_HOMEs may share it
(#7497). Such a config is touched only when this run gives a reason: the target was
dropped since the prior lockfile, or, for one package's entries only, a prune retires
its marker or the executables gate withholds it. Then only an entry the hook owner
proves is what this home's locked package installs now
(:func:`hook_ownership.leaf_entry_verdict`, ``PROVEN``) is removed, by position, from
the file as read: every other entry keeps all its bytes and its record. Every other
entry of this home's stays and is named once; another package's stays silently.
Nothing is written when nothing is removed, the file is never deleted, and no receipt
is left behind, so the next run judges the config the same way.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

_WITHHELD_MEMO = "hook_withheld_markers"
_RETIRING_MEMO = "hook_retiring_markers"
_NAMED_MEMO = "user-scope-unrecorded-kept-entries"
UNPROVEN = "unproven"


def note_withheld_markers(package_info, project_root: Path) -> None:
    """Remember a withheld package's canonical hook marker for the dropped-target pass."""
    try:
        from apm_cli.core.invocation_memo import invocation_memo
        from apm_cli.integration.hook_integrator import HookIntegrator

        memo = invocation_memo(_WITHHELD_MEMO)
        if memo is None:
            return
        name = HookIntegrator()._get_package_name(package_info, project_root)
        memo[HookIntegrator._get_hook_source_marker(package_info, project_root, name)] = True
    except Exception:
        return  # a package this pass cannot name stays closed, as before


def retire_unrecorded(target, json_path: Path, sidecar_path: Path, own_markers, stats, root):
    """Remove this home's proven entries from an unreceipted dropped config; name the rest.

    Returns :data:`UNPROVEN` when the gate is open and no readable lockfile proves
    which entries are this home's, so the caller names the file once.
    """
    from .hook_integrator import _MERGE_HOOK_TARGETS

    name = getattr(target, "name", "")
    config = _MERGE_HOOK_TARGETS.get(name)
    if config is None or not json_path.exists():
        return None
    opened, lock = _opened(name)
    if opened is None:
        return None  # no reason to touch the config this run
    if isinstance(lock, Exception) or (own_markers is None and lock is not None):
        return UNPROVEN
    from .hook_shared_scope import other_scope_owner

    shared = other_scope_owner(target, json_path, user_scope=True)
    if shared.unreadable is not None:  # its entries cannot be told apart (#5595)
        stats["errors"] += 1
        stats.setdefault("failed_paths", []).append(json_path.as_posix())
        return None
    _retire(target, config, json_path, sidecar_path, own_markers, opened, shared, stats, root)
    return None


def _opened(name: str):
    """``(opened, lock)``: *opened* is ``True`` when the target was dropped since the
    prior lockfile, else the canonical markers this run retires or withholds (``None``:
    closed). *lock* is the prior lockfile, ``None`` when absent, the error when unreadable.
    """
    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.core.scope import InstallScope, get_apm_dir

    from .hook_shared_scope import scope_lockfile

    try:
        lock = scope_lockfile(get_apm_dir(InstallScope.USER))
    except Exception as exc:
        return True, exc
    try:
        recorded = None if lock is None else lock.manifest_targets
    except Exception:
        recorded = None
    if not recorded or name in recorded:
        return True, lock
    noted = {m for memo in (_RETIRING_MEMO, _WITHHELD_MEMO) for m in invocation_memo(memo) or ()}
    return (frozenset(noted) or None), lock


def _opens(marker: str, opened, known) -> bool:
    """Whether *marker*'s entries are judged this run: a short name opens only when every
    known package it may stand for is opened (two packages can share a last segment)."""
    if opened is True:
        return True
    if "/" in marker:
        return marker in opened
    owners = {m for m in (*known, *opened) if "/" in m and m.rsplit("/", 1)[1] == marker}
    return owners <= opened if owners else marker in opened


def _retire(target, config, json_path, sidecar_path, own_markers, opened, shared, stats, root):
    from apm_cli.utils.path_security import PathTraversalError

    from . import user_config_reader as user_config
    from .hook_ownership import (
        cleanup_config_target,
        read_cleanup_hook_configs,
        sidecar_records_nothing,
    )

    container = config.event_container_key
    try:
        path, kept_root = cleanup_config_target(json_path, root, user_scope=True)
        data, sidecar = read_cleanup_hook_configs(
            path, sidecar_path, kept_root, user_scope=True, container=container
        )
    except (OSError, ValueError, TypeError, PathTraversalError) as exc:
        # The gate is open, so a config this pass cannot read is named once (K26); a
        # link with no APM record behind it is left alone, as the shared clean does.
        if not isinstance(exc, PathTraversalError) or not sidecar_records_nothing(sidecar_path):
            user_config.note_cleanup_failure(stats, exc, getattr(exc, "sidecar", json_path))
        return
    hooks = data.get(container)
    if not isinstance(hooks, dict):
        return
    removals = _judge(target, json_path, hooks, sidecar, own_markers, opened, shared)
    if removals:
        _remove(path, json_path, sidecar_path, data, container, sidecar, removals, stats)


def _judge(target, json_path, hooks, sidecar, own_markers, opened, shared) -> dict:
    """``{(event, index): (entry, marker, inline)}`` of the entries to remove; every
    other entry of this home's in an opened package is named once. With no prior
    lockfile (*own_markers* ``None``) nothing is proven, so every entry is named."""
    from .hook_event_validation import reinject_apm_source_from_sidecar
    from .hook_ownership import Leaf, is_local_bundle_hook_source, leaf_entry_verdict

    judged = copy.deepcopy(hooks)
    reinject_apm_source_from_sidecar(judged, sidecar)
    verdict = None
    root_names: set[str] = set()
    if own_markers is not None:
        verdict = leaf_entry_verdict(target, json_path, own_markers, keep_empty=False)
        # The root's own bare name (an earlier release's marker): named, never removed.
        root_names = {m.split("/", 1)[1] for m in own_markers if m.startswith("_local/")}
    removals: dict = {}
    for event, entries in judged.items():
        raw = hooks.get(event)
        for index, entry in enumerate(entries if isinstance(entries, list) else ()):
            marker = entry.get("_apm_source") if isinstance(entry, dict) else None
            if not isinstance(marker, str) or is_local_bundle_hook_source(marker):
                continue
            if not _opens(marker, opened, own_markers or ()) or shared.keeps(entry, event):
                continue
            inline = isinstance(raw[index], dict) and "_apm_source" in raw[index]
            if own_markers is None:
                _name(json_path, entry, event, marker, marked=inline)
                continue
            found = Leaf.NOT_GATED if verdict is None else verdict(entry, event)
            if found is Leaf.PROVEN:
                removals[(event, index)] = (entry, marker, inline)
            elif found is Leaf.EMPTY_RENDER or (
                found is Leaf.NOT_GATED
                and (marker in own_markers or marker == "_local" or marker in root_names)
            ):
                _name(json_path, entry, event, marker, marked=inline)
    return removals


def _remove(path, json_path, sidecar_path, data, container, sidecar, removals, stats) -> None:
    """Delete only *removals*, by position, from the file as read; drop each one's record."""
    from . import user_config_reader as user_config
    from . import write_seam

    hooks = data[container]
    for event in {event for event, _index in removals}:
        kept = [e for i, e in enumerate(hooks[event]) if (event, i) not in removals]
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]
    if not hooks:
        del data[container]
    write_seam.atomic_write_text(path, user_config.render_user_json(data))
    changed = [json_path]
    if _drop_records(sidecar, removals):
        if any(sidecar.values()):
            write_seam.atomic_write_text(sidecar_path, json.dumps(sidecar, indent=2) + "\n")
        else:
            write_seam.unlink(sidecar_path)
        changed.append(sidecar_path)
    stats.setdefault("changed_paths", []).extend(p.as_posix() for p in changed)


def _drop_records(sidecar: dict, removals: dict) -> bool:
    """Remove one sidecar record per removed entry whose marker came from the record."""
    dropped = False
    for (event, _index), (entry, marker, inline) in removals.items():
        records = sidecar.get(event)
        if inline or not isinstance(records, list):
            continue
        for position, record in enumerate(records):
            if (
                isinstance(record, dict)
                and record.get("_apm_source") == marker
                and (_content(record) == _content(entry))
            ):
                del records[position]
                dropped = True
                break
        if not records:
            del sidecar[event]
    return dropped


def _content(entry: dict) -> str:
    return json.dumps({k: v for k, v in entry.items() if k != "_apm_source"}, sort_keys=True)


def _name(json_path: Path, entry: dict, event, marker: str, *, marked: bool) -> None:
    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.core.remediation import kept_note
    from apm_cli.hook_contract import display_hook_command
    from apm_cli.utils.console import _rich_warning

    from .hook_config_io import shown_config_path
    from .hook_ownership import _entry_commands

    shown = shown_config_path(json_path, None, user_scope=True)
    matcher = entry.get("matcher")
    slot = f"{event}, matcher {matcher}" if isinstance(matcher, str) and matcher else event
    commands = _entry_commands(str(event), entry)
    commands = ", ".join(display_hook_command(c) for c in commands) or "an inline hook"
    package = "local content" if marker == "_local" else marker
    line = kept_note(
        f"a hook entry in {shown} {'marked' if marked else 'recorded'} for {package} "
        f"({slot}: {commands})",
        "APM has no record of which APM install wrote it, so APM left it in place, "
        "and it may still run",
        f"If no APM install on this machine still needs it, remove it from {shown}.",
    )
    printed = invocation_memo(_NAMED_MEMO)
    if printed is not None and line in printed:
        return
    if printed is not None:
        printed[line] = True
    _rich_warning(line, symbol="warning")


def record_own_hook_marker(
    json_path: Path, sidecar_path: Path, hooks, marker: str, user_scope: bool
) -> None:
    """At user scope, record in this home's own receipt for *json_path* that *marker*'s
    entries are its own, when the config (or its sidecar) holds them after this install's
    write (#7606). A project has one installation: nothing to tell apart.
    cost: one set intersection per merged-config write; a converged run writes nothing."""
    if not user_scope:
        return
    from .config_file_provenance import record_hook_markers
    from .hook_ownership import read_hook_object

    held = {
        entry.get("_apm_source")
        for entries in (hooks.values() if isinstance(hooks, dict) else ())
        for entry in (entries if isinstance(entries, list) else ())
        if isinstance(entry, dict)
    }
    if marker not in held and sidecar_path.exists() and not sidecar_path.is_symlink():
        try:
            sidecar = read_hook_object(sidecar_path, regular_only=True)
        except (OSError, ValueError):
            sidecar = {}
        held |= {
            record.get("_apm_source")
            for records in (sidecar.values() if isinstance(sidecar, dict) else ())
            for record in (records if isinstance(records, list) else ())
            if isinstance(record, dict)
        }
    if marker in held:
        record_hook_markers(json_path, {marker})


def own_stale_markers(json_path: Path, unrecorded) -> tuple[list[str], bool]:
    """``(named, attributed)``: the unrecorded markers this home names in *json_path*.

    With this home's own record of its markers there (#7606), only those are its own; an
    earlier record without them names every unrecorded marker, as before (never silent).
    """
    from .config_file_provenance import recorded_hook_markers

    own = recorded_hook_markers(json_path)
    if own is None:
        return sorted(unrecorded), False
    return sorted(set(unrecorded) & own), True
