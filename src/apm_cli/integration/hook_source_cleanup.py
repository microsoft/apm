"""Retire one package owner's entries from a merged hook config and its sidecar.

Split from :mod:`apm_cli.integration.hook_ownership` (length budget); the
ownership helpers it calls stay there.
"""

from __future__ import annotations

import os
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

from apm_cli.integration import user_config_reader as user_config
from apm_cli.integration import write_seam
from apm_cli.integration.hook_config_io import shown_config_path
from apm_cli.integration.hook_ownership import (
    _content_key,
    _entry_commands,
    cleanup_config_target,
    read_cleanup_hook_configs,
    read_hook_object,
    reinject_apm_source_from_sidecar,
    remove_emptied_hook_file,
    remove_hook_sidecar,
    write_hook_sidecar,
)

OwnedHooks = tuple[Counter, frozenset[int]]


def _hook_keys(container: Any, keep: Callable[[dict], bool]) -> Counter:
    keys: Counter = Counter()
    for event, entries in container.items() if isinstance(container, dict) else ():
        for entry in entries if isinstance(entries, list) else ():
            if isinstance(entry, dict) and keep(entry):
                keys[(str(event), str(entry.get("matcher") or ""))] += 1
    return keys


def owned_hooks(container: Any, markers: frozenset[str]) -> OwnedHooks:
    """The ``(event, matcher)`` entries a package owns in a merged config, before a merge."""
    ids: set[int] = set()

    def owned(entry: dict) -> bool:
        if entry.get("_apm_source") in markers:
            ids.add(id(entry))
            return True
        return False

    return _hook_keys(container, owned), frozenset(ids)


def still_owned(before: OwnedHooks, container: Any, markers: frozenset[str]) -> Counter:
    """The package's entries after a merge, read before ownership is moved to the sidecar.

    An entry kept from before (an edited one may lose its marker) still counts.
    """
    ids = before[1]
    return _hook_keys(container, lambda e: e.get("_apm_source") in markers or id(e) in ids)


def retired_since(
    before: OwnedHooks, after: Counter, json_path: Path, written: bool
) -> tuple[tuple[Path, str, str], ...]:
    """Each ``(event, matcher)`` the package owned before the merge and owns none of
    after it, once its write landed (#5541). Fewer entries under a kept pair is an update.
    """
    if not written:
        return ()
    return tuple(
        (json_path, event, matcher)
        for event, matcher in sorted(before[0])
        if not after[(event, matcher)]
    )


