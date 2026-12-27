"""A package hook entry the user moved to another event: matched and named, never proven.

The identity rule (:func:`apm_cli.integration.hook_ownership.kept_unproven_entries`)
calls :func:`moved_entries`, and it is the only caller of that decision. A record
that no entry in its own event matches (same content, marker aside) is free. A
free record matches at most one unmarked entry with the same content under
another event, and each entry matches at most one record. A kept record (tagged
by :mod:`hook_merge_keeps`) keeps its own slot; it takes only an unmarked copy left after the live
records took theirs. The match only names
the entry: reinject and retirement stay event-exact, so a moved entry is never
proven and never removed. The renderers ask :func:`moved_lines` for their lines
(one per rendering, counted), which name the matched record's own marker on every path. A withheld package's
retire drops its records, so :func:`kept_lines_before_retire` names a moved
entry first, reading only.
"""

from __future__ import annotations

import json

_MEMO = "hook-moved-entries"


def _key(entry: dict) -> str:
    from apm_cli.integration.hook_merge_keeps import _KEPT  # the kept-record tag's owner

    return json.dumps(
        {k: v for k, v in entry.items() if k not in ("_apm_source", _KEPT)}, sort_keys=True
    )


def is_kept(record: dict) -> bool:
    """Whether *record* carries :mod:`hook_merge_keeps`' kept tag: it keeps its own slot, so a
    live record equal to it never takes its place, and it never stands for a marked
    copy (#7774)."""
    from apm_cli.integration.hook_merge_keeps import _KEPT

    return _KEPT in record


def owner_of(marker: object) -> object:
    """The one owner *marker* spells: a bundle's slug, else its leaf; ``None`` if unmarked.

    A canonical marker and its legacy alias (the package's leaf name) group as
    one owner whatever the lockfiles read so far; two packages sharing a leaf
    stay one owner, as before. Cost: one string split per marker.
    """
    from apm_cli.integration.hook_ownership import parse_local_bundle_hook_source

    if not isinstance(marker, str):
        return None
    if (bundle := parse_local_bundle_hook_source(marker)) is not None:
        return ("bundle", bundle[0])
    return marker.rsplit("/", 1)[-1]


def _matches(hooks: dict, records: list) -> list[tuple[str, dict, dict]]:
    """``(event, entry, record)`` for each unmarked entry a free record matches cross-event.

    *records* are ``(event, record)`` pairs of one owner or several. A repeated
    content in an event is one record per owner (:func:`owner_of`). A copy in
    place counts for its own owner only, or for any owner when unmarked, so
    another package's identical copy never stands in for this owner's. A copy
    taken in place is reserved by identity: no record matches it cross-event.
    """
    in_place: dict[tuple, list[dict]] = {}
    for event, entries in hooks.items():
        for entry in entries if isinstance(entries, list) else ():
            if isinstance(entry, dict):
                slot = (event, _key(entry), owner_of(entry.get("_apm_source")))
                in_place.setdefault(slot, []).append(entry)
    claimed: set[int] = set()
    free, seen = [], set()
    # Live records take their copies first; a kept one takes only an unmarked copy left over.
    for event, record in sorted(records, key=lambda pair: is_kept(pair[1])):
        slot = (event, _key(record), owner_of(record["_apm_source"]))
        if (*slot, kept := is_kept(record)) in seen:
            continue
        seen.add((*slot, kept))
        slots = ((*slot[:2], None),) if kept else (slot, (*slot[:2], None))
        if (taken := next((s for s in slots if in_place.get(s)), None)) is not None:
            claimed.add(id(in_place[taken].pop(0)))
        else:
            free.append((slot, record))
    found: list[tuple[str, dict, dict]] = []
    for (recorded, key, _owner), record in free:
        match = next(
            (
                (event, entry)
                for event, entries in hooks.items()
                if event != recorded and isinstance(entries, list)
                for entry in entries
                if isinstance(entry, dict)
                and "_apm_source" not in entry
                and id(entry) not in claimed
                and _key(entry) == key
            ),
            None,
        )
        if match is not None:
            claimed.add(id(match[1]))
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


