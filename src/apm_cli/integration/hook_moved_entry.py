"""A package hook entry the user moved to another event: matched and named, never proven.

The identity rule (:func:`apm_cli.integration.hook_ownership.kept_unproven_entries`)
calls :func:`moved_entries`, and it is the only caller of that decision. A record
that no entry in its own event matches (same content, marker aside) is free. A
free record matches at most one unmarked entry with the same content under
another event, and each entry matches at most one record. The match only names
the entry: reinject and retirement stay event-exact, so a moved entry is never
proven and never removed. The renderers ask :func:`moved_line` for its one line,
which names the matched record's own marker on every path. A withheld package's
retire drops its records, so :func:`kept_lines_before_retire` names a moved
entry first, reading only.
"""

from __future__ import annotations

import json
from collections import Counter

_MEMO = "hook-moved-entries"


def _key(entry: dict) -> str:
    from apm_cli.integration.hook_merge_keeps import _KEPT  # the kept-record tag's owner

    return json.dumps(
        {k: v for k, v in entry.items() if k not in ("_apm_source", _KEPT)}, sort_keys=True
    )


def _matches(hooks: dict, records: list) -> list[tuple[str, dict, dict]]:
    """``(event, entry, record)`` for each unmarked entry a free record matches cross-event.

    *records* are ``(event, record)`` pairs of one owner's markers. The leaf and
    full marker spell one owner, so a repeated content in an event is one record.
    """
    in_place = Counter(
        (event, _key(entry))
        for event, entries in hooks.items()
        if isinstance(entries, list)
        for entry in entries
        if isinstance(entry, dict)
    )
    free, seen = [], set()
    for event, record in records:
        slot = (event, _key(record))
        if slot in seen:
            continue
        seen.add(slot)
        if in_place[slot]:
            in_place[slot] -= 1
        else:
            free.append((slot, record))
    found: list[tuple[str, dict, dict]] = []
    for (recorded, key), record in free:
        match = next(
            (
                (event, entry)
                for event, entries in hooks.items()
                if event != recorded and isinstance(entries, list)
                for entry in entries
                if isinstance(entry, dict)
                and "_apm_source" not in entry
                and not any(entry is taken for _e, taken, _r in found)
                and _key(entry) == key
            ),
            None,
        )
        if match is not None:
            found.append((*match, record))
    return found


def moved_entries(hooks: dict, records: list) -> list[tuple[str, dict]]:
    """The unmarked entries of *hooks* a free record of *records* matches cross-event."""
    from apm_cli.core.invocation_memo import invocation_memo

    found = _matches(hooks, records)
    memo = invocation_memo(_MEMO)
    for _event, entry, record in found if memo is not None else ():
        memo[id(entry)] = (entry, _recorded_event(records, record), record["_apm_source"])
    return [(event, entry) for event, entry, _record in found]


def moved_records(hooks: dict, sidecar: dict, markers: set, kept: list) -> set[int]:
    """The ids of *markers*' records whose moved entry is among *kept*: they stay (R134)."""
    from apm_cli.integration.hook_ownership import _owned_entry

    records = [
        (event, record)
        for event, items in sidecar.items()
        if isinstance(items, list)
        for record in items
        if _owned_entry(record) and record["_apm_source"] in markers
    ]
    return {
        id(record)
        for event, entry, record in _matches(hooks, records)
        if any(e == event and k is entry for e, k in kept)
    }


def _found(entry: dict, owners) -> tuple | None:
    """The memo row of *entry*, when its matched record belongs to *owners* (any if None)."""
    from apm_cli.core.invocation_memo import invocation_memo

    found = (invocation_memo(_MEMO) or {}).get(id(entry))
    if found is None or found[0] is not entry:
        return None
    return found if owners is None or found[2] in owners else None


def is_moved(entry: dict, owners=None) -> bool:
    """Whether the identity rule matched *entry* as a moved entry of *owners* this command.

    Scoped to *owners*: an earlier query for another owner never makes it this one's.
    """
    return _found(entry, owners) is not None


def _recorded_event(records: list, record: dict) -> str:
    return next(event for event, item in records if item is record)


def moved_line(event: str, entry: dict, shown: str, owners=None) -> str | None:
    """The one kept line for *entry* when it is a moved entry of *owners*, else ``None``."""
    from apm_cli.core.remediation import kept_note
    from apm_cli.core.scope import invocation_user_scope
    from apm_cli.integration.hook_ownership import _commands_suffix
    from apm_cli.utils.diagnostics import printable_ascii_text

    found = _found(entry, owners)
    if found is None:
        return None
    if invocation_user_scope() and not shown.startswith(("~", "/")):
        shown = f"~/{shown}"  # as shown_config_path names a -g config
    matcher = entry.get("matcher") if isinstance(entry.get("matcher"), str) else "(no matcher)"
    subject = f"a hook entry in {shown} under {printable_ascii_text(f'{event}/{matcher}')}"
    recorded = printable_ascii_text(f"{found[2]}'s {found[1]}/{matcher}")
    return kept_note(
        subject + _commands_suffix([(event, entry)]),
        f"it matches {recorded} entry, but APM has no record of writing it under "
        f"{printable_ascii_text(event)} (it may be yours), and it can still run",
        "If you do not want it to run, remove it from that file.",
    )


def kept_lines_before_retire(package_info, project_root, targets) -> list[str]:
    """The kept lines of a package's moved and edited entries, taken before a target retire.

    Reads only: no write and no removal. An entry is called edited only when a
    record of its slot no longer matches any entry. Each entry is named once per
    command (:func:`~apm_cli.integration.hook_ownership.named_once`); a dry run
    names none. A read error names nothing, so the retire runs and reports as before.
    """
    from apm_cli.integration import write_seam
    from apm_cli.integration.hook_edited_notice import _edited_notice
    from apm_cli.integration.hook_integrator import HookIntegrator
    from apm_cli.integration.hook_ownership import _target_view, kept_unproven_entries

    if write_seam.is_previewing() or write_seam._QUIET.get():
        return []
    lines: list[str] = []
    try:
        views = [v for v in (_target_view(project_root, t) for t in targets or ()) if v]
        if views:
            integrator = HookIntegrator()
            name = integrator._get_package_name(package_info, project_root)
            marker, legacy = integrator._get_hook_source_markers(package_info, project_root, name)
        for _sidecar_path, sidecar, hooks, shown in views:
            markers = {marker, *legacy}
            kept = kept_unproven_entries(hooks, sidecar, markers)
            pairs = _unnamed(project_root / shown, kept, hooks, sidecar, markers)
            lines += _edited_notice(pairs, name, shown, owners=markers)
    except (OSError, ValueError):
        return []
    return list(dict.fromkeys(lines))


def _unnamed(json_path, kept: list, hooks: dict, sidecar: dict, markers: set) -> list:
    """The moved entries of *kept*, and the edited ones, that no line named yet this command."""
    from apm_cli.integration.hook_ownership import _same_slot, edited_records, named_once

    edited = [pair for pair in kept if not is_moved(pair[1], markers)]
    retained = edited_records(hooks, sidecar, markers, edited) if edited else {}
    pairs = []
    for event, entry in kept:
        if is_moved(entry, markers):
            if not named_once(json_path, event, entry, by="leaf"):
                pairs.append((event, entry))
        elif any(_same_slot(r, entry, event) for r in retained.get(event, ())):
            if not named_once(json_path, event, entry):  # a record proves it was edited
                pairs.append((event, entry))
    return pairs