@write_seam.link_site_scope()  # a -g config link: read and rewritten in one held directory
def clean_source_entries(
    json_path: Path,
    source_markers: frozenset[str],
    stats: dict[str, Any],
    *,
    container: str,
    sidecar_path: Path,
    dry_run: bool = False,
    defaults: dict[str, Any] | None = None,
    root: Path | None = None,
    user_scope: bool,
    keep: Callable[..., bool] | None = None,
    keep_events: frozenset[str] = frozenset(),
) -> None:
    """Remove one package owner while preserving user and sibling entries.

    Cleanup applies merge's link policy for the declared scope (#5587). An
    entry *keep* accepts (the other scope's in a shared config, #5595), or under a
    refused *keep_events* (#5584), stays.
    """
    from apm_cli.integration import config_file_provenance as provenance
    from apm_cli.integration.hook_merge_keeps import retained_records  # R179, R192
    from apm_cli.integration.hook_merge_keeps import sidecar_with_retained as rebuilt

    def retired(entry: Any, event: str) -> bool:
        if event in keep_events:
            return False
        owned = isinstance(entry, dict) and entry.get("_apm_source") in source_markers
        return owned and not (keep is not None and keep(entry, event))

    if dry_run and keep is not None:
        keep = _quietly(keep)
    leaves = leaf_markers(source_markers) if user_scope and keep else frozenset()

    if not os.path.lexists(json_path) and not sidecar_path.exists():
        return
    json_path, root = cleanup_config_target(json_path, root, user_scope=user_scope)
    try:
        data, sidecar_data = read_cleanup_hook_configs(
            json_path, sidecar_path, root, user_scope=user_scope, container=container
        )

        hooks = data.get(container)
        native_modified = False
        gone: list[tuple[Path, str, str]] = []  # (config, event, matcher), never the command
        if isinstance(hooks, dict):
            if sidecar_data:
                reinject_apm_source_from_sidecar(hooks, sidecar_data)
            for event_name in list(hooks):
                entries = hooks[event_name]
                if not isinstance(entries, list):
                    continue
                verdicts = [retired(entry, event_name) for entry in entries]
                if not any(verdicts):
                    continue
                filtered = [e for e, out in zip(entries, verdicts, strict=True) if not out]
                gone += [
                    (
                        json_path,
                        str(event_name),
                        str(e.get("matcher") or "") if isinstance(e, dict) else "",
                    )
                    for e, out in zip(entries, verdicts, strict=True)
                    if out
                ]
                native_modified = True
                if filtered:
                    hooks[event_name] = filtered
                else:
                    del hooks[event_name]
            if not hooks:
                data.pop(container, None)

        # A plain-name record is never judged here: the verdict names entries, not records.
        sidecar_had_source = any(
            event_name not in keep_events
            if isinstance(entry, dict) and entry.get("_apm_source") in leaves
            else retired(entry, event_name)
            for event_name, entries in sidecar_data.items()
            if isinstance(entries, list)
            for entry in entries
        )
        if isinstance(hooks, dict):
            # A -g plain-name owner's edited copy keeps its record and is named here:
            # no caller of this loop restores it, and the next run must name it again.
            if leaves and not dry_run:
                _name_recorded_edits(hooks, sidecar_data, leaves, keep)
            # Unsubtracted when no leaves: a bundle's markers match keyed records by ``in``.
            retiring = source_markers - leaves if leaves else source_markers
            kept = retained_records(hooks, sidecar_data, retiring)
            sidecar_out = rebuilt(hooks, kept)
            if leaves:
                sidecar_out = _no_edit_records(sidecar_out, sidecar_data, leaves)
                sidecar_had_source = sidecar_had_source and sidecar_out != sidecar_data
        else:
            sidecar_out = {
                event_name: [entry for entry in entries if not retired(entry, event_name)]
                for event_name, entries in sidecar_data.items()
                if isinstance(entries, list)
            }
            sidecar_out = {
                event_name: entries for event_name, entries in sidecar_out.items() if entries
            }

        if dry_run:
            # Match the config and sidecar writes that a real cleanup would make.
            stats["files_removed"] += int(native_modified) + int(
                native_modified or sidecar_had_source
            )
            return
        if native_modified:
            if not remove_emptied_hook_file(json_path, data, defaults or {}, root, stats):
                with provenance.recorded_config_write(json_path, skeleton=defaults or {}):
                    write_seam.atomic_write_text(json_path, user_config.render_user_json(data))
            stats["files_removed"] += 1
            stats.setdefault("retired_entries", []).extend(gone)
        if native_modified or sidecar_had_source:
            if sidecar_out:
                write_hook_sidecar(sidecar_path, sidecar_out)
            elif sidecar_path.exists():
                remove_hook_sidecar(sidecar_path)
            stats["files_removed"] += 1
    except (ValueError, OSError) as exc:  # a TypeError is a code defect: it must surface
        user_config.note_cleanup_failure(stats, exc)


def sidecar_claims_for(sidecar: dict[str, Any], markers: frozenset[str]) -> bool:
    """Whether the shared ownership sidecar holds any claim belonging to *markers*."""
    from apm_cli.integration.hook_merge_keeps import owned_by

    def claims(value: Any) -> bool:
        if isinstance(value, dict):
            return owned_by(value, markers) or any(claims(item) for item in value.values())
        if isinstance(value, list):
            return any(claims(item) for item in value)
        return False

    return claims(sidecar)


def empty_hook_write_suppressed(
    hooks_integrated: int,
    owned_before: OwnedHooks,
    sidecar_data: dict[str, Any],
    owned_markers: frozenset[str],
) -> bool:
    """Whether a merge contributed and owned nothing, so its config write must be skipped (#7190).

    A package whose hook files contribute zero entries for a target must leave that
    target's settings file alone instead of materializing or rewriting an empty hooks
    container; an existing reserved empty container is left byte-identical too. Only
    sidecar claims belonging to this package keep the old cleanup write path (#5551);
    a shared sidecar holding another package's live claims does not.
    """
    return not (
        hooks_integrated or owned_before[0] or sidecar_claims_for(sidecar_data, owned_markers)
    )


def suppressed_hook_result(
    target_paths: list[Path], scripts_copied: int, files_adopted: int
) -> Any:
    """Result for a skipped settings write that still reports copied hook scripts."""
    from apm_cli.integration.hook_integrator import HookIntegrationResult

    return HookIntegrationResult(
        files_integrated=0,
        files_updated=0,
        files_skipped=0,
        target_paths=target_paths,
        scripts_copied=scripts_copied,
        files_adopted=files_adopted,
    )