def moved_line(
    event: str, entry: dict, shown: str, owners=None, scripts=(), count: int = 1
) -> str | None:
    """The one kept line for *entry* when it is a moved entry of *owners*, else ``None``.

    *scripts* are the removed package's scripts it runs: they stay, and this line says so.
    *count* entries print alike (masking): the line names them all, so each is removed.
    """
    from apm_cli.core.remediation import kept_note
    from apm_cli.core.scope import invocation_user_scope
    from apm_cli.integration.hook_ownership import _commands_suffix
    from apm_cli.utils.diagnostics import printable_ascii_text

    found = _found(entry, owners)
    if found is None:
        return None

    def home(path: str) -> str:  # as shown_config_path names a -g path
        user = invocation_user_scope() and not path.startswith(("~", "/"))
        return f"~/{path}" if user else path

    matcher = entry.get("matcher") if isinstance(entry.get("matcher"), str) else "(no matcher)"
    one = count == 1
    entries = "a hook entry" if one else f"{count} hook entries"
    subject = f"{entries} in {home(shown)} under {printable_ascii_text(f'{event}/{matcher}')}"
    recorded = printable_ascii_text(f"{found[2]}'s {found[1]}/{matcher}")
    it, they = ("it", "it") if one else ("them", "they")
    reason = (
        f"{'it matches' if one else 'they match'} {recorded} entry, but APM has no record of "
        f"writing {it} under {printable_ascii_text(event)} ({they} may be yours), and "
        f"{they} can still run"
    )
    step = f"If you do not want {it} to run, remove {it} from that file"
    if scripts:
        one = len(scripts) == 1
        paths = printable_ascii_text(", ".join(sorted(home(str(path)) for path in scripts)))
        reason += f", so APM also kept the {'script' if one else 'scripts'} it runs ({paths})"
        step += f", then delete {'that script' if one else 'those scripts'}"
    return kept_note(subject + _commands_suffix([(event, entry)]), reason, step + ".")


def moved_lines(pairs, shown: str, owners=None) -> tuple[list[str], list]:
    """The kept lines for the moved entries in *pairs*, and the pairs that are not moved.

    One line per rendering, counted by entry identity: masking can make distinct
    entries print alike, and each must still be removed (#6263 F5).
    """
    found: dict[str, list] = {}
    rest = []
    for event, entry in pairs:
        if line := moved_line(event, entry, shown, owners):
            found.setdefault(line, []).append((event, entry))
        else:
            rest.append((event, entry))
    lines = [
        line
        if (count := len({id(e) for _event, e in same})) == 1
        else moved_line(*same[0], shown, owners, count=count)
        for line, same in found.items()
    ]
    return lines, rest


def without_script_runners(entries: list, removed_scripts) -> list:
    """*entries* minus each running a removed package's hook script.

    :func:`~apm_cli.integration.hook_merge_keeps.name_former_twins` names such
    an entry once, its moved attribution included (:func:`moved_line`), and
    keeps the script, so no second renderer names it (#7744).
    """
    from apm_cli.integration.hook_merge_keeps import _hook_scripts, _runs_any

    scripts = _hook_scripts(removed_scripts)
    return [pair for pair in entries if not (scripts and _runs_any(*pair, scripts))]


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
            lines += _edited_notice(pairs, name, shown, owners=markers, sidecar=sidecar)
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
            if _first_moved_line(json_path, event, entry, markers):
                pairs.append((event, entry))
        elif any(_same_slot(r, entry, event) for r in retained.get(event, ())):
            if not named_once(json_path, event, entry):  # a record proves it was edited
                pairs.append((event, entry))
    return pairs


def _first_moved_line(json_path, event: str, entry: dict, markers: set) -> bool:
    """Whether no line named *entry* this command for its matched owner.

    A moved line names that owner and the event it recorded, so two owners'
    identical copies, or one owner's copies moved from two events, are two
    lines; a line of another renderer still names the entry once (named_once).
    """
    from os.path import realpath

    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.integration.hook_ownership import _content_key, named_once

    named = invocation_memo(f"{_MEMO}-named")
    key = (realpath(json_path), str(event), _content_key(entry))
    ours = named is not None and key in named
    if named_once(json_path, event, entry, by="leaf") and not ours:
        return False
    owners = named.setdefault(key, set()) if named is not None else set()
    _entry, recorded, source = _found(entry, markers)
    owner = (owner_of(source), recorded)
    first = owner not in owners
    owners.add(owner)
    return first
