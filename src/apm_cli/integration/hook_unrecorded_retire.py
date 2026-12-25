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
from dataclasses import dataclass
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


def retire_unrecorded(
    target, json_path: Path, sidecar_path: Path, own_markers, stats, root, left=None
):
    """Remove this home's proven entries from an unreceipted dropped config; name the rest.

    Returns :data:`UNPROVEN` when the gate is open and no readable lockfile proves
    which entries are this home's, so the caller names the file once. With *left* (a
    set), a record that cannot attribute its entries judges the config on every run and
    *left* gets the APM marker of every entry that stays (#7606).
    """
    from .hook_integrator import _MERGE_HOOK_TARGETS

    name = getattr(target, "name", "")
    config = _MERGE_HOOK_TARGETS.get(name)
    if config is None or not json_path.exists():
        return None
    opened, lock = (True, None) if left is not None else _opened(name)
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
    _retire(
        target, config, json_path, sidecar_path, own_markers, (opened, shared), stats, root, left
    )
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


def _retire(target, config, json_path, sidecar_path, own_markers, gate, stats, root, left=None):
    opened, shared = gate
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
    if left is not None:
        left.update(_left_markers(hooks, sidecar, removals))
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


def _left_markers(hooks, sidecar, removals) -> set[str]:
    """The APM marker of every entry *removals* leaves in *hooks* (#7606)."""
    from .hook_event_validation import reinject_apm_source_from_sidecar
    from .hook_ownership import is_local_bundle_hook_source

    judged = copy.deepcopy(hooks)
    reinject_apm_source_from_sidecar(judged, sidecar)
    return {
        marker
        for event, entries in judged.items()
        for index, entry in enumerate(entries if isinstance(entries, list) else ())
        if (event, index) not in removals
        and isinstance(entry, dict)
        and isinstance(marker := entry.get("_apm_source"), str)
        and not is_local_bundle_hook_source(marker)
    }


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


@dataclass(frozen=True)
class HomeHookOwnership:
    """Which hook markers in a user-scope hook config this APM_HOME owns (#7606).

    The one ownership rule for a hook file other APM_HOMEs may share: this home owns a
    marker only when its own config-file receipt records writing it (*recorded*). It may
    remove that marker's entries only when its lockfile also records the package
    (*lock*); without a receipt that attributes its entries (none, or one an earlier APM
    began), nothing is proven, so only entries the hook owner proves are removed
    (:func:`retire_unrecorded`) and every unrecorded marker is named, on every run.
    """

    recorded: frozenset[str] | None
    lock: frozenset[str] | None
    written: bool = True
    drop_passed: bool = False

    @property
    def attributed(self) -> bool:
        return self.recorded is not None and self.lock is not None

    def removable(self) -> frozenset[str]:
        """The markers whose entries this home may remove, with the bare-leaf alias an
        earlier release wrote for each."""
        if self.recorded is None or self.lock is None:
            return frozenset()
        return _with_leaves(self.recorded & self.lock)

    def may_wipe(self, marker: object) -> bool:
        """Whether a dependency wipe (uninstall, prune, sync) may remove *marker*'s
        entries: never in a file this home has no record of writing; on an attributed
        record only the markers it records; an earlier APM's record keeps main's rule."""
        if not self.written:
            return False
        return self.recorded is None or marker in _with_leaves(self.recorded)

    def named(self, kept) -> list[str]:
        """The kept markers this home names: its own when attributed, else every one."""
        kept = {m for m in kept if isinstance(m, str)}
        if self.recorded is None:
            return sorted(kept - (self.lock or frozenset()))
        return sorted(kept & _with_leaves(self.recorded))


def _with_leaves(markers: frozenset[str]) -> frozenset[str]:
    """*markers* and the bare last segment an earlier release wrote for each."""
    return frozenset(markers) | {m.rsplit("/", 1)[1] for m in markers if "/" in m}


def home_hook_ownership(json_path: Path, lock_markers=None, sidecar_path=None) -> HomeHookOwnership:
    """This home's :class:`HomeHookOwnership` of *json_path*: one receipt read (two
    when only its *sidecar_path* is recorded)."""
    from .config_file_provenance import config_file_origin, hook_record

    written, recorded, drop_passed = hook_record(json_path)
    if not written and sidecar_path is not None:
        written = config_file_origin(sidecar_path) is not None
    return HomeHookOwnership(recorded, lock_markers, written, drop_passed)


def home_wipe_markers(json_path: Path, sidecar_path: Path, markers) -> frozenset[str]:
    """The *markers* a removal (uninstall, prune) may retire from a user-scope hook
    file other APM_HOMEs may share (:meth:`HomeHookOwnership.may_wipe`)."""
    ownership = home_hook_ownership(json_path, None, sidecar_path)
    return frozenset(m for m in markers if ownership.may_wipe(m))


def home_wipe_owner(shared, json_path: Path, sidecar_path: Path):
    """*shared* that also keeps every entry this home may not wipe from a user-scope
    hook file of one of its own targets that other APM_HOMEs may share. An attributed
    record wipes only its markers; without one (an earlier APM's record, or one a link
    swapped in for the profile hides, since a record never follows a link) the wipe
    keeps main's rule: this home targets the harness and wrote there."""
    from dataclasses import replace

    ownership = home_hook_ownership(json_path, None, sidecar_path)
    if ownership.recorded is None:
        return shared
    other_keep = shared.root_keep

    def keep(entry: object) -> bool:
        if other_keep is not None and other_keep(entry):
            return True
        marker = entry.get("_apm_source") if isinstance(entry, dict) else None
        return not ownership.may_wipe(marker)

    return replace(shared, root_keep=keep)