def inject_defaults(
    json_config: dict[str, Any], config_filename: str, defaults: dict[str, Any], log: Any
) -> list[str]:
    """Inject missing native defaults (for example Cursor's ``version``) without overwriting user fields."""
    injected: list[str] = []
    for key, value in defaults.items():
        if key not in json_config:
            json_config[key] = value
            injected.append(key)
    if injected:
        log.debug("Injected top_level_defaults into %s: %s", config_filename, injected)
    return injected


def _name_recorded_edits(hooks: dict, sidecar: dict, leaves: frozenset[str], keep) -> None:
    """Name each edited copy only a *leaves* record identifies, by the leaf verdict.

    It is judged as if marked, so it is named, never removed: a record never proves.
    """
    from apm_cli.integration.hook_merge_keeps import _edited_copy
    from apm_cli.integration.hook_ownership import kept_unproven_entries

    for leaf in sorted(leaves):
        for event, entry in kept_unproven_entries(hooks, sidecar, {leaf}):
            if _edited_copy(event, entry, sidecar, {leaf}):
                keep({**entry, "_apm_source": leaf}, event)


def _quietly(keep: Callable[..., bool]) -> Callable[..., bool]:
    def judged(entry: Any, event: Any = None) -> bool:
        with write_seam.leaf_names_quiet():
            return keep(entry, event)

    return judged


def _no_edit_records(sidecar_out: dict, before: dict, leaves: frozenset[str]) -> dict:
    """A kept *leaves*-marked entry keeps the record it had, never one made from its edit.

    With no older record (a 0.12.0 inline marker) its marker moves to a record, as
    before: that record names the entry on the next run and, like any record, never
    proves it.
    """
    from apm_cli.integration.hook_merge_keeps import kept_leaf_copies, owned_by
    from apm_cli.integration.hook_shared_scope import edited_copy_of

    out: dict = {}
    for event, records in sidecar_out.items():
        old = [r for r in before.get(event) or () if isinstance(r, dict)]
        new: list = []
        for record in records:
            found = [record]
            if owned_by(record, leaves) and record not in old:
                bare = {k: v for k, v in record.items() if k != "_apm_source"}
                found = [
                    o
                    for o in old
                    if o.get("_apm_source") == record["_apm_source"]
                    and edited_copy_of(event, bare, o)
                ] or [record]
            new += [r for r in found if r not in new]
        new = kept_leaf_copies(new, leaves)
        if new:
            out[event] = new
    return out


def leaf_markers(markers: Any) -> frozenset[str]:
    """The plain last-name-segment markers among *markers*; bare ``_local`` is the user's."""
    names = [m for m in markers if isinstance(m, str)]
    tails = {n.rsplit("/", 1)[1] for n in names if "/" in n}
    return frozenset(m for m in names if "/" not in m and m != "_local" and m in tails)


def _inline_marked(json_path: Path, container: str) -> set[tuple[str, str, str]] | None:
    """(event, marker, content key) of every entry the config file itself marks."""
    try:
        hooks = read_hook_object(json_path).get(container)
    except (AttributeError, OSError, ValueError):
        return None
    return {
        (event, e["_apm_source"], _content_key(e))
        for event, entries in (hooks.items() if isinstance(hooks, dict) else ())
        for e in (entries if isinstance(entries, list) else ())
        if isinstance(e, dict) and isinstance(e.get("_apm_source"), str)
    }


def _name_leaf_entry(json_path: Path, entry: Any, event, package: str, *, read, marked) -> None:
    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.core.remediation import kept_note
    from apm_cli.hook_contract import display_hook_command
    from apm_cli.integration.hook_ownership import named_once
    from apm_cli.utils.console import _rich_warning

    shown = shown_config_path(json_path, None, user_scope=True)
    event = event or "an event"
    matcher = entry.get("matcher")
    slot = f"{event}, matcher {matcher}" if isinstance(matcher, str) and matcher else event
    commands = _entry_commands(str(event), entry)
    commands = ", ".join(display_hook_command(c) for c in commands) or "an inline hook"
    # Only apm-hooks.json names it when an install took the marker off the entry.
    named = "marked" if marked else "recorded"
    subject = f"a hook entry in {shown} {named} for {package} ({slot}: {commands})"
    if read:
        reason = f"it does not match what {package} would install now"
    else:
        reason = f"APM could not read {package} to see what it would install now"
    reason += ", so APM left it in place, and it may still run"
    line = kept_note(subject, reason, f"If you do not want it to run, remove it from {shown}.")
    printed = invocation_memo(_LEAF_KEPT_MEMO)
    if write_seam._QUIET.get() or (printed is not None and line in printed):
        return
    if named_once(json_path, event, entry, by="leaf"):
        return
    if printed is not None:
        printed[line] = True
    _rich_warning(line, symbol="warning")


_LEAF_KEPT_MEMO = "user-scope-leaf-kept-entries"
